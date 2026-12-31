#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
fetchez.streams.readers.vector
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Generic, chunked vector reading for Fetchez.

A vector-stream yields dictionaries of up to ``chunk_size`` features: their
geometries, their attributes as one NumPy array per field, and their feature IDs.

The same VectorContext instance is attached to every chunk from a layer.
It contains metadata, not a live dataset handle or a second feature store.

:copyright: (c) 2016 - 2026 Regents of the University of Colorado
:license: MIT, see LICENSE for more details.
"""

import logging
from numbers import Integral

from pyogrio import read_info
from pyogrio.errors import DataLayerError, DataSourceError
from pyogrio.raw import read
from shapely import from_wkb

from .base import BaseReader

logger = logging.getLogger(__name__)


class VectorContext:
    """Layer-level metadata shared by all chunks in one vector stream.

    It describes the whole layer in the source, not the selected features.
    ``feature_count`` and ``bounds`` are ``None`` when the format can't tell
    them without reading every feature. ``geometry_type`` is ``None`` for a
    table without geometries. ``metadata`` is available for extensions.
    """

    def __init__(self, source, info, metadata=None):
        self.source = source
        self.layer = info["layer_name"]
        self.crs = info["crs"]
        self.driver = info["driver"]
        self.geometry_type = info["geometry_type"]
        self.fields = dict(zip(info["fields"], info["dtypes"], strict=True))
        count = info["features"]
        self.feature_count = count if count >= 0 else None
        self.bounds = info["total_bounds"]
        self.metadata = dict(metadata or {})


class VectorReader(BaseReader):
    """Read vector features into generic chunk dictionaries.

    Args:
        path: Any vector source that Pyogrio can open.
        layer: Layer name or index; the first layer by default.
        columns: Names of the attributes to read; all by default.
        where: OGR SQL condition that the features have to meet.
        chunk_size: Largest number of features in one chunk. Every chunk opens
            the source again, and a format such as GeoJSON is parsed as a whole
            each time, so small chunks of a large file are slow.
        region: Select features using the region bounds transformed to the
            effective horizontal source CRS. A region without a CRS defaults
            to EPSG:4326. Spatial layers with unknown CRS require src_srs.
            Nonspatial tables ignore the region. Geometries are not clipped.
        src_srs: CRS of the coordinates, in place of the one the source declares.
    """

    name = "pyogrio"
    meta_category = "vector"
    meta_produces = "vector-stream"
    meta_desc = "Read vector features and their attributes as chunked data streams."

    def __init__(
        self,
        path,
        layer=None,
        columns=None,
        where=None,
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

        self.layer = layer
        self.columns = list(columns) if columns is not None else None
        self.where = where
        self.chunk_size = int(chunk_size)
        self._context = None

    def read_context(self):
        """Return the layer's metadata without reading its features."""
        if self._context is None:
            info = read_info(self.path, layer=self.layer)
            self._context = VectorContext(str(self.path), info)
        return self._context

    def _get_native_srs(self):
        try:
            return self.read_context().crs
        except (DataSourceError, DataLayerError):
            return None  # Reading the features reports what is wrong.

    def _bbox(self, context):
        """Bounds of the region in the horizontal CRS of the layer."""
        if self.region is None:
            return None

        if context.geometry_type is None:
            logger.debug("%s has no geometries to crop.", context.source)
            return None

        srs = self.get_srs()
        if srs is None:
            raise ValueError(
                f"Cannot spatially filter {context.source}: source CRS is unknown; "
                "specify src_srs."
            )

        # Region.warp resolves both horizontal CRSs, including extended
        # vertical datum suffixes, without changing the caller's region.
        return self.region.copy().warp(srs, default="EPSG:4326").to_bbox()

    def _read_chunks(self):
        context = self.read_context()
        unknown = [name for name in self.columns or () if name not in context.fields]
        if unknown:
            raise ValueError(
                f"No such columns in {context.source}: {unknown}; "
                f"available: {list(context.fields)}"
            )

        crs = self.get_srs()
        bbox = self._bbox(context)
        start = 0
        while True:
            meta, fids, geometry, values = read(
                self.path,
                layer=context.layer,
                columns=self.columns,
                where=self.where,
                bbox=bbox,
                skip_features=start,
                max_features=self.chunk_size,
                return_fids=True,
            )
            if len(fids):
                yield {
                    "context": context,
                    # A geometry that can't be decoded becomes None, with a warning.
                    "geometry": None
                    if geometry is None
                    else from_wkb(geometry, on_invalid="warn"),
                    "fields": dict(zip(meta["fields"], values, strict=True)),
                    "fids": fids,
                    "crs": crs,
                }
            if len(fids) < self.chunk_size:
                return
            start += self.chunk_size
