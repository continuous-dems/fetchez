#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
fetchez.streams.readers.pointcloud
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Generic, chunked reading of LAS and LAZ point clouds for Fetchez.

A point-cloud-stream yields dictionaries of up to ``chunk_size`` points: one
NumPy array per attribute, and the positions of the points in the file.

The same PointCloudContext instance is attached to every chunk from a file.
It contains metadata, not an open file or a second point store.

:copyright: (c) 2016 - 2026 Regents of the University of Colorado
:license: MIT, see LICENSE for more details.
"""

import logging
from numbers import Integral

import numpy as np

from .base import BaseReader

logger = logging.getLogger(__name__)


class PointCloudContext:
    """File-level metadata shared by all chunks in one point-cloud stream.

    It describes the whole file as its header does, not the selected points.
    ``bounds`` is ``None`` for a file without points, and ``crs`` for one that
    declares none that can be read. ``header`` is laspy's, for everything else.
    ``metadata`` is available for extensions.
    """

    def __init__(self, source, header, crs, metadata=None):
        self.source = source
        self.crs = crs
        self.fields = {name: np.dtype("float64") for name in ("x", "y", "z")}
        for dimension in header.point_format.dimensions:
            if dimension.name not in ("X", "Y", "Z"):
                scaled = not dimension.is_standard and dimension.is_scaled
                self.fields[dimension.name] = np.dtype(
                    "float64" if scaled else dimension.dtype or "uint8"
                )
        self.point_count = header.point_count
        self.bounds = None
        if self.point_count:
            self.bounds = (*header.mins[:2].tolist(), *header.maxs[:2].tolist())
        self.header = header
        self.metadata = dict(metadata or {})


class PointCloudReader(BaseReader):
    """Read LAS and LAZ points into generic chunk dictionaries.

    Args:
        path: A LAS or LAZ file. A COPC file is read as the LAZ file it also is.
        columns: Names of the attributes to read; all by default.
        classes: Classification codes of the points to read; all by default.
        chunk_size: Largest number of points in one chunk.
        region: Read only the points in it. A region without a CRS is in
            EPSG:4326. A file without a CRS is not cropped.
        src_srs: CRS of the coordinates, in place of the one the file declares.
    """

    name = "laspy"
    meta_category = "point-cloud"
    meta_produces = "point-cloud-stream"
    meta_desc = "Read LAS and LAZ points and their attributes as chunked data streams."

    def __init__(
        self,
        path,
        columns=None,
        classes=None,
        chunk_size=50_000,
        region=None,
        src_srs=None,
        **kwargs,
    ):
        super().__init__(path, region=region, src_srs=src_srs, **kwargs)
        if (
            not isinstance(chunk_size, Integral)
            or isinstance(chunk_size, bool)
            or chunk_size < 1
        ):
            raise ValueError("chunk_size must be a positive integer")

        if isinstance(columns, str):
            raise ValueError("columns must be a list of attribute names")

        if isinstance(classes, Integral):
            classes = [classes]
        self.columns = list(columns) if columns is not None else None
        self.classes = [int(code) for code in classes] if classes is not None else None
        self.chunk_size = int(chunk_size)
        self._context = None

    def _open(self, **options):
        try:
            import laspy
        except ImportError as exc:
            raise ImportError(
                "Reading LAS and LAZ files needs laspy: pip install 'fetchez[lidar]'"
            ) from exc
        return laspy.open(self.path, **options)

    def read_context(self):
        """Return the file's metadata without reading its points."""
        if self._context is None:
            with self._open() as file:
                header = file.header
            try:
                crs = header.parse_crs()
            except Exception as exc:
                logger.warning("The CRS of %s can't be read: %s", self.path, exc)
                crs = None
            self._context = PointCloudContext(
                str(self.path), header, crs.to_string() if crs else None
            )
        return self._context

    def _get_native_srs(self):
        try:
            return self.read_context().crs
        except Exception:
            return None  # Reading the points reports what is wrong.

    def _bbox(self):
        """Bounds of the region in the horizontal CRS of the points."""
        if self.region is None:
            return None

        srs = self.get_srs()
        if not srs:
            logger.warning(
                "%s is not cropped to the region: it has no CRS. src_srs can name it.",
                self.path,
            )
            return None

        srs = str(srs)
        # A vertical suffix, as in "EPSG:4326+mllw", need not be one that PROJ knows.
        if "+" in srs and not srs.startswith("+") and "[" not in srs:
            srs = srs.split("+")[0]
        return self.region.copy().warp(srs, default="EPSG:4326").to_bbox()

    def _read_chunks(self):
        context = self.read_context()
        names = list(context.fields) if self.columns is None else self.columns
        unknown = [name for name in names if name not in context.fields]
        if unknown:
            raise ValueError(
                f"No such columns in {context.source}: {unknown}; "
                f"available: {list(context.fields)}"
            )

        if context.bounds is None:
            return

        crs = self.get_srs()
        bbox = self._bbox()
        if bbox is not None:
            xmin, ymin, xmax, ymax = context.bounds
            if bbox[0] > xmax or bbox[2] < xmin or bbox[1] > ymax or bbox[3] < ymin:
                return

        start = 0
        with self._open(read_evlrs=False) as file:
            for points in file.chunk_iterator(self.chunk_size):
                indices = np.arange(start, start + len(points))
                start += len(points)

                selected = np.ones(len(points), dtype=bool)
                if self.classes is not None:
                    selected &= np.isin(points["classification"], self.classes)
                if bbox is not None:
                    x, y = np.asarray(points["x"]), np.asarray(points["y"])
                    selected &= (x >= bbox[0]) & (x <= bbox[2])
                    selected &= (y >= bbox[1]) & (y <= bbox[3])
                if not selected.all():
                    points, indices = points[selected], indices[selected]

                if len(indices):
                    yield {
                        "context": context,
                        # Copies: a view would keep all attributes in memory.
                        "fields": {name: np.array(points[name]) for name in names},
                        "indices": indices,
                        "crs": crs,
                    }
