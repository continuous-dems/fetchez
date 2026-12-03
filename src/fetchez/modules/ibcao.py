#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
fetchez.modules.ibcao
~~~~~~~~~~~~~~~~~~~~~

Fetch IBCAO v5.2 bathymetry and identifier grids from CEDA.
"""

import logging
from fetchez.modules import FetchModule

logger = logging.getLogger(__name__)


class IBCAO(FetchModule):
    name = "ibcao"
    meta_category = "Bathymetry"
    meta_desc = "International Bathymetric Chart of the Arctic Ocean"
    meta_agency = "GEBCO / IBCAO"
    meta_tags = ["bathymetry", "arctic", "dem", "tid", "sid"]
    meta_region = "Arctic"
    meta_resolution = "100, 200 or 400 m"
    meta_license = "ODC-By / attribution; not for navigation"
    meta_urls = {
        "home": "https://www.gebco.net/data-products/gridded-bathymetry-data/arctic-ocean",
        "doi": "https://doi.org/10.17043/ibcao-5.2",
    }
    BASE = "https://dap.ceda.ac.uk/bodc/gebco/ibcao/ibcao_v5.2"
    YEAR = 2026

    def __init__(
        self,
        layer="grid",
        resolution=100,
        include_tid=False,
        include_sid=False,
        **kwargs,
    ):
        super().__init__(name=self.name, **kwargs)
        aliases = {"ice": "grid", "bed": "sub_ice", "depth": "sub_ice"}
        self.layer = aliases.get(str(layer).lower(), str(layer).lower())
        self.resolution = int(resolution)
        self.include_tid = str(include_tid).lower() in ("true", "1", "yes")
        self.include_sid = str(include_sid).lower() in ("true", "1", "yes")
        if self.layer not in ("grid", "sub_ice", "tid", "sid"):
            raise ValueError(f"Unsupported IBCAO layer: {layer}")

        if self.resolution not in (100, 200, 400):
            raise ValueError("IBCAO resolution must be 100, 200 or 400 m")

        if self.layer in ("tid", "sid") and self.resolution != 100:
            raise ValueError("IBCAO identifier grids are available only at 100 m")

    def _asset(self, layer):
        r = self.resolution
        prefix = "ibcao_v5_2_2026"
        if layer in ("tid", "sid"):
            kind = "type" if layer == "tid" else "source"
            folder = f"100mx100m_data_{kind}_identifier_grid"
            filename = f"{prefix}_{layer}_100m.zip"
        else:
            ice = layer == "grid"
            folder = ("" if ice else "no_") + "greenland_ice_sheet_elevation_data"
            folder += f"/{r}mx{r}m_grid_cell_spacing/single_complete_bathymetric_grid"
            suffix = "ice" if ice else "depth"
            filename = f"{prefix}_{suffix}_{r}m.zip"
            if ice and r == 100:
                filename = f"{prefix}_100m_ice.zip"

        return f"{self.BASE}/{folder}/{filename}?download=1", filename

    def run(self):
        # Conservative latitude guard, not an exact projected footprint.
        if getattr(self, "wgs_region", None) is not None and self.wgs_region.ymax < 50:
            return

        if self.min_year is not None and int(self.min_year) > self.YEAR:
            return

        if self.max_year is not None and int(self.max_year) < self.YEAR:
            return

        layers = [self.layer]
        if self.include_tid:
            layers.append("tid")

        if self.include_sid:
            layers.append("sid")

        logger.info("IBCAO supplies complete grid archives, not regional subsets.")

        for layer in dict.fromkeys(layers):
            url, filename = self._asset(layer)
            self.add_entry_to_results(url=url, dst_fn=filename, data_type="archive")
