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
        *,
        pct_mode: str = "mean",
        rounding: str = "legacy",
        geographic: str = "allow",
    ):
        self.pct = pct
        self.x_bv = x_bv
        self.y_bv = y_bv
        self.x_inc = x_inc
        self.y_inc = y_inc
        self.pct_mode = pct_mode
        self.rounding = rounding
        self.geographic = geographic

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
            pct_mode=self.pct_mode,
            rounding=self.rounding,
            geographic=self.geographic,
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

    #     self.buffer_val = buffer_val
    #     self.buffer_pct = float(buffer_pct) if buffer_pct is not None else None
    #     self.buffer_pixels = float(buffer_pixels) if buffer_pixels is not None else None
    #     self.resolution = resolution
    #     self.pct_mode = pct_mode
    #     self.geographic = geographic

    #     modes = (
    #         self.buffer_val,
    #         self.buffer_pct,
    #         self.buffer_pixels,
    #     )

    #     n_modes = sum(value is not None for value in modes)

    #     if n_modes > 1:
    #         raise ValueError(
    #             "Specify only one of buffer_val, buffer_pct, or buffer_pixels."
    #         )

    #     if n_modes == 0:
    #         self.buffer_pct = 5.0

    #     for name, value in (
    #         ("buffer_pct", self.buffer_pct),
    #         ("buffer_pixels", self.buffer_pixels),
    #     ):
    #         if value is not None and (not math.isfinite(value) or value < 0):
    #             raise ValueError(f"{name} must be finite and non-negative.")

    #     if self.buffer_pixels is not None:
    #         if self.resolution is None:
    #             raise ValueError("buffer_pixels requires resolution.")

    #         if not self.buffer_pixels.is_integer():
    #             raise ValueError("buffer_pixels must be a whole number.")

    #     elif self.resolution is not None:
    #         raise ValueError("resolution requires buffer_pixels.")

    # @staticmethod
    # def _reference_point(region):
    #     """Return the region center in WGS84."""

    #     transformer = Transformer.from_crs(
    #         horizontal_crs(region.srs),
    #         "EPSG:4326",
    #         always_xy=True,
    #     )

    #     return transformer.transform(
    #         *region.center(),
    #         errcheck=True,
    #     )

    # def apply(self, config):
    #     bounds = config.get("region")

    #     if bounds is None:
    #         return config

    #     region = Region.from_list(
    #         bounds,
    #         srs=config.get("region-srs"),
    #     )

    #     if region is None or not region.valid_p():
    #         raise ValueError(f"[{self.name}] Invalid region: {bounds}")

    #     region.srs = region.srs or "EPSG:4326"

    #     buffered = region.copy()

    #     if self.buffer_pct is not None:
    #         buffered.buffer(
    #             pct=self.buffer_pct,
    #             pct_mode=self.pct_mode,
    #             geographic=self.geographic,
    #         )

    #     elif self.buffer_val is not None:
    #         at = self._reference_point(region)

    #         x_bv, y_bv = parse_increment_pair(
    #             self.buffer_val,
    #             crs=region.srs,
    #             at=at,
    #         )

    #         buffered.buffer(
    #             x_bv=x_bv,
    #             y_bv=y_bv,
    #             geographic=self.geographic,
    #         )

    #     elif self.buffer_pixels is not None:
    #         at = self._reference_point(region)

    #         x_inc, y_inc = parse_increment_pair(
    #             self.resolution,
    #             crs=region.srs,
    #             at=at,
    #         )

    #         buffered.buffer(
    #             x_bv=self.buffer_pixels * x_inc,
    #             y_bv=self.buffer_pixels * y_inc,
    #         )

    #     if not buffered.valid_p():
    #         raise ValueError(f"[{self.name}] Buffer produced invalid region.")

    #     config["region"] = buffered.to_list()

    #     config["region-srs"] = (
    #         region.srs if isinstance(region.srs, str) else region.srs.to_string()
    #     )

    #     logger.info(
    #         "[%s] Applied buffer to region: %s -> %s",
    #         self.name,
    #         region.format("gmt"),
    #         buffered.format("gmt"),
    #     )

    #     return config
