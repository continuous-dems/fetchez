#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
fetchez.modules.ausseabed
~~~~~~~~~~~~~~~~~~~~~~~~~

Discover public AusSeabed survey and compilation downloads via WFS 2.0.
"""

import hashlib
import json
import logging
import re
from pathlib import PurePosixPath
from urllib.parse import urlencode, urlsplit, unquote
from urllib.request import Request, urlopen

from fetchez.fred import entry_geometry_fields
from fetchez.modules import FetchModule
from fetchez.utils.misc import str2bool

logger = logging.getLogger(__name__)


def _footprint(geometries):
    """Union the WFS geometries of every index record that shares one file."""
    from shapely.errors import GEOSException
    from shapely.geometry import mapping, shape
    from shapely.ops import unary_union

    shapes = []
    for geometry in geometries:
        try:
            candidate = shape(geometry)
        except (AttributeError, GEOSException, KeyError, TypeError, ValueError):
            continue
        if not candidate.is_empty and candidate.is_valid:
            shapes.append(candidate)
    if not shapes:
        return None
    return mapping(shapes[0] if len(shapes) == 1 else unary_union(shapes))


class AusSeabed(FetchModule):
    name = "ausseabed"
    meta_category = "Bathymetry"
    meta_desc = "AusSeabed marine survey and compilation products"
    meta_agency = "Geoscience Australia / AusSeabed"
    meta_region = "Australia and adjacent marine regions"
    meta_resolution = "Variable"
    meta_license = "Product-specific; generally CC BY 4.0"
    meta_tags = ["bathymetry", "multibeam", "australia", "wfs"]
    meta_urls = {
        "home": "https://www.ausseabed.gov.au/",
        "wfs": "https://warehouse.ausseabed.gov.au/geoserver/ows",
    }
    LAYERS = {
        "survey": "ausseabed:MARINEDATAREGISTER_ACQUISITIONS_INDEX",
        "compilation": "ausseabed:MARINEDATAREGISTER_COMPILATIONS_INDEX",
    }

    def __init__(
        self,
        source="survey",
        product="bathymetry",
        survey=None,
        bathy_type=None,
        published_only=True,
        page_size=500,
        index_url=None,
        timeout=60,
        **kwargs,
    ):
        super().__init__(name=self.name, **kwargs)
        self.source = str(source).lower()
        if self.source not in (*self.LAYERS, "all"):
            raise ValueError("source must be survey, compilation or all")

        self.product = str(product).strip().casefold() if product else "all"
        self.survey = str(survey).casefold() if survey else None
        self.bathy_type = str(bathy_type).casefold() if bathy_type else None
        flag = str2bool(published_only)

        self.published_only = flag
        self.page_size = int(page_size)
        self.timeout = float(timeout)
        if not 1 <= self.page_size <= 10000 or self.timeout <= 0:
            raise ValueError("Invalid page_size or timeout")

        self.index_url = index_url or self.meta_urls["wfs"]

    def _get_json(self, params):
        sep = "&" if "?" in self.index_url else "?"
        req = Request(
            self.index_url + sep + urlencode(params),
            headers={"Accept": "application/json", "User-Agent": "fetchez"},
        )
        with urlopen(req, timeout=self.timeout) as response:
            data = json.load(response)

        if data.get("type") != "FeatureCollection" or not isinstance(
            data.get("features"), list
        ):
            raise ValueError("AusSeabed WFS did not return a FeatureCollection")

        return data

    def _features(self, layer, bbox):
        params = dict(
            service="WFS",
            version="2.0.0",
            request="GetFeature",
            typeNames=layer,
            outputFormat="application/json",
            srsName="CRS:84",
            count=self.page_size,
            bbox=bbox,
        )
        # The acquisition schema is verified; compilation sorting is not.
        if layer == self.LAYERS["survey"]:
            params["sortBy"] = "NAME A"

        offset = 0
        seen_pages = set()
        while True:
            data = self._get_json(dict(params, startIndex=offset))
            features = data["features"]
            if not features:
                return

            signature = hashlib.sha256(
                json.dumps(features, sort_keys=True).encode()
            ).hexdigest()
            if signature in seen_pages:
                raise RuntimeError("AusSeabed WFS repeated a page")

            seen_pages.add(signature)
            yield from features
            offset += len(features)
            total = data.get("numberMatched", data.get("totalFeatures"))
            if str(total).isdigit() and offset >= int(total):
                return

    @staticmethod
    def _year(value):
        match = re.match(r"^(\d{4})-", str(value or ""))
        return int(match.group(1)) if match else None

    def _matches(self, p):
        def text(key):
            return str(p.get(key) or "").strip().casefold()

        if self.published_only and text("PRODUCT_STATUS") != "published":
            return False

        if text("EMBARGO") not in ("", "no", "false", "0"):
            return False

        if self.product != "all" and self.product != text("PRODUCT_TYPE"):
            return False

        if self.survey and not any(
            self.survey in text(k)
            for k in ("NAME", "SUBMITTED_NAME", "SURVEYID", "GAID", "NEWGAID")
        ):
            return False

        if self.bathy_type and self.bathy_type not in text("BATHY_TYPES"):
            return False

        start, end = self._year(p.get("START_DATE")), self._year(p.get("END_DATE"))
        start, end = start or end, end or start
        lo, hi = getattr(self, "min_year", None), getattr(self, "max_year", None)
        if lo is not None and (end is None or end < int(lo)):
            return False

        if hi is not None and (start is None or start > int(hi)):
            return False

        return True

    @staticmethod
    def _asset(url):
        if not isinstance(url, str):
            return None

        url = url.strip()
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            return None

        if parts.hostname.casefold() in ("doi.org", "dx.doi.org"):
            return None

        filename = PurePosixPath(unquote(parts.path)).name
        suffix = PurePosixPath(filename).suffix.lower()
        dtype = {
            ".zip": "archive",
            ".tif": "rasterio",
            ".tiff": "rasterio",
            ".nc": "netcdf",
        }.get(suffix)
        if not dtype or not filename or any(c in filename for c in ("\\", "\x00")):
            return None

        return url, filename, dtype

    def run(self):
        region = getattr(self, "wgs_region", None)
        if region is None:
            raise ValueError("AusSeabed requires a bounded region (-R)")

        w, e, s, n = region.xmin, region.xmax, region.ymin, region.ymax
        if not (-180 <= w <= 180 and -180 <= e <= 180 and -90 <= s < n <= 90) or w == e:
            raise ValueError("Invalid WGS84 region")

        if (w, e, s, n) == (-180, 180, -90, 90):
            raise ValueError("AusSeabed requires a bounded region (-R)")

        boxes = [(w, e)] if w < e else [(w, 180), (-180, e)]
        sources = self.LAYERS if self.source == "all" else [self.source]
        assets = {}
        skipped = set()
        for source in sources:
            for west, east in boxes:
                if west == east:
                    continue

                bbox = f"{west},{s},{east},{n},CRS:84"
                for feature in self._features(self.LAYERS[source], bbox):
                    p = feature.get("properties") or {}
                    if not self._matches(p):
                        continue

                    asset = self._asset(p.get("DATA_URL"))
                    if asset is None:
                        skipped.add(str(p.get("DATA_URL")))
                        continue

                    url, filename, dtype = asset
                    record = {
                        "source_index": source,
                        "feature_id": feature.get("id"),
                        "properties": p,
                    }
                    if url not in assets:
                        assets[url] = (filename, dtype, [record], [])
                    elif record not in assets[url][2]:
                        assets[url][2].append(record)
                    if feature.get("geometry"):
                        assets[url][3].append(feature["geometry"])

        for url, (filename, dtype, records, geometries) in assets.items():
            p = records[0]["properties"]
            # Always disambiguate by URL, independent of AOI or discovery order.
            stem = PurePosixPath(filename).stem
            suffix = PurePosixPath(filename).suffix
            token = hashlib.sha256(url.encode()).hexdigest()[:12]
            self.add_entry_to_results(
                url=url,
                dst_fn=f"{stem}_{token}{suffix}",
                data_type=dtype,
                metadata={
                    "title": p.get("NAME"),
                    "survey_id": p.get("SURVEYID"),
                    "metadata_url": p.get("META_URL"),
                    "license": p.get("LEGAL_CONSTRAINTS"),
                    "ausseabed": records,
                },
                **entry_geometry_fields(
                    _footprint(geometries),
                    source="wfs_feature_geometry",
                    kind="footprint",
                ),
            )
        if skipped:
            logger.warning(
                "AusSeabed skipped %d distinct non-file links: %s",
                len(skipped),
                ", ".join(sorted(skipped)[:5]),
            )

        logger.info("AusSeabed discovered %d downloadable assets", len(assets))
        return self
