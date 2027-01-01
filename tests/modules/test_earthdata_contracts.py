"""Offline Earthdata contracts; no NASA credentials or network required."""

import json
from pathlib import Path
from unittest.mock import Mock

import pytest
import requests

from fetchez import core, spatial
from fetchez.modules import earthdata


@pytest.fixture
def module_factory(monkeypatch, tmp_path):
    monkeypatch.setattr(core, "get_credentials", lambda **kw: "dGVzdDp0ZXN0")
    monkeypatch.setattr(core.Fetch, "_retry_delay", lambda *a: 0)

    def unexpected(*args, **kwargs):
        pytest.fail("Unexpected live HTTP request")

    monkeypatch.setattr(requests.Session, "request", unexpected)

    def make(**kwargs):
        options = dict(
            src_region=spatial.Region(-118.75, -118.5, 33.75, 34.0, srs="EPSG:4326"),
            outdir=tmp_path,
            time_start="2025-12-23",
            time_end="2026-12-23",
            use_cache=False,
        )
        options.update(kwargs)
        return earthdata.IceSat2(**options)

    return make


@pytest.fixture
def http(monkeypatch):
    """Script responses at the Requests boundary, retaining real Fetch behavior."""

    def install(*items):
        pending = iter(items)
        calls = []
        closed = []

        def request(session, **kwargs):
            calls.append(kwargs)
            item = next(pending)
            if isinstance(item, BaseException):
                raise item
            status, payload = item
            response = requests.Response()
            response.status_code = status
            response.url = kwargs["url"]
            response.headers["Content-Type"] = "application/json"
            response._content = (
                payload if isinstance(payload, bytes) else json.dumps(payload).encode()
            )
            response._content_consumed = True
            response.close = Mock(wraps=response.close)
            closed.append(response.close)
            return response

        monkeypatch.setattr(requests.Session, "request", request)
        return calls, closed

    return install


@pytest.mark.parametrize(
    "url, allowed",
    [
        ("https://earthdata.nasa.gov/", True),
        ("https://URS.EARTHDATA.NASA.GOV/login", True),
        ("https://harmony.earthdata.nasa.gov/jobs/1", True),
        ("https://data.earthdata.nasa.gov/file.h5", True),
        ("http://urs.earthdata.nasa.gov/login", False),
        ("https://earthdata.nasa.gov.example.org/", False),
        ("https://notearthdata.nasa.gov/", False),
        ("https://example.org/earthdata.nasa.gov", False),
        ("https://example.org/?next=earthdata.nasa.gov", False),
        ("https://earthdata.nasa.gov@example.org/", False),
        ("https://bucket.s3.amazonaws.com/file.h5", False),
    ],
)
def test_auth_destination(url, allowed):
    auth = earthdata.EarthdataAuth("dGVzdDp0ZXN0")
    prepared = requests.Request("GET", url).prepare()
    assert auth.allows_url(url) is allowed
    assert auth(prepared) is prepared
    assert prepared.headers.get("Authorization") == (
        "Basic dGVzdDp0ZXN0" if allowed else None
    )


def test_harmony_submission_contract(module_factory, http):
    mod = module_factory(subset=True, version="007")
    job = {"jobID": "job-1", "status": "accepted", "numInputGranules": 1}
    calls, closed = http((202, job))
    assert mod.harmony_make_request() == job
    assert calls[0]["url"].endswith("/C3326974349-NSIDC_CPRD/cube?")
    params = calls[0]["params"]
    assert [float(v) for v in params["bbox"].split(",")] == [
        -118.75,
        33.75,
        -118.5,
        34.0,
    ]
    assert params["forceAsync"] is True
    assert params["datetime"] == "2025-12-23T00:00:00.000Z/2026-12-23T00:00:00.000Z"
    assert calls[0]["auth"] is mod.auth
    closed[0].assert_called_once()


@pytest.mark.parametrize("status", [400, 401, 403])
def test_harmony_http_failure_is_not_empty(module_factory, http, status):
    mod = module_factory(subset=True)
    calls, closed = http((status, {"message": "request refused"}))
    with pytest.raises(core.FetchError):
        mod.harmony_make_request()
    assert len(calls) == 1
    closed[0].assert_called_once()


@pytest.mark.parametrize("payload", [b"<html>login</html>", {}, [], {"jobID": ""}])
def test_harmony_invalid_success_response(module_factory, http, payload):
    mod = module_factory(subset=True)
    _, closed = http((200, payload))
    with pytest.raises(core.FetchError):
        mod.harmony_make_request()
    closed[0].assert_called_once()


@pytest.mark.parametrize(
    "action", ["status", "pause", "resume", "cancel", "skip-preview"]
)
def test_harmony_status_contract(module_factory, http, action):
    mod = module_factory(subset=True)
    calls, closed = http((200, {"status": "running"}))
    assert mod.harmony_ping_for_status("job-1", action) == {"status": "running"}
    suffix = "" if action == "status" else "/" + action
    assert calls[0]["url"] == earthdata.HARMONY_BASE_URL + "/jobs/job-1" + suffix
    assert calls[0]["auth"] is mod.auth
    closed[0].assert_called_once()


def test_cmr_filters_data_links_and_geometry(module_factory, http):
    mod = module_factory()

    def granule(polygon, links):
        return {"polygons": [[polygon]], "links": links}

    def link(name, **kwargs):
        return dict(
            href="https://data.earthdata.nasa.gov/" + name,
            rel="http://esipfed.org/ns/fedsearch/1.1/data#",
            **kwargs,
        )

    inside = "33.8 -118.7 33.8 -118.6 33.9 -118.6 33.9 -118.7 33.8 -118.7"
    outside = "10 10 10 11 11 11 11 10 10 10"
    _, closed = http(
        (
            200,
            {
                "feed": {
                    "entry": [
                        granule(
                            inside,
                            [
                                link("good.h5"),
                                link("inherited.h5", inherited=True),
                                {
                                    "href": "https://example.org/metadata",
                                    "rel": "metadata#",
                                },
                            ],
                        ),
                        granule(outside, [link("outside.h5")]),
                    ]
                }
            },
        )
    )
    mod.run()
    assert [Path(e["dst_fn"]).name for e in mod.results] == ["good.h5"]
    assert not mod._discovery_failed
    closed[0].assert_called_once()


@pytest.mark.parametrize("strict", [True, False])
@pytest.mark.parametrize(
    "response",
    [
        (403, {"message": "denied"}),
        (200, {}),
        (200, {"feed": {"entry": None}}),
        (200, b"not JSON"),
    ],
)
def test_cmr_failure_contract(module_factory, http, strict, response):
    mod = module_factory(strict_search=strict, use_cache=True)
    http(response)
    if strict:
        with pytest.raises(earthdata.EarthdataSearchError):
            mod.run()
    else:
        mod.run()
    assert mod._discovery_failed
    assert not mod.results
    assert not list(Path(mod._outdir).rglob("*.json"))


def test_cmr_empty_snapshot_is_reused(module_factory, http):
    calls, _ = http((200, {"feed": {"entry": []}}))
    first = module_factory(use_cache=True)
    first.run()
    second = module_factory(use_cache=True)
    second.run()
    assert not first.results and not second.results
    assert not first._discovery_failed
    assert len(calls) == 1
    assert list(Path(first._outdir).rglob("*.json"))


@pytest.mark.parametrize("subset", [False, True])
def test_discovery_pre_cancelled(module_factory, subset):
    mod = module_factory(subset=subset)
    mod.context = core.FetchContext()
    mod.context.cancel()
    with pytest.raises(core.FetchCancelled):
        mod.run()


@pytest.mark.parametrize(
    "state", ["failed", "canceled", "complete_with_errors", "unknown"]
)
def test_harmony_failed_job_not_cached(module_factory, monkeypatch, state):
    mod = module_factory(subset=True, subset_job_id="job-1", use_cache=True)
    monkeypatch.setattr(mod, "harmony_ping_for_status", lambda *a: {"status": state})
    mod.run()
    assert mod._discovery_failed
    assert not list(Path(mod._outdir).rglob("*.json"))


def test_harmony_signed_result_preserves_url(module_factory, monkeypatch):
    mod = module_factory(subset=True, subset_job_id="job-1")
    url = "https://example.org/granule.h5?token=synthetic"
    monkeypatch.setattr(
        mod,
        "harmony_ping_for_status",
        lambda *a: {
            "status": "successful",
            "links": [{"href": url}, {"href": "https://example.org/info"}],
        },
    )
    mod.run()
    assert len(mod.results) == 1
    assert mod.results[0]["url"] == url
    assert Path(mod.results[0]["dst_fn"]).name == "granule.h5"


def test_harmony_poll_cancellation_propagates(module_factory, monkeypatch):
    mod = module_factory(subset=True, subset_job_id="job-1")

    def cancelled(*args):
        raise core.FetchCancelled("cancelled")

    monkeypatch.setattr(mod, "harmony_ping_for_status", cancelled)
    with pytest.raises(core.FetchCancelled):
        mod.run()


def test_harmony_preview_resume_and_success(module_factory, monkeypatch):
    mod = module_factory(subset=True, subset_job_id="job-1")
    states = iter(["previewing", "paused", "running", "successful"])
    actions = []

    def ping(job, action="status"):
        actions.append(action)
        if action != "status":
            return {"status": "running"}
        return {
            "status": next(states),
            "progress": 50,
            "links": [{"href": "https://example.org/granule.h5"}],
        }

    monkeypatch.setattr(mod, "harmony_ping_for_status", ping)
    monkeypatch.setattr(earthdata.time, "sleep", lambda _: None)
    mod.run()
    assert actions == ["status", "skip-preview", "status", "resume", "status", "status"]
    assert len(mod.results) == 1
