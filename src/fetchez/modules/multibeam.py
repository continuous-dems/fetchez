#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
fetchez.modules.multibeam
~~~~~~~~~~~~~~~~~~~~~~~~~

Fetch Multibeam bathymetry from NOAA NCEI, MBDB (ArcGIS), and R2R.

:copyright: (c) 2010 - 2026 Regents of the University of Colorado
:license: MIT, see LICENSE for more details.
"""

import os
import re
import logging
import requests
from tqdm.auto import tqdm
from io import StringIO
from typing import Optional, List, Tuple, cast

from fetchez import core
from fetchez.modules import FetchModule
from fetchez import utils
from fetchez import spatial
from fetchez import cli

logger = logging.getLogger(__name__)

# NOAA NCEI
NCEI_DATA_URL = "https://data.ngdc.noaa.gov/platforms/"
NCEI_SEARCH_URL = "https://gis.ngdc.noaa.gov/mapviewer-support/multibeam/files.groovy?"

# MBDB (ArcGIS)
# MBDB_FEATURES_URL = (
#    "https://gis.ngdc.noaa.gov/arcgis/rest/services/multibeam_datasets/FeatureServer"
# )
MBDB_FEATURES_URL = (
    "https://gis.ngdc.noaa.gov/arcgis/rest/services/multibeam_files/MapServer"
)

# R2R
R2R_API_URL = "https://service.rvdata.us/api/fileset/keyword/multibeam?"
R2R_PRODUCT_URL = "https://service.rvdata.us/api/product/?"


# =============================================================================
# Helper Functions
# =============================================================================
def _generated_url(url: str) -> str:
    """Insert NCEI's 'generated' directory before the file name."""

    parts = url.split("/")
    parts.insert(-1, "generated")
    return "/".join(parts)


def _parse_mbsystem_inf_geometry(inf_text: StringIO):
    """Parse spatial bounds and the 10x10 coverage mask into a Shapely geometry."""

    from shapely.geometry import box
    from shapely.ops import unary_union

    minmax = [0.0, 0.0, 0.0, 0.0]  # xmin, xmax, ymin, ymax
    found_bounds = False
    mask_rows = []

    for line in inf_text:
        parts = line.split()
        if not parts:
            continue

        # Parse Bounds
        if len(parts) > 1 and parts[0] == "Minimum":
            try:
                min_val = utils.float_or(parts[2])
                max_val = utils.float_or(parts[5])
                if min_val and max_val:
                    if parts[1] == "Longitude:":
                        minmax[0] = min_val  # xmin
                        minmax[1] = max_val  # xmax
                        found_bounds = True
                    elif parts[1] == "Latitude:":
                        minmax[2] = min_val  # ymin
                        minmax[3] = max_val  # ymax
                        found_bounds = True
            except (IndexError, ValueError):
                continue

        # Parse Coverage Mask Grid
        elif parts[0] == "CM:":
            mask_rows.append(parts[1:])

    if not found_bounds:
        return None

    xmin, xmax, ymin, ymax = minmax

    # If the mask is missing or incomplete, fall back to the bounding box
    if len(mask_rows) != 10 or any(len(row) != 10 for row in mask_rows):
        return box(xmin, ymin, xmax, ymax)

    # Generate Polygons for the Mask
    x_step = (xmax - xmin) / 10.0
    y_step = (ymax - ymin) / 10.0
    polygons = []

    for r_idx, row in enumerate(mask_rows):
        for c_idx, val in enumerate(row):
            if val == "1":
                cell_xmin = xmin + (c_idx * x_step)
                cell_xmax = cell_xmin + x_step
                # top-to-bottom (North-to-South)
                cell_ymax = ymax - (r_idx * y_step)
                cell_ymin = cell_ymax - y_step
                polygons.append(box(cell_xmin, cell_ymin, cell_xmax, cell_ymax))

    # Union all the smaller boxes into a single footprint
    return unary_union(polygons) if polygons else box(xmin, ymin, xmax, ymax)


def _parse_mbsystem_inf_bounds(
    inf_text: StringIO,
) -> Optional[Tuple[float, float, float, float]]:
    """Parse spatial bounds from an MBSystem .inf file content."""

    minmax = [0.0, 0.0, 0.0, 0.0]  # xmin, xmax, ymin, ymax
    found = False

    for line in inf_text:
        parts = line.split()
        if len(parts) > 1 and parts[0] == "Minimum":
            try:
                min_val = utils.float_or(parts[2])
                max_val = utils.float_or(parts[5])
                if min_val and max_val:
                    if parts[1] == "Longitude:":
                        minmax[0] = min_val  # xmin
                        minmax[1] = max_val  # xmax
                        found = True
                    elif parts[1] == "Latitude:":
                        minmax[2] = min_val  # ymin
                        minmax[3] = max_val  # ymax
                        found = True
            except (IndexError, ValueError):
                logger.debug("Could not parse multibeam inf bounds")
                continue

    return cast(tuple[float, float, float, float], minmax) if found else None


# =============================================================================
# Multibeam Module (NCEI)
# =============================================================================
@cli.cli_opts(
    help_text="NOAA NCEI Multibeam Bathymetry",
    processed="Prefer processed data (v2) over raw (v1) [Default: True]",
    survey_id="Filter by specific Survey ID (e.g. KM1009)",
    ship_id="Filter by Ship ID (e.g. Kilo Moana)",
    min_year="Filter by minimum year (e.g. 2010)",
    max_year="Filter by maximum year",
    want_inf="Also download associated .inf metadata files",
)
class Multibeam(FetchModule):
    name = "multibeam"
    meta_category = "Bathymetry"
    meta_desc = "NOAA NCEI Multibeam Bathymetry (Global)"
    meta_agency = "NOAA NCEI"
    meta_tags = ["bathymetry", "multibeam", "ocean", "sonar", "noaa", "ncei"]
    meta_region = "Global"
    meta_resolution = "Varies (10m - 100m)"
    meta_license = "Public Domain"
    meta_urls = {"home": "https://www.ngdc.noaa.gov/mgg/bathymetry/multibeam.html"}

    """Fetch multibeam bathymetric data from NOAA NCEI.

    This module queries the NCEI groovy script to find surveys intersecting
    the given region, then filters them by ship, survey, or year.
    """

    def __init__(
        self,
        processed: bool = True,
        survey_id: Optional[str] = None,
        exclude_survey_id: Optional[str] = None,
        ship_id: Optional[str] = None,
        exclude_ship_id: Optional[str] = None,
        min_year: Optional[int] = None,
        max_year: Optional[int] = None,
        want_inf: bool = True,
        **kwargs,
    ):
        super().__init__(name="multibeam", **kwargs)
        self.processed_p = processed
        self.survey_id = survey_id
        self.exclude_survey_id = exclude_survey_id
        self.ship_id = ship_id
        self.exclude_ship_id = exclude_ship_id
        self.min_year = utils.float_or(min_year)
        self.max_year = utils.float_or(max_year)
        self.want_inf = want_inf

    def check_for_generated_data(self, base_url: str) -> bool:
        """Check if a 'generated' directory exists for processed data."""

        try:
            # req = core.Fetch(base_url).fetch_req()
            # if req is None or req.status_code == 404:
            parts = base_url.split("/")
            parts.insert(-1, "generated")
            gen_url = "/".join(parts)
            response = requests.head(gen_url, timeout=5, allow_redirects=True)
            if response is not None and response.status_code in [200, 302]:
                return True
            return False
        except Exception:
            return False

    def run(self):
        """Run the multibeam fetches module."""

        if self.wgs_region is None:
            return []

        w, e, s, n = self.wgs_region
        params = {"geometry": f"{w},{s},{e},{n}"}

        logger.debug("Querying NCEI Multibeam database...")
        req = core.Fetch(NCEI_SEARCH_URL).fetch_req(params=params, timeout=30)

        if req is None or req.status_code != 200:
            logger.error(
                f"Failed to fetch multibeam request: {req.status_code if req else 'None'}"
            )
            return []

        # Parse Results
        surveys_found = {}

        lines = req.text.split("\n")
        count = 0

        for line in lines:
            if not line.strip():
                continue

            # Line format: data/../survey/ship/..
            parts = line.split(" ")[0].split("/")
            if len(parts) < 10:
                continue

            # .../platforms/ocean/mgg/multibeam/data/version/SHIP/SURVEY/...
            try:
                survey = parts[6]
                ship = parts[5]
                version = parts[9][-1]  # '1' or '2' usually
                filename = parts[-1]

                rel_path = "/".join(line.split("/")[3:]).split(" ")[0]
                data_url = f"{NCEI_DATA_URL}{rel_path}"

                date_match = re.search(r"([0-9]{8})", filename)
                date_str = date_match.group(0) if date_match else None
                year = int(date_str[:4]) if date_str else None

                if self.survey_id and survey not in self.survey_id.split("/"):
                    continue
                if self.exclude_survey_id and survey in self.exclude_survey_id.split(
                    "/"
                ):
                    continue
                if self.ship_id and ship.lower() not in [
                    x.lower() for x in self.ship_id.split("/")
                ]:
                    continue
                if self.exclude_ship_id and ship.lower() in [
                    x.lower() for x in self.exclude_ship_id.split("/")
                ]:
                    continue

                if self.min_year and year and year < self.min_year:
                    continue
                if self.max_year and year and year > self.max_year:
                    continue

                if survey not in surveys_found:
                    surveys_found[survey] = {"date": date_str, "versions": {}}

                if version not in surveys_found[survey]["versions"]:
                    surveys_found[survey]["versions"][version] = []

                local_path = filename  # flat directory structure inside survey folder
                surveys_found[survey]["versions"][version].append(
                    [data_url, local_path, "mb"]
                )
                count += 1

            except IndexError:
                continue

        if count == 0:
            logger.warning("No multibeam surveys found in region.")
            return

        logger.debug(f"Found {len(surveys_found)} relevant surveys.")

        with tqdm(
            total=len(surveys_found), desc="Scanning multibeam files...", leave=False
        ) as pbar:
            for _survey, data in surveys_found.items():
                versions = data["versions"]
                target_version = "2" if self.processed_p and "2" in versions else "1"
                if target_version not in versions:
                    if not self.processed_p:
                        # Add all versions
                        for v in versions:
                            self._add_version_files(versions[v])
                        continue
                    else:
                        # Dallback to v1 here.
                        continue

                # Process specific version files
                file_list = versions[target_version]
                if not file_list:
                    continue

                # Check for 'generated' directory (often holds the actual processed grids/data)
                use_generated = self.check_for_generated_data(file_list[0][0])

                final_files = []
                for f_entry in file_list:
                    url, dst, fmt = f_entry
                    if use_generated:
                        u_parts = url.split("/")
                        u_parts.insert(-1, "generated")
                        url = "/".join(u_parts)

                    final_files.append([url, dst, fmt])

                self._add_version_files(final_files)
                pbar.update()

        return self

    def _add_version_files(self, file_list: List[List[str]]):
        """Helper to add files to results."""

        for entry in file_list:
            url, dst, fmt = entry

            # Determine INF url
            base_url = utils.str_or(url)
            if base_url:
                base = base_url.replace(".gz", "")
                base = base_url.replace(".fbt", "")
                inf_url = f"{base}.inf" if not url.endswith(".inf") else url

            # Add Data File
            self.add_entry_to_results(
                url=url,
                dst_fn=dst,
                data_type=fmt,
                agency="NOAA NCEI",
                license="Public Domain",
            )

            if self.want_inf:
                # Add Metadata File
                self.add_entry_to_results(
                    url=inf_url,
                    dst_fn=dst + ".inf",
                    data_type="mb_inf",
                    agency="NOAA NCEI",
                )


# =============================================================================
# MBDB Module (ArcGIS)
# =============================================================================
@cli.cli_opts(
    help_text="NOAA MBDB (ArcGIS Feature Server)",
    swath_buffer=(
        "Also check files whose track passes within this many meters of the "
        "region, keeping those whose .inf coverage mask reaches it [Default: 0, off]"
    ),
)
class MBDB(FetchModule):
    name = "mbdb"
    meta_category = "Bathymetry"
    meta_desc = "NOAA Multibeam via ArcGIS Feature Server"
    meta_agency = "NOAA NCEI"
    meta_tags = ["bathymetry", "arcgis", "feature-server"]
    meta_region = "Global"
    meta_resolution = "Raw Swath Data"
    meta_license = "Academic / Public"
    meta_urls = {"home": "https://www.rvdata.us/"}

    """Fetch data via the NOAA Multibeam Bathymetry Database (MBDB)
    ArcGIS Feature Server.
    """

    def __init__(
        self,
        where: str = "1=1",
        layer: int = 0,
        want_inf: bool = True,
        want_check: bool = True,
        swath_buffer: float = 0.0,
        **kwargs,
    ):
        super().__init__(name="mbdb", **kwargs)
        self.where = where
        self.want_inf = want_inf
        self.layer = utils.int_or(layer, 0)
        self._mb_features_query_url = f"{MBDB_FEATURES_URL}/{self.layer}/query?"
        self.want_check = want_check
        self.swath_buffer = float(swath_buffer or 0)
        if not self.swath_buffer >= 0:
            raise ValueError(
                f"swath_buffer must be a distance in meters >= 0, not {swath_buffer!r}"
            )

    def check_inf_region(self, mb_url: str) -> Tuple[str, Optional[Tuple]]:
        """Fetch remote .inf file and parse its coverage mask geometry."""

        src_mb = utils.str_or(mb_url)
        if src_mb:
            inf_url = src_mb.replace(".fbt", ".inf")
            req = core.Fetch(inf_url).fetch_req()

            if req is not None and req.status_code == 200:
                with StringIO(req.text) as f:
                    return inf_url, _parse_mbsystem_inf_geometry(f)
        return "", None

    def check_for_generated_data(self, base_url: str) -> bool:
        """Check if a 'generated' directory exists for processed data."""

        return self.check_for_200(_generated_url(base_url))

    def check_for_200(self, data_url: str) -> bool:
        """Check if an fbt file exists."""

        return self._url_status(data_url) == "exists"

    def _url_status(self, url: str) -> str:
        """'exists', 'missing' or 'unknown'; see ``core.url_status``."""

        return core.url_status(url)

    def _query_features(self, params):
        """Return every feature matching the query, following the server's pages.

        The MapServer returns at most ``maxRecordCount`` features per request
        (2000) and sets ``exceededTransferLimit`` when more remain, so request
        pages by ``resultOffset`` until it stops. A failed page is logged and
        marks discovery as failed, so a partial list is never cached.
        """

        features = []
        offset = 0
        while True:
            page_params = {
                **params,
                "orderByFields": "OBJECTID ASC",
                "resultOffset": offset,
            }
            req = core.Fetch(self._mb_features_query_url).fetch_req(params=page_params)
            try:
                data = req.json() if req is not None else None
            except ValueError:
                data = None

            if not isinstance(data, dict) or not isinstance(data.get("features"), list):
                logger.error(
                    f"MBDB query failed at offset {offset}; "
                    f"{len(features)} surveys found before the failure."
                )
                self._discovery_failed = True
                return features

            page = data["features"]
            features.extend(page)
            if not data.get("exceededTransferLimit") or not page:
                return features
            offset += len(page)

    def run(self):
        """Run the MBDB fetching module."""

        if self.wgs_region is None:
            return []

        w, e, s, n = self.wgs_region
        params = {
            "where": self.where,
            "outFields": "*",
            "geometry": f"{w},{s},{e},{n}",
            "inSR": 4326,
            "outSR": 4326,
            "geometryType": "esriGeometryEnvelope",
            "f": "pjson",
            "returnGeometry": "true",
        }

        # The server matches the region against each file's ship track, often
        # just its first and last ping, but a swath reaches well past its track
        # in deep water. With swath_buffer, also ask for tracks within that
        # distance of the region, and keep those files only where their .inf
        # coverage mask reaches it. (The server rejects a distance of 0.)
        region_geom = None
        if self.swath_buffer > 0:
            params["distance"] = self.swath_buffer
            params["units"] = "esriSRUnit_Meter"
            region_geom = self.wgs_region.to_shapely()

        logger.debug("Querying MBDB ArcGIS Server...")
        features = self._query_features(params)
        logger.debug(f"MBDB found {len(features)} surveys.")

        unverified = []
        unread = []
        for feature in features:
            attrs = feature.get("attributes", {})
            data_file = attrs.get("DATA_FILE")
            survey_id = attrs.get("SURVEY_NAME")
            geom = feature.get("geometry", {})
            geom = spatial.normalize_geometry(geom)

            if not data_file:
                continue

            # data_file is .raw.gz, we want .fbt
            fbt_file = data_file.rsplit(".", 1)[0] + ".fbt"
            inf_file = data_file.rsplit(".", 1)[0] + ".inf"
            download_url = f"{NCEI_DATA_URL}{fbt_file}"
            inf_url = f"{NCEI_DATA_URL}{inf_file}"

            # All fbt files should be in generated by now; with want_check,
            # fall back to the plain path only if the generated one is absent.
            status = self._url_status(_generated_url(download_url))
            if status == "missing" and self.want_check:
                status = self._url_status(download_url)
            else:
                download_url = _generated_url(download_url)
                inf_url = _generated_url(inf_url)

            if status == "missing":
                continue

            inf_error = None
            try:
                _, mask_geom = self.check_inf_region(download_url)
            except core.FetchError as exc:
                logger.debug(f"MBDB could not read {inf_url}: {exc}")
                mask_geom, inf_error = None, exc

            if (
                region_geom is not None
                and geom is not None
                and not geom.intersects(region_geom)
            ):
                # Found only through swath_buffer: keep it only if its .inf
                # coverage mask reaches the region. Without a readable .inf it
                # is left out, and an unreachable server keeps the list uncached.
                if mask_geom is None:
                    if isinstance(inf_error, core.FetchRetryExhausted):
                        unread.append(download_url)
                    continue
                if not mask_geom.intersects(region_geom):
                    continue

            if status == "unknown":
                logger.warning(f"MBDB could not check {download_url}; keeping it.")
                unverified.append(download_url)

            try:
                results_geom = mask_geom.export_to_wkt()
                results_geom = spatial.normalize_geometry(mask_geom)
            except Exception:
                results_geom = geom

            # print(mask_geom)
            # Pass the geometry to the entry
            # results_geom = spatial.norm
            self.add_entry_to_results(
                url=download_url,
                dst_fn=os.path.basename(download_url),
                data_type="mbs",
                survey_id=survey_id,
                agency="NOAA NCEI",
                license="Public Domain",
                geometry=results_geom,
            )
            if self.want_inf:
                # Add Metadata File
                self.add_entry_to_results(
                    url=inf_url,
                    dst_fn=os.path.basename(inf_url),
                    data_type="mb_inf",
                    agency="NOAA NCEI",
                )

        if unverified:
            logger.error(
                f"MBDB could not check {len(unverified)} of {len(features)} survey "
                "files (server busy or unreachable); they are listed unverified "
                "and the list is not cached."
            )
            self._discovery_failed = True
        if unread:
            logger.error(
                f"MBDB could not read the .inf of {len(unread)} files whose track "
                "passes near the region (server busy or unreachable); they are "
                "left out and the list is not cached."
            )
            self._discovery_failed = True
        return self


# =============================================================================
# R2R Module
# =============================================================================
@cli.cli_opts(help_text="Rolling Deck to Repository (R2R) Multibeam")
class R2R(FetchModule):
    name = "r2r"
    meta_category = "Bathymetry"
    meta_desc = "Rolling Deck to Repository (R2R) Multibeam"
    meta_agency = "NSF / R2R"
    meta_tags = ["bathymetry", "research-vessels", "academic", "r2r"]
    meta_region = "Global"
    meta_resolution = "Raw Swath Data"
    meta_license = "Academic / Public"
    meta_urls = {"home": "https://www.rvdata.us/"}

    """Fetch multibeam data from the Rolling Deck to Repository (R2R) program."""

    def __init__(self, **kwargs):
        super().__init__(name="R2R", **kwargs)

    def run(self):
        """Run the R2R fetching module."""

        if self.wgs_region is None:
            return []

        # R2R expects WKT polygon
        wkt = spatial.region_to_wkt(self.wgs_region)
        params = {"spatial_bounds": wkt}

        logger.debug("Querying R2R API...")
        req = core.Fetch(R2R_API_URL).fetch_req(params=params)
        if req is None:
            return []

        data = req.json().get("data", [])
        logger.debug(f"R2R found {len(data)} cruises.")

        for item in data:
            cruise_id = item.get("cruise_id")
            if not cruise_id:
                continue

            # Fetch Products for Cruise
            prod_url = f"{R2R_PRODUCT_URL}cruise_id={cruise_id}"
            prod_req = core.Fetch(prod_url).fetch_req()

            if prod_req and prod_req.status_code == 200:
                products = prod_req.json().get("data", [])
                for prod in products:
                    if prod.get("datatype_name") == "Bathymetry":
                        actual_url = prod.get("actual_url")
                        if actual_url:
                            self.add_entry_to_results(
                                url=actual_url,
                                dst_fn=os.path.basename(actual_url),
                                data_type="r2rBathymetry",
                                agency="R2R",
                                license="Academic / Public",
                            )
        return self
