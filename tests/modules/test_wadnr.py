"""WA DNR catalog discovery and session-aware ZIP downloads.

Unit tests use a synthetic /project catalog and never contact the portal.
The opt-in health test follows the actual portal session sequence but only
checks download response headers, avoiding a full ZIP transfer.
"""

import copy
import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest
import requests

from fetchez import core, spatial
from fetchez.modules import base, wadnr

# Commencement Bay, Tacoma.
BOUNDS = (-122.46, -122.36, 47.24, 47.31)
REGION = spatial.Region(*BOUNDS, srs="EPSG:4326")
TACOMA_BOUNDS = (-122.6, -122.3, 47.1, 47.4)
SPOKANE_BOUNDS = (-117.6, -117.2, 47.5, 47.8)


def dataset(dataset_id, name, bounds):
    w, e, s, n = bounds
    return {
        "ID": dataset_id,
        "name": name,
        "XMin": w,
        "XMax": e,
        "YMin": s,
        "YMax": n,
        "category": None,
        "layers": None,
        "type": None,
    }


# Synthetic records: parent IDs deliberately differ from download IDs.
CATALOG = [
    {
        "ID": 301,
        "name": "tacoma leafon 2024",
        "datasets": [
            dataset(1819, "DTM", TACOMA_BOUNDS),
            dataset(1820, "DTM Hillshade", TACOMA_BOUNDS),
            dataset(1821, "DSM", TACOMA_BOUNDS),
            dataset(1822, "Point Cloud", TACOMA_BOUNDS),
            dataset(1823, "Metadata", TACOMA_BOUNDS),
        ],
    },
    {
        "ID": 302,
        "name": "spokane 2020",
        "datasets": [dataset(1499, "DTM", SPOKANE_BOUNDS)],
    },
]


def polygon_bounds(geometry):
    """Compare envelopes independently of polygon ring winding."""
    assert geometry["type"] == "Polygon"
    ring = geometry["coordinates"][0]
    assert ring[0] == ring[-1]
    assert len(ring) == 5
    xs, ys = zip(*ring, strict=False)
    return min(xs), max(xs), min(ys), max(ys)


def download_id(entry):
    return int(parse_qs(urlparse(entry["url"]).query)["ids"][0])


@pytest.fixture
def fake_fetch(monkeypatch):
    """Stub transport at the FetchModule.make_fetch() boundary.

    Each session has a real requests cookie jar. The simulated /project
    response issues the cookie; fetch_file checks that its session would
    actually send it to /download.
    """

    class FakeResponse:
        status_code = 200

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def json(self):
            FakeFetch.json_reads += 1
            return copy.deepcopy(FakeFetch.catalog)

    class FakeFetch:
        catalog = copy.deepcopy(CATALOG)
        issue_cookie = True
        download_error = None
        instances = []
        requests = []
        downloads = []
        json_reads = 0

        def __init__(self, url, session=None, **kwargs):
            self.url = url
            self.kwargs = kwargs
            self.session = session or requests.Session()
            FakeFetch.instances.append(self)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def fetch_req(self, **kwargs):
            assert self.url == wadnr.WA_DNR_PROJECT_URL
            FakeFetch.requests.append((self, self.url, kwargs))
            if FakeFetch.issue_cookie:
                self.session.cookies.set(
                    "dlgate",
                    "ok",
                    domain="lidarportal.dnr.wa.gov",
                    path="/",
                    secure=True,
                )
            return FakeResponse()

        def fetch_file(self, dst_fn, **kwargs):
            prepared = self.session.prepare_request(requests.Request("GET", self.url))
            assert prepared.headers.get("Cookie") == "dlgate=ok"
            FakeFetch.downloads.append((self, self.url, Path(dst_fn), kwargs))
            if FakeFetch.download_error is not None:
                raise FakeFetch.download_error
            dst = Path(dst_fn)
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(b"mock download")
            return 0

    # make_fetch() resolves Fetch in modules.base, not wadnr.core.
    monkeypatch.setattr(base, "Fetch", FakeFetch)
    return FakeFetch


def make_module(tmp_path, **kwargs):
    return wadnr.WADNR(
        src_region=kwargs.pop("src_region", REGION),
        outdir=str(tmp_path),
        **kwargs,
    )


def test_entry_uses_direct_download_url_clipped_to_region(fake_fetch, tmp_path):
    mod = make_module(tmp_path)
    mod.run()

    assert len(mod.results) == 1
    entry = mod.results[0]
    url = urlparse(entry["url"])
    query = parse_qs(url.query)

    assert f"{url.scheme}://{url.netloc}{url.path}" == wadnr.WA_DNR_DOWNLOAD_URL
    assert query["ids"] == ["1819"]
    assert "format" not in query
    assert polygon_bounds(json.loads(query["geojson"][0])) == pytest.approx(BOUNDS)

    filename = Path(entry["dst_fn"]).name
    assert filename.startswith("wa_dnr_1819_")
    assert filename.endswith(".zip")
    assert entry["data_type"] == "lidar"
    assert entry["metadata"]["title"] == "tacoma leafon 2024 - DTM"
    assert entry["metadata"]["project_id"] == 301
    assert entry["metadata"]["dataset_id"] == 1819
    assert entry["metadata"]["product"] == "DTM"
    assert entry["metadata"]["geometry_is_bbox"] is True
    assert polygon_bounds(entry["geometry"]) == pytest.approx(BOUNDS)
    assert polygon_bounds(entry["metadata"]["project_geometry"]) == pytest.approx(
        TACOMA_BOUNDS
    )


def test_entry_geometry_is_labeled_as_a_bounding_box(fake_fetch, tmp_path):
    # WA DNR publishes dataset bounding boxes, not footprints (#639 follow-up)
    mod = make_module(tmp_path)
    mod.run()

    entry = mod.results[0]
    assert entry["geometry_kind"] == "bounding_box"
    assert entry["geometry_source"] == "wa_dnr_catalog_bounds"
    assert entry["metadata"]["geometry_is_bbox"] is True  # kept for compatibility


def test_listing_makes_no_download_requests(fake_fetch, tmp_path):
    make_module(tmp_path, product="all").run()
    assert [url for _, url, _ in fake_fetch.requests] == [wadnr.WA_DNR_PROJECT_URL]
    assert fake_fetch.downloads == []


@pytest.mark.parametrize(
    ("options", "expected_ids"),
    [
        ({"filter": "TACOMA"}, [1819]),
        ({"filter": "spokane"}, []),
        ({"project_id": "301"}, [1819]),
        ({"project_id": 1819}, []),
        ({"project_id": 302}, []),
        ({"product": " dSm "}, [1821]),
        ({"product": "point cloud"}, [1822]),
        ({"product": "all"}, [1819, 1820, 1821, 1822, 1823]),
        ({"dataset_id": "1822"}, [1822]),
        ({"dataset_id": 1499}, []),
        ({"dataset_id": 1822, "project_id": 302}, []),
        ({"dataset_id": 1822, "filter": "spokane"}, []),
        ({"product": "unknown"}, []),
    ],
)
def test_catalog_filters(fake_fetch, tmp_path, options, expected_ids):
    mod = make_module(tmp_path, **options)
    mod.run()
    assert [download_id(entry) for entry in mod.results] == expected_ids


def test_dataset_specific_bounds_and_intersection(fake_fetch, tmp_path):
    # DTM only partly overlaps the AOI, and DSM is outside it even though
    # it belongs to the same project.
    partial = (-122.4, -122.3, 47.1, 47.28)
    fake_fetch.catalog[0]["datasets"] = [
        dataset(1819, "DTM", partial),
        dataset(1821, "DSM", SPOKANE_BOUNDS),
    ]
    mod = make_module(tmp_path, product="all")
    mod.run()

    assert [download_id(entry) for entry in mod.results] == [1819]
    entry = mod.results[0]
    assert polygon_bounds(entry["geometry"]) == pytest.approx(
        (-122.4, -122.36, 47.24, 47.28)
    )
    assert polygon_bounds(entry["metadata"]["project_geometry"]) == pytest.approx(
        partial
    )
    query = parse_qs(urlparse(entry["url"]).query)
    assert polygon_bounds(json.loads(query["geojson"][0])) == pytest.approx(BOUNDS)


def test_invalid_bounds_and_duplicate_ids(fake_fetch, tmp_path):
    datasets = fake_fetch.catalog[0]["datasets"]
    datasets.append(copy.deepcopy(datasets[0]))
    datasets.append(dataset(9999, "DTM", (10, -10, 47, 48)))
    mod = make_module(tmp_path)
    mod.run()
    assert [download_id(entry) for entry in mod.results] == [1819]


def test_output_filename_depends_on_requested_region(fake_fetch, tmp_path):
    first = make_module(tmp_path, use_cache=False)
    first.run()
    repeat = make_module(tmp_path, use_cache=False)
    repeat.run()
    other_region = spatial.Region(-122.45, -122.40, 47.25, 47.28, srs="EPSG:4326")
    other = make_module(tmp_path, src_region=other_region, use_cache=False)
    other.run()

    assert first.results[0]["dst_fn"] == repeat.results[0]["dst_fn"]
    assert first.results[0]["dst_fn"] != other.results[0]["dst_fn"]


def test_invalid_catalog_is_not_cached(fake_fetch, tmp_path):
    fake_fetch.catalog = {"layers": []}
    mod = make_module(tmp_path)
    with pytest.raises(core.FetchError, match="catalog|projects"):
        mod.run()

    assert not list(tmp_path.rglob("*.json"))
    fake_fetch.catalog = copy.deepcopy(CATALOG)
    mod.run()
    assert len(mod.results) == 1


def test_legacy_discovery_cache_is_not_reused(fake_fetch, tmp_path):
    mod = make_module(tmp_path)
    cache_dir = Path(mod._outdir) / ".fetchez_cache"
    cache_dir.mkdir(parents=True)
    old_cache = cache_dir / f"wadnr_{mod.module_id()}.json"
    old_cache.write_text("[]", encoding="utf-8")

    mod.run()
    assert len(mod.results) == 1
    assert len(fake_fetch.requests) == 1
    assert old_cache.read_text(encoding="utf-8") == "[]"


def test_fetch_entry_initializes_session_after_cached_discovery(fake_fetch, tmp_path):
    first = make_module(tmp_path)
    first.run()

    restored = make_module(tmp_path)
    restored.run()
    # The second module restored discovery without a network request.
    assert len(fake_fetch.requests) == 1
    assert fake_fetch.json_reads == 1
    entry = restored.results[0]

    assert restored.fetch_entry(entry, check_size=False, retries=3, verbose=False) == 0
    assert entry["status"] == 0
    assert Path(entry["dst_fn"]).is_file()
    assert len(fake_fetch.requests) == 2
    assert fake_fetch.json_reads == 1  # no catalog parsing during acquisition
    assert len(fake_fetch.downloads) == 1

    initializer, project_url, req_options = fake_fetch.requests[-1]
    downloader, download_url, dst, options = fake_fetch.downloads[0]
    assert initializer.session is downloader.session
    assert downloader.session is not fake_fetch.instances[0].session
    assert project_url == wadnr.WA_DNR_PROJECT_URL
    assert download_url == entry["url"]
    assert dst == Path(entry["dst_fn"])
    assert req_options["tries"] == 3
    assert options == {
        "overwrite": False,
        "check_size": False,
        "tries": 3,
        "verbose": False,
    }


def test_acquisitions_use_independent_sessions(fake_fetch, tmp_path):
    mod = make_module(tmp_path, product="all")
    mod.run()

    for entry in mod.results[:2]:
        assert mod.fetch_entry(entry) == 0

    first, second = (call[0] for call in fake_fetch.downloads)
    assert first.session is not second.session
    assert first.session is not fake_fetch.instances[0].session


def test_existing_file_reused_without_network(fake_fetch, tmp_path):
    mod = make_module(tmp_path, use_cache=False)
    mod.run()
    entry = mod.results[0]
    dst = Path(entry["dst_fn"])
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(b"existing")
    fake_fetch.issue_cookie = False

    assert mod.fetch_entry(entry) == 0
    assert entry["status"] == 0
    assert dst.read_bytes() == b"existing"
    assert len(fake_fetch.requests) == 1
    assert fake_fetch.downloads == []


def test_overwrite_forces_session_initialization(fake_fetch, tmp_path):
    mod = make_module(tmp_path, overwrite=True)
    mod.run()
    entry = mod.results[0]
    dst = Path(entry["dst_fn"])
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(b"existing")

    assert mod.fetch_entry(entry) == 0
    assert len(fake_fetch.requests) == 2
    assert fake_fetch.downloads[0][3]["overwrite"] is True


def test_missing_cookie_fails_before_download(fake_fetch, tmp_path):
    mod = make_module(tmp_path)
    mod.run()
    fake_fetch.issue_cookie = False
    entry = mod.results[0]

    with pytest.raises(core.FetchError, match="cookie"):
        mod.fetch_entry(entry)

    assert entry["status"] == -1
    assert fake_fetch.downloads == []
    assert not Path(entry["dst_fn"]).exists()


def test_download_failure_propagates(fake_fetch, tmp_path):
    mod = make_module(tmp_path)
    mod.run()
    fake_fetch.download_error = core.FetchError("HTTP 403")
    entry = mod.results[0]

    with pytest.raises(core.FetchError, match="403"):
        mod.fetch_entry(entry)

    assert entry["status"] == -1
    assert len(fake_fetch.downloads) == 1


def test_cancelled_acquisition_does_not_contact_portal(fake_fetch, tmp_path):
    mod = make_module(tmp_path)
    mod.run()
    mod.context = core.FetchContext()
    mod.context.execution.cancel_event.set()

    with pytest.raises(core.FetchCancelled):
        mod.fetch_entry(mod.results[0])

    assert len(fake_fetch.requests) == 1
    assert fake_fetch.downloads == []


@pytest.mark.health
def test_wadnr_service_health(tmp_path):
    """Discover Tacoma DTM and verify the cookie-gated ZIP response."""
    # Small AOI to reduce server-side clipping work, even though we only
    # inspect the response headers.
    region = spatial.Region(-122.46, -122.45, 47.25, 47.26, srs="EPSG:4326")
    mod = make_module(tmp_path, src_region=region, use_cache=False)
    mod.run()
    assert mod.results, (
        "No WA DNR DTM datasets found over Tacoma; the project catalog may have changed."
    )

    # Mirror the module's acquisition sequence using real Fetch instances.
    # Do not call fetch_file(): this health check should not transfer a ZIP.
    with core.fetchezSession() as session:
        catalog = mod.make_fetch(
            wadnr.WA_DNR_PROJECT_URL, headers=mod.headers, session=session
        )
        with catalog.fetch_req(tries=1, timeout=30, read_timeout=60):
            pass
        assert any(
            cookie.name == "dlgate" and not cookie.is_expired()
            for cookie in session.cookies
        ), "WA DNR portal did not issue a valid download cookie."

        download = mod.make_fetch(
            mod.results[0]["url"], headers=mod.headers, session=session
        )
        with download.fetch_req(tries=1, timeout=30, read_timeout=120) as response:
            assert response.status_code == 200
            disposition = response.headers.get("Content-Disposition", "").lower()
            content_type = response.headers.get("Content-Type", "").lower()
            assert "attachment" in disposition or "zip" in content_type, (
                f"Download no longer returns a ZIP (Content-Type: {content_type!r}); "
                "the endpoint may have changed."
            )
