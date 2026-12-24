"""WA DNR downloads: entries must use the portal's direct download URL.

The DNR lidar portal's ``/download`` endpoint now streams the zip itself
instead of returning JSON with a ``"url"``, and it answers 403 when a
request combines ``format=json`` with ``geojson``. The module should build
the clipped download URL (``ids`` + ``geojson``) as the entry URL, without
making a request per project while listing.

The ``health`` test at the bottom checks the live portal. It is skipped
unless selected with ``pytest -m health``.
"""

import json
import math
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
import requests

from fetchez import spatial
from fetchez.modules import wadnr

# Commencement Bay, Tacoma
BOUNDS = (-122.46, -122.36, 47.24, 47.31)
REGION = spatial.Region(*BOUNDS, srs="EPSG:4326")


def to_mercator(lon, lat):
    x = lon * 20037508.34 / 180
    y = math.log(math.tan((90 + lat) * math.pi / 360)) / (math.pi / 180)
    return x, y * 20037508.34 / 180


def extent(w, e, s, n):
    xmin, ymin = to_mercator(w, s)
    xmax, ymax = to_mercator(e, n)
    return {"xmin": xmin, "ymin": ymin, "xmax": xmax, "ymax": ymax}


LAYERS = {
    "layers": [
        {  # overlaps the region; sub-layer "1820x" gives project id 1819
            "name": "tacoma leafon 2024",
            "extent": extent(-122.6, -122.3, 47.1, 47.4),
            "subLayers": [{"name": "1820x"}],
        },
        {  # far away (eastern Washington)
            "name": "spokane 2020",
            "extent": extent(-117.6, -117.2, 47.5, 47.8),
            "subLayers": [{"name": "1500x"}],
        },
    ]
}


class FakeResponse:
    status_code = 200

    def json(self):
        return LAYERS


class FakeFetch:
    urls: list = []

    def __init__(self, url):
        FakeFetch.urls.append(url)

    def fetch_req(self, *args, **kwargs):
        return FakeResponse()


@pytest.fixture
def fake_fetch(monkeypatch):
    FakeFetch.urls = []
    monkeypatch.setattr(wadnr.core, "Fetch", FakeFetch)
    return FakeFetch


def test_entry_uses_direct_download_url_clipped_to_region(fake_fetch, tmp_path):
    mod = wadnr.WADNR(src_region=REGION, outdir=str(tmp_path))
    mod.run()

    assert len(mod.results) == 1
    entry = mod.results[0]
    url = urlparse(entry["url"])
    query = parse_qs(url.query)

    assert f"{url.scheme}://{url.netloc}{url.path}" == wadnr.WA_DNR_DOWNLOAD_URL
    assert query["ids"] == ["1819"]
    assert "format" not in query  # format=json + geojson is refused with 403
    w, e, s, n = BOUNDS
    assert json.loads(query["geojson"][0])["coordinates"] == [
        [[w, s], [e, s], [e, n], [w, n], [w, s]]
    ]
    assert Path(entry["dst_fn"]).name == "wa_dnr_1819_tacoma_leafon_2024.zip"
    assert entry["metadata"]["title"] == "tacoma leafon 2024"


def test_listing_makes_no_download_requests(fake_fetch, tmp_path):
    """Only the layer metadata is requested; downloads happen later."""
    wadnr.WADNR(src_region=REGION, outdir=str(tmp_path)).run()
    assert fake_fetch.urls == [wadnr.WA_DNR_LAYERS_URL]


def test_name_filter_still_applies(fake_fetch, tmp_path):
    mod = wadnr.WADNR(src_region=REGION, filter="spokane", outdir=str(tmp_path))
    mod.run()
    assert mod.results == []


@pytest.fixture
def only_when_selected(request):
    if "health" not in (request.config.getoption("markexpr") or ""):
        pytest.skip("live service check; run with: pytest -m health")


@pytest.mark.health
def test_wadnr_service_health(only_when_selected, tmp_path):
    """The live portal lists projects and serves a clipped zip for one of them."""
    mod = wadnr.WADNR(src_region=REGION, outdir=str(tmp_path), use_cache=False)
    mod.run()
    assert mod.results, (
        "No WA DNR projects found over Tacoma; the layer service may have changed."
    )

    url = mod.results[0]["url"]
    # Stream so only the headers are read, not the (large) zip.
    with requests.get(url, stream=True, timeout=60) as r:
        assert r.status_code == 200, f"Download returned HTTP {r.status_code}: {url}"
        disposition = r.headers.get("Content-Disposition", "")
        content_type = r.headers.get("Content-Type", "")
        assert "attachment" in disposition or "zip" in content_type, (
            f"Download no longer returns a zip (Content-Type: {content_type!r}); "
            "the endpoint may have changed."
        )
