#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
fetchez.recipes.modifiers.region_buffer
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Modifies the recipes region value by buffering it.

:copyright: (c) 2010-2026 Regents of the University of Colorado
:license: MIT, see LICENSE for more details.
"""

import logging


from fetchez.recipes.modifiers import BaseModifier
from fetchez.spatial import (
    Region,
)

logger = logging.getLogger(__name__)


class RegionBufferModifier(BaseModifier):
    name = "region-buffer"

    meta_desc = (
        "Expand the target region by a coordinate distance, "
        "percentage, or number of grid pixels."
    )

    def __init__(
        self,
        pct: float = 5,
        x_bv: float | str | None = None,
        y_bv: float | str | None = None,
        x_inc: float | str | None = None,
        y_inc: float | str | None = None,
    ):
        self.pct = pct
        self.x_bv = x_bv
        self.y_bv = y_bv
        self.x_inc = x_inc
        self.y_inc = y_inc

    def apply(self, config):
        bounds = config.get("region")

        if bounds is None:
            return config

        region = Region.from_list(
            bounds,
            srs=config.get("region-srs"),
        )

        if region is None or not region.valid_p():
            raise ValueError(f"[{self.name}] Invalid region: {bounds}")

        region.srs = region.srs or "EPSG:4326"

        buffered = region.copy()

        buffered.buffer(
            pct=self.pct,
            x_bv=self.x_bv,
            y_bv=self.y_bv,
            x_inc=self.x_inc,
            y_inc=self.y_inc,
        )

        if not buffered.valid_p():
            raise ValueError(f"[{self.name}] Buffer produced invalid region.")

        config["region"] = buffered.to_list()

        config["region-srs"] = (
            region.srs if isinstance(region.srs, str) else region.srs.to_string()
        )

        logger.info(
            "[%s] Applied buffer to region: %s -> %s",
            self.name,
            region.format("gmt"),
            buffered.format("gmt"),
        )

        return config
