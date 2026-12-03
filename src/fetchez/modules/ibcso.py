#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
fetchez.modules.ibcao
~~~~~~~~~~~~~~~~~~~~~

Fetch the IBCSO annual bathymetry and identifier GeoTIFFs.
"""

import logging
from fetchez.modules import FetchModule

logger = logging.getLogger(__name__)


class IBCSO(FetchModule):
    name = "ibcso"
    meta_category = "Bathymetry"
    meta_desc = "International Bathymetric Chart of the Southern Ocean"
    meta_agency = "AWI / GEBCO / IBCSO"
    meta_tags = ["bathymetry", "antarctic", "dem", "tid", "rid"]
    meta_region = "Southern Ocean"
    meta_resolution = "500 m"
    meta_license = "CC-BY"
    meta_urls = {
        "home": "https://ibcso.org/",
        "release": "https://ibcso.org/ibcso-2025-annual-release/",
    }
    BASE = "https://ibcso.org/wp-content/uploads/_ANNUAL"
    YEAR = 2025  # Release documented when this module was drafted.
    ASSETS = {
        "grid": "IBCSO_ice-surface.tif",
        "sub_ice": "IBCSO_bed.tif",
        "tid": "IBCSO_TID.tif",
        "rid": "IBCSO_RID.tif",
    }

    def __init__(self, layer="grid", include_tid=False, include_rid=False, **kwargs):
        super().__init__(name=self.name, **kwargs)
        aliases = {"ice": "grid", "bed": "sub_ice", "depth": "sub_ice"}
        self.layer = aliases.get(str(layer).lower(), str(layer).lower())
        self.include_tid = str(include_tid).lower() in ("true", "1", "yes")
        self.include_rid = str(include_rid).lower() in ("true", "1", "yes")
        if self.layer not in self.ASSETS:
            raise ValueError(f"Unsupported IBCSO layer: {layer}")

    def run(self):
        # Conservative latitude guard, not an exact projected footprint.
        if getattr(self, "wgs_region", None) is not None and self.wgs_region.ymin > -40:
            return

        if self.min_year is not None or self.max_year is not None:
            raise ValueError(
                "IBCSO annual URLs are mutable; year filtering is unsupported"
            )

        layers = [self.layer]
        if self.include_tid:
            layers.append("tid")

        if self.include_rid:
            layers.append("rid")

        logger.info("IBCSO supplies complete grids, not regional subsets.")

        for layer in dict.fromkeys(layers):
            filename = self.ASSETS[layer]
            self.add_entry_to_results(
                url=f"{self.BASE}/{filename}", dst_fn=filename, data_type="rasterio"
            )
