"""A Harmony job in its preview state must be skipped past, not abandoned.

Harmony answers a job over its preview threshold with the status ``previewing``:
it processes a small batch and then pauses until told to go on. The poll used
to treat that as an unknown status and stop, so a large request came back with
no results at all. It now asks Harmony to skip the preview and keeps polling.
"""

from typing import ClassVar

import pytest
import json

import requests

from fetchez import spatial
from fetchez.modules import earthdata

JOB_ID = "abc-123"
REGION = spatial.Region(-118.65, -118.60, 34.05, 34.10, srs="EPSG:4326")
DATA_URL = (
    "https://harmony.earthdata.nasa.gov/service-results/ATL03_x_007_01_subsetted.h5"
)


class FakeHarmony:
    """Script Harmony responses and record requested URLs."""

    statuses: ClassVar[list] = []
    urls: ClassVar[list] = []

    @classmethod
    def request(cls, session, method, url, **kwargs):
        cls.urls.append(url)

        if len(cls.urls) > 20:
            pytest.fail(f"Harmony polling did not finish: {cls.urls}")

        if url.endswith("/skip-preview"):
            payload = {"status": "running"}

        elif url.endswith("/resume"):
            payload = {"status": "running"}

        elif "/jobs/" not in url:
            # Malformed submission response: no job ID.
            payload = {}

        else:
            pings = sum(u.endswith(f"/jobs/{JOB_ID}") for u in cls.urls)

            if pings > len(cls.statuses):
                pytest.fail("Harmony status responses exhausted")

            payload = cls.statuses[pings - 1]

        response = requests.Response()
        response.status_code = 200
        response.url = url
        response.headers["Content-Type"] = "application/json"
        response.encoding = "utf-8"
        response._content = json.dumps(payload).encode("utf-8")
        response._content_consumed = True

        return response


@pytest.fixture(autouse=True)
def fake_harmony(monkeypatch):
    FakeHarmony.statuses = []
    FakeHarmony.urls = []

    def request(session, method, url, **kwargs):
        return FakeHarmony.request(session, method, url, **kwargs)

    monkeypatch.setattr(requests.Session, "request", request)

    monkeypatch.setattr(
        earthdata.core,
        "get_credentials",
        lambda **kwargs: None,
    )

    monkeypatch.setattr(
        earthdata.EarthData,
        "_poll_wait",
        lambda self, seconds: None,
    )

    monkeypatch.setattr(
        earthdata.time,
        "sleep",
        lambda seconds: None,
    )

    return FakeHarmony


def _module(tmp_path):
    return earthdata.IceSat2(
        src_region=None, outdir=str(tmp_path), subset=True, subset_job_id=JOB_ID
    )


def test_a_previewing_job_is_skipped_past_and_polled_to_completion(tmp_path):
    FakeHarmony.statuses = [
        {"status": "previewing", "progress": 0},
        {"status": "running", "progress": 50},
        {"status": "successful", "progress": 100, "links": [{"href": DATA_URL}]},
    ]

    module = _module(tmp_path)
    module._run_harmony_subset()

    assert (
        f"{earthdata.HARMONY_BASE_URL}/jobs/{JOB_ID}/skip-preview" in FakeHarmony.urls
    )
    assert [entry["url"] for entry in module.results] == [DATA_URL]


def test_a_job_that_pauses_after_its_preview_is_resumed(tmp_path):
    """If Harmony refuses the skip, the job pauses, and the existing resume path applies."""
    FakeHarmony.statuses = [
        {"status": "previewing", "progress": 0},
        {"status": "paused", "progress": 5},
        {"status": "successful", "progress": 100, "links": [{"href": DATA_URL}]},
    ]

    module = _module(tmp_path)
    module._run_harmony_subset()

    assert f"{earthdata.HARMONY_BASE_URL}/jobs/{JOB_ID}/resume" in FakeHarmony.urls
    assert [entry["url"] for entry in module.results] == [DATA_URL]


def test_skip_preview_is_an_accepted_ping_request(tmp_path):
    module = _module(tmp_path)

    module.harmony_ping_for_status(JOB_ID, "skip-preview")

    assert FakeHarmony.urls == [
        f"{earthdata.HARMONY_BASE_URL}/jobs/{JOB_ID}/skip-preview"
    ]


# ---------------------------------------------------------------------------
# A job that did not succeed must not leave an empty answer in the results
# cache, or every later run of the same request replays it without polling.
# ---------------------------------------------------------------------------


def _cached_entries(tmp_path):
    return sorted(tmp_path.rglob(".fetchez_cache/icesat2_*.json"))


def _run_through_cache(tmp_path, job_id=JOB_ID):
    module = earthdata.IceSat2(
        src_region=REGION, outdir=str(tmp_path), subset=True, subset_job_id=job_id
    )
    module.run()
    return module


def test_a_successful_job_is_cached(tmp_path):
    FakeHarmony.statuses = [
        {"status": "successful", "progress": 100, "links": [{"href": DATA_URL}]}
    ]

    module = _run_through_cache(tmp_path)

    assert module._discovery_failed is False
    assert len(_cached_entries(tmp_path)) == 1


@pytest.mark.parametrize(
    "final_status",
    ["failed", "canceled", "complete_with_errors", "some_new_status"],
)
def test_a_job_that_did_not_succeed_is_not_cached(tmp_path, final_status):
    FakeHarmony.statuses = [{"status": final_status, "progress": 9, "message": "no"}]

    module = _run_through_cache(tmp_path)

    assert module._discovery_failed is True
    assert module.results == []
    assert _cached_entries(tmp_path) == []


def test_a_request_that_gets_no_job_is_not_cached(
    tmp_path,
):
    module = earthdata.IceSat2(
        src_region=REGION,
        outdir=str(tmp_path),
        subset=True,
        subset_job_id=None,
    )

    with pytest.raises(
        earthdata.core.FetchError,
        match="valid job ID",
    ):
        module.run()

    assert module.subset_job_id is None
    assert module._discovery_failed is True
    assert module.results == []
    assert _cached_entries(tmp_path) == []


def test_polling_does_not_swallow_programming_errors(
    tmp_path,
    monkeypatch,
):
    module = _module(tmp_path)

    def broken_poll(*args, **kwargs):
        raise TypeError("Unexpected implementation error")

    monkeypatch.setattr(
        module,
        "harmony_ping_for_status",
        broken_poll,
    )

    with pytest.raises(TypeError, match="implementation error"):
        module._run_harmony_subset()


def test_permanent_polling_failure_is_not_retried(
    tmp_path,
    monkeypatch,
):
    module = _module(tmp_path)
    calls = []

    def failed_poll(*args, **kwargs):
        calls.append(1)
        raise earthdata.core.FetchError("HTTP 403")

    monkeypatch.setattr(
        module,
        "harmony_ping_for_status",
        failed_poll,
    )

    with pytest.raises(earthdata.core.FetchError):
        module._run_harmony_subset()

    assert len(calls) == 1
    assert module._discovery_failed is True


def test_missing_poll_status_is_not_cached(
    tmp_path,
):
    FakeHarmony.statuses = [{}]

    with pytest.raises(
        earthdata.core.FetchError,
        match="invalid job status",
    ):
        _run_through_cache(tmp_path)

    assert _cached_entries(tmp_path) == []


def test_consecutive_polling_failures_are_bounded(
    tmp_path,
    monkeypatch,
):
    module = _module(tmp_path)
    calls = []

    def failed_poll(*args, **kwargs):
        calls.append(1)

        raise earthdata.core.FetchRetryExhausted(
            url="https://example.invalid/job",
            attempts=3,
            cause=requests.Timeout("Status request timed out"),
        )

    monkeypatch.setattr(
        module,
        "harmony_ping_for_status",
        failed_poll,
    )

    with pytest.raises(earthdata.core.FetchRetryExhausted):
        module._run_harmony_subset()

    assert len(calls) == 3
    assert module._discovery_failed is True
    assert module.results == []


def test_successful_poll_resets_failure_count(
    tmp_path,
    monkeypatch,
):
    module = _module(tmp_path)

    def failure():
        return earthdata.core.FetchRetryExhausted(
            url="https://example.invalid/job",
            attempts=3,
            cause=requests.Timeout("Status request timed out"),
        )

    responses = iter(
        [
            failure(),
            failure(),
            {"status": "running", "progress": 50},
            failure(),
            failure(),
            {
                "status": "successful",
                "progress": 100,
                "links": [{"href": DATA_URL}],
            },
        ]
    )

    def poll(*args, **kwargs):
        response = next(responses)

        if isinstance(response, Exception):
            raise response

        return response

    monkeypatch.setattr(
        module,
        "harmony_ping_for_status",
        poll,
    )

    module._run_harmony_subset()

    assert module._discovery_failed is False
    assert [entry["url"] for entry in module.results] == [DATA_URL]
