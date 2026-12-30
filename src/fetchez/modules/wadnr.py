#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
fetchez.modules.wadnr
~~~~~~~~~~~~~~~~~~~~~

Fetch LiDAR products from the Washington State DNR LiDAR Portal.

:copyright: (c) 2010 - 2026 Regents of the University of Colorado
:license: MIT, see LICENSE for details.
"""

import hashlib
import json
import logging
import math
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from fetchez import cli, core, spatial
from fetchez.modules import FetchModule

logger = logging.getLogger(__name__)

WA_DNR_BASE = "https://lidarportal.dnr.wa.gov"
WA_DNR_PROJECT_URL = f"{WA_DNR_BASE}/project"
WA_DNR_DOWNLOAD_URL = f"{WA_DNR_BASE}/download"
HEADERS = {**core.R_HEADERS, "Referer": f"{WA_DNR_BASE}/"}


def _polygon(region):
    w, e, s, n = region.w, region.e, region.s, region.n
    return {
        "type": "Polygon",
        "coordinates": [[[w, s], [w, n], [e, n], [e, s], [w, s]]],
    }


def _dataset_region(dataset):
    bounds = tuple(float(dataset[key]) for key in ("XMin", "XMax", "YMin", "YMax"))
    w, e, s, n = bounds
    if not all(math.isfinite(v) for v in bounds) or not (
        -180 <= w < e <= 180 and -90 <= s < n <= 90
    ):
        raise ValueError(f"Invalid geographic bounds: {bounds}")
    return spatial.Region(*bounds, srs="EPSG:4326")


@cli.cli_opts(
    help_text="Washington State DNR LiDAR",
    filter="Filter projects by name (case-insensitive substring).",
    project_id="Filter by catalog project ID (integer).",
    dataset_id="Filter by downloadable dataset ID (integer).",
    product="Dataset name (DTM, DSM, Point Cloud, etc.; 'all' for all products).",
)
class WADNR(FetchModule):
    """Discover portal datasets and download clipped ZIP archives.

    By default select bare-earth DTM products. An explicit dataset_id selects
    that dataset regardless of product. Bounds are catalog envelopes, not
    exact survey footprints.
    """

    name = "wadnr"
    meta_category = "Topography"
    meta_desc = "Washington State DNR LiDAR"
    meta_agency = "WA DNR"
    meta_tags = ["lidar", "washington", "dnr", "wa", "elevation", "point-cloud"]
    meta_region = "Washington State"
    meta_resolution = "High-Res LiDAR"
    meta_license = "Public Domain"
    meta_urls = {"home": WA_DNR_BASE + "/", "catalog": WA_DNR_PROJECT_URL}

    def __init__(
        self, filter=None, project_id=None, dataset_id=None, product="DTM", **kwargs
    ):
        super().__init__(**kwargs)
        self.name_filter = filter.casefold() if filter else None
        self.project_id = int(project_id) if project_id is not None else None
        self.dataset_id = int(dataset_id) if dataset_id is not None else None
        self.product = product.strip().casefold()
        if not self.product:
            raise ValueError("product must be a dataset name or 'all'")
        self.headers = HEADERS.copy()

    def _generate_cache_key(self):
        # The previous catalog used unrelated ArcGIS layer IDs. Never restore
        # those obsolete download entries, even for an otherwise identical AOI.
        return f"project-v1_{super()._generate_cache_key()}"

    def run(self):
        """Populate results from the public project catalog."""
        self.results = []
        with self.make_fetch(WA_DNR_PROJECT_URL, headers=self.headers) as fetch:
            with fetch.fetch_req() as response:
                try:
                    projects = response.json()
                except ValueError as exc:
                    raise core.FetchError(
                        "Invalid WA DNR project catalog JSON"
                    ) from exc

        if not isinstance(projects, list):
            raise core.FetchError("Expected a list of WA DNR projects")

        aoi = self.wgs_region
        geojson = json.dumps(_polygon(aoi), separators=(",", ":"))
        seen = set()
        for project in projects:
            try:
                project_id = int(project["ID"])
                project_name = project["name"]
                datasets = project["datasets"]
                if not isinstance(project_name, str) or not isinstance(datasets, list):
                    raise ValueError("Invalid project name or datasets")

            except (KeyError, TypeError, ValueError) as exc:
                raise core.FetchError("Invalid WA DNR project record") from exc

            if self.project_id is not None and project_id != self.project_id:
                continue

            if self.name_filter and self.name_filter not in project_name.casefold():
                continue

            for dataset in datasets:
                try:
                    dataset_id = int(dataset["ID"])
                    product = dataset["name"]
                    if not isinstance(product, str):
                        raise ValueError("Invalid dataset name")

                except (KeyError, TypeError, ValueError) as exc:
                    raise core.FetchError(
                        f"Invalid dataset in WA DNR project {project_id}"
                    ) from exc

                if self.dataset_id is not None:
                    if dataset_id != self.dataset_id:
                        continue

                elif self.product != "all" and product.casefold() != self.product:
                    continue

                if dataset_id in seen:
                    continue

                try:
                    bounds = _dataset_region(dataset)
                except (KeyError, TypeError, ValueError) as exc:
                    logger.warning("Skipping WA DNR dataset %s: %s", dataset_id, exc)
                    continue

                # Both regions are already WGS84. Intersect their envelopes,
                # excluding edge-only contact (no area to download).
                w, e = max(aoi.w, bounds.w), min(aoi.e, bounds.e)
                s, n = max(aoi.s, bounds.s), min(aoi.n, bounds.n)
                if w >= e or s >= n:
                    continue

                coverage = spatial.Region(w, e, s, n, srs="EPSG:4326")

                url = f"{WA_DNR_DOWNLOAD_URL}?{urlencode({'ids': dataset_id, 'geojson': geojson})}"
                request_id = hashlib.sha256(url.encode("utf-8")).hexdigest()[:20]
                self.add_entry_to_results(
                    url=url,
                    dst_fn=f"wa_dnr_{dataset_id}_{request_id}.zip",
                    data_type="lidar",
                    title=f"{project_name} - {product}",
                    geometry=_polygon(coverage),
                    # The portal only publishes dataset bounding boxes, not footprints;
                    # label them so inventory readers don't mistake them for coverage.
                    geometry_kind="bounding_box",
                    geometry_source="wa_dnr_catalog_bounds",
                    metadata={
                        "project_id": project_id,
                        "project_name": project_name,
                        "dataset_id": dataset_id,
                        "product": product,
                        "project_geometry": _polygon(bounds),
                        "geometry_is_bbox": True,
                    },
                )
                seen.add(dataset_id)

        logger.info("Found %d WA DNR datasets.", len(self.results))
        return self

    def fetch_entry(
        self, entry, check_size=True, retries=core.DEFAULT_TRIES, verbose=True
    ):
        """Acquire a portal-issued cookie and download in the same session."""
        # A manifest hook may have replaced the source with another URL.
        parsed = urlsplit(entry["url"])
        if (parsed.scheme, parsed.netloc, parsed.path) != (
            "https",
            "lidarportal.dnr.wa.gov",
            "/download",
        ):
            return super().fetch_entry(
                entry, check_size=check_size, retries=retries, verbose=verbose
            )

        try:
            if (
                self.context is not None
                and self.context.execution.cancel_event.is_set()
            ):
                raise core.FetchCancelled("Fetch cancelled")

            dst = Path(entry["dst_fn"])
            if (
                not self.overwrite
                and dst.is_file()
                and (not check_size or dst.stat().st_size > 0)
            ):
                entry["status"] = 0
                return 0

            # One session per acquisition; no dependency on run() having run.
            with core.fetchezSession() as session:
                catalog = self.make_fetch(
                    WA_DNR_PROJECT_URL, headers=self.headers, session=session
                )
                with catalog.fetch_req(tries=retries):
                    # The cookie is processed from response headers. Do not
                    # download/parse the full catalog again just to get it.
                    pass

                if not any(
                    c.name == "dlgate" and not c.is_expired() for c in session.cookies
                ):
                    raise core.FetchError(
                        "WA DNR portal did not issue a valid download cookie"
                    )

                download = self.make_fetch(
                    entry["url"], headers=self.headers, session=session
                )
                status = download.fetch_file(
                    dst,
                    overwrite=self.overwrite,
                    check_size=check_size,
                    tries=retries,
                    verbose=verbose,
                )
            entry["status"] = status
            return status
        except core.FetchCancelled:
            raise
        except Exception:
            entry["status"] = -1
            raise
