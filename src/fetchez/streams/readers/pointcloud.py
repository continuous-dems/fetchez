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

from fetchez.spatial import Region
from .base import BaseReader

logger = logging.getLogger(__name__)


def _normalize_classes(classes):
    """Normalize LAS classification selection.

    None selects all classifications.
    An empty sequence selects no classifications.
    """

    if classes is None:
        return None

    if isinstance(classes, str):
        classes = classes.split("/")

    elif isinstance(classes, Integral):
        classes = [classes]

    try:
        values = iter(classes)
    except TypeError as exc:
        raise ValueError(f"Invalid LAS classification selection: {classes!r}") from exc

    result = []

    for value in values:
        if isinstance(value, str):
            value = value.strip()

            if not value.isdecimal():
                raise ValueError(f"Invalid LAS classification: {value!r}")

            value = int(value)

        if isinstance(value, (bool, np.bool_)):
            raise ValueError(f"Invalid LAS classification: {value!r}")

        if not isinstance(value, Integral):
            raise ValueError(f"Invalid LAS classification: {value!r}")

        if not 0 <= value <= 255:
            raise ValueError(f"LAS classification out of range: {value}")

        result.append(int(value))

    return list(dict.fromkeys(result))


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
        classes: Integer classification code, sequence of codes, or
            slash-separated string (e.g. "2/29/40"). None selects all
            classifications; an empty sequence selects none.
        chunk_size: Largest number of points in one chunk.
        region : Region, optional
            Spatial subset to read. The region is transformed into
            the source horizontal CRS and points are selected using
            its transformed bounding envelope.

            Boundaries are inclusive. When the source CRS is unknown,
            spatial subsetting is skipped with a warning.

            For regions expressed in a different CRS, bounding-envelope
            selection may include points outside the exact transformed
            region footprint.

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

        self.columns = list(columns) if columns is not None else None
        self.classes = _normalize_classes(classes)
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

    def _native_region(self):
        """Return the requested region in the source horizontal CRS."""

        if self.region is None:
            return None

        srs = self.get_srs()

        if srs is None:
            logger.warning(
                "%s is not cropped to the region: it has no CRS",
                self.path,
            )
            return None

        return self.region.copy().warp(
            srs,
            default="EPSG:4326",
        )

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
        native_region = self._native_region()

        # Reject files outside the requested spatial subset
        # without reading their point records.
        if native_region is not None:
            xmin, ymin, xmax, ymax = context.bounds

            source_region = Region(
                xmin,
                xmax,
                ymin,
                ymax,
                srs=native_region.srs,
            )

            if not native_region.intersects_bounds(source_region):
                return

        start = 0
        with self._open(read_evlrs=False) as file:
            for points in file.chunk_iterator(self.chunk_size):
                indices = np.arange(start, start + len(points))
                start += len(points)

                selected = np.ones(len(points), dtype=bool)
                if self.classes is not None:
                    selected &= np.isin(points["classification"], self.classes)

                if native_region is not None:
                    selected &= native_region.contains_xy(
                        np.asarray(points.x),
                        np.asarray(points.y),
                    )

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
