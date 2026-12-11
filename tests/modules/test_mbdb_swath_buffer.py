"""MBDB can list files whose swath reaches the region when their track does not.

The multibeam_files MapServer indexes each file by its ship track, often just
the first and last ping, and a query returns the files whose track crosses the
region. In deep water a swath reaches kilometers to either side of its track,
so a small region can be covered by a file whose track passes outside it
(#601). ``swath_buffer`` widens the query by that many meters, and a file found
only that way is listed when its .inf coverage mask intersects the region.
"""

import json
import logging
from typing import ClassVar

import pytest
import requests

from fetchez import core, spatial
from fetchez.modules import multibeam

LOGGER = "fetchez.modules.multibeam"

# The case from #601: RB1604's 0021_20160519_190459_RB.all.mb58 (EM122, ~3 km
# deep) covers this region, but its 2-vertex track passes ~1.9 km to the east.
REGION = spatial.Region(-123.38, -123.33, 36.97, 37.02, srs="EPSG:4326")

RB1604 = (
    "ocean/ships/ronald_h._brown/RB1604/multibeam/data/version1/MB/em122/"
    "0021_20160519_190459_RB.all.mb58.gz"
)
RB1604_TRACK = [[-123.0397648, 36.6205557], [-123.4165324, 37.1845500]]
# Limits and coverage mask from the file's .inf at NCEI.
RB1604_INF = """\
Limits:
Minimum Longitude:    -123.484196089   Maximum Longitude:    -122.999372533
Minimum Latitude:       36.591546580   Maximum Latitude:       37.197252358

Coverage Mask:
CM dimensions: 10 10
CM:   1 1 1 0 0 0 0 0 0 0
CM:   1 1 1 1 0 0 0 0 0 0
CM:   1 1 1 1 0 0 0 0 0 0
CM:   1 1 1 1 0 0 0 0 0 0
CM:   0 1 1 1 0 0 0 0 0 0
CM:   0 1 1 1 1 0 0 0 0 0
CM:   0 1 1 1 1 1 0 0 0 0
CM:   0 1 1 1 1 1 1 1 1 0
CM:   0 0 0 1 1 1 1 1 1 1
CM:   0 0 0 0 0 0 1 1 1 1
"""

# A file whose track crosses the region.
CROSSING = "ocean/ships/x/v1/MB/crossing.mb58.gz"
CROSSING_TRACK = [[-123.36, 36.90], [-123.35, 37.10]]
CROSSING_INF = """\
Minimum Longitude:    -123.400000000   Maximum Longitude:    -123.310000000
Minimum Latitude:       36.880000000   Maximum Latitude:       37.120000000
"""

# A file whose track passes ~1.8 km east of the region, with soundings only
# east of -123.32, so its swath does not reach the region.
NEARBY = "ocean/ships/x/v1/MB/nearby.mb58.gz"
NEARBY_TRACK = [[-123.31, 36.90], [-123.31, 37.10]]
NEARBY_INF = """\
Minimum Longitude:    -123.320000000   Maximum Longitude:    -123.250000000
Minimum Latitude:       36.900000000   Maximum Latitude:       37.100000000
"""


def _url(data_file, suffix):
    """The generated-directory URL that MBDB lists for a DATA_FILE."""

    stem = data_file.rsplit(".", 1)[0]
    return multibeam._generated_url(f"{multibeam.NCEI_DATA_URL}{stem}{suffix}")


class FakeResponse:
    status_code = 200

    def __init__(self, payload=None, text=None):
        self._payload = payload
        self.text = text if text is not None else json.dumps(payload)

    def json(self):
        return self._payload


class FakeFetch:
    """Stands in for core.Fetch, answering MapServer queries and .inf requests.

    Like the MapServer, a query returns the files whose track lies within its
    ``distance`` (meters) of the region. An .inf request gets the text in
    ``infs``, raises the exception there, or fails as a 404 if it has no entry.
    """

    files: ClassVar[list] = []  # (DATA_FILE, track, track distance to REGION)
    infs: ClassVar[dict] = {}
    queries: ClassVar[list] = []

    def __init__(self, url):
        self.url = url

    def fetch_req(self, params=None):
        if self.url.endswith(".inf"):
            answer = FakeFetch.infs.get(self.url)
            if answer is None:
                raise core.FetchError(f"HTTP 404 requesting {self.url}")
            if isinstance(answer, Exception):
                raise answer
            return FakeResponse(text=answer)

        params = dict(params or {})
        FakeFetch.queries.append(params)
        reach = params.get("distance", 0)
        features = [
            {"attributes": {"DATA_FILE": data_file}, "geometry": {"paths": [track]}}
            for data_file, track, distance in FakeFetch.files
            if distance <= reach
        ]
        return FakeResponse(payload={"features": features})


@pytest.fixture(autouse=True)
def fake_server(monkeypatch):
    FakeFetch.files = [
        (CROSSING, CROSSING_TRACK, 0),
        (RB1604, RB1604_TRACK, 1900),
        (NEARBY, NEARBY_TRACK, 1800),
    ]
    FakeFetch.infs = {
        _url(CROSSING, ".inf"): CROSSING_INF,
        _url(RB1604, ".inf"): RB1604_INF,
        _url(NEARBY, ".inf"): NEARBY_INF,
    }
    FakeFetch.queries = []
    monkeypatch.setattr(multibeam.core, "Fetch", FakeFetch)
    monkeypatch.setattr(multibeam.MBDB, "_url_status", lambda self, url: "exists")


def _module(tmp_path, **kwargs):
    return multibeam.MBDB(
        src_region=REGION, outdir=str(tmp_path), want_inf=False, **kwargs
    )


def _run(tmp_path, **kwargs):
    mod = _module(tmp_path, **kwargs)
    mod.run()
    return mod


def _listed(mod):
    return {r["url"] for r in mod.results}


def _cache_files(tmp_path):
    return list((tmp_path / "mbdb" / ".fetchez_cache").glob("mbdb_*.json"))


def test_default_query_is_the_region_alone(tmp_path):
    mod = _run(tmp_path)

    assert "distance" not in FakeFetch.queries[0], "the server rejects distance=0"
    assert _listed(mod) == {_url(CROSSING, ".fbt")}


def test_unreadable_inf_does_not_abort_the_run(tmp_path):
    # Fetch.fetch_req raises FetchError when the .inf is a 404.
    del FakeFetch.infs[_url(CROSSING, ".inf")]
    mod = _run(tmp_path)

    assert _listed(mod) == {_url(CROSSING, ".fbt")}
    assert mod._discovery_failed is False


def test_swath_buffer_lists_file_whose_coverage_reaches_the_region(tmp_path):
    mod = _run(tmp_path, swath_buffer=2000)

    # NEARBY's track is as close as RB1604's, but its soundings miss the region.
    assert _listed(mod) == {_url(CROSSING, ".fbt"), _url(RB1604, ".fbt")}
    query = FakeFetch.queries[0]
    assert query.get("distance") == 2000
    assert query.get("units") == "esriSRUnit_Meter"
    assert mod._discovery_failed is False
    assert len(_cache_files(tmp_path)) == 1


@pytest.mark.parametrize(
    ("error", "cached"),
    [
        (core.FetchError("HTTP 404 requesting the .inf"), True),
        (
            core.FetchRetryExhausted(
                url="the .inf", attempts=10, cause=requests.Timeout("slow")
            ),
            False,
        ),
    ],
    ids=["missing", "server-unreachable"],
)
def test_file_near_the_region_with_unreadable_inf_is_left_out(
    tmp_path, caplog, error, cached
):
    caplog.set_level(logging.ERROR, logger=LOGGER)
    FakeFetch.infs[_url(RB1604, ".inf")] = error
    mod = _run(tmp_path, swath_buffer=2000)

    assert _listed(mod) == {_url(CROSSING, ".fbt")}
    assert mod._discovery_failed is not cached
    assert bool(_cache_files(tmp_path)) is cached
    assert any("could not read the .inf" in r.getMessage() for r in caplog.records) is (
        not cached
    )


def test_negative_swath_buffer_is_rejected(tmp_path):
    with pytest.raises(ValueError, match="swath_buffer"):
        _module(tmp_path, swath_buffer=-500)


def test_swath_buffer_is_part_of_the_module_identity(tmp_path):
    default = _module(tmp_path)._generate_cache_key()

    assert _module(tmp_path, swath_buffer=0)._generate_cache_key() == default
    assert _module(tmp_path, swath_buffer=2000)._generate_cache_key() != default
