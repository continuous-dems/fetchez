"""A CMR search that fails must say so, not look like one that found nothing.

The search used to log an error and return no results when the request failed
or its answer could not be read. Callers that run a module directly (globato's
lookup of ICESat-2 ATL08/ATL24 granules, for one) then took an outage for a
granule that does not exist and carried on without it.
"""

import json
import logging

import pytest
import requests

import fetchez
from fetchez.modules import earthdata


@pytest.fixture(autouse=True)
def offline_cmr(monkeypatch):
    """Prevent credential prompts, live requests and retry delays."""
    monkeypatch.setattr(earthdata.core, "get_credentials", lambda **kwargs: None)
    monkeypatch.setattr(earthdata.core.Fetch, "_retry_delay", lambda *args: 0)

    def unexpected_request(*args, **kwargs):
        pytest.fail("Unexpected HTTP request in offline CMR test")

    monkeypatch.setattr(requests.Session, "request", unexpected_request)


def _answer(monkeypatch, answer):
    """Return a fresh response on each attempt, or simulate a transport failure.

    An answer is either None (connection failure) or (HTTP status, JSON/bytes).
    Only the expected CMR GET is allowed; unexpected acquisitions fail the test.
    """
    calls = []

    def request(session, method, url, **kwargs):
        if method.upper() != "GET" or url.rstrip(
            "?"
        ) != earthdata.CMR_SEARCH_URL.rstrip("?"):
            pytest.fail(f"Unexpected request: {method} {url}")
        calls.append(url)

        if answer is None:
            raise requests.ConnectionError("CMR connection failed")

        status, payload = answer
        response = requests.Response()
        response.status_code = status
        response.url = url
        response.headers["Content-Type"] = "application/json"
        response.encoding = "utf-8"
        response._content = (
            payload
            if isinstance(payload, bytes)
            else json.dumps(payload).encode("utf-8")
        )
        response._content_consumed = True
        return response

    monkeypatch.setattr(requests.Session, "request", request)
    return calls


def _search(tmp_path, **kwargs):
    module = earthdata.IceSat2(
        src_region=None,
        outdir=str(tmp_path),
        short_name="ATL08",
        filename_filter="20241107234251_08052501_007",
        version="",
        **kwargs,
    )
    module.run()
    return module


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (None, "CMR connection failed"),
        ((503, {"message": "Service unavailable"}), "HTTP 503"),
    ],
)
def test_a_failed_search_raises(tmp_path, monkeypatch, response, message):
    calls = _answer(monkeypatch, response)

    with pytest.raises(earthdata.EarthdataSearchError, match=message) as exc:
        _search(tmp_path)

    assert isinstance(exc.value.__cause__, earthdata.core.FetchError)
    assert len(calls) >= 1


def test_an_unreadable_answer_raises(tmp_path, monkeypatch):
    _answer(monkeypatch, (200, b"not JSON"))

    with pytest.raises(
        earthdata.EarthdataSearchError, match="CMR search for ATL08 failed"
    ) as exc:
        _search(tmp_path)

    assert isinstance(exc.value.__cause__, requests.exceptions.JSONDecodeError)


def test_a_search_that_finds_nothing_is_not_an_error(tmp_path, monkeypatch):
    _answer(monkeypatch, (200, {"feed": {"entry": []}}))

    module = _search(tmp_path)
    assert module.results == []
    assert module._discovery_failed is False


def test_fetchez_get_propagates_failed_search_by_default(tmp_path, monkeypatch):
    """Strict API execution must propagate the original search error."""
    _answer(monkeypatch, None)

    with pytest.raises(
        earthdata.EarthdataSearchError,
        match="CMR connection failed",
    ):
        fetchez.get(
            "icesat2",
            outdir=str(tmp_path),
            short_name="ATL08",
            filename_filter="20241107234251_08052501_007",
            version="",
        )


def test_fetchez_get_ignores_failed_search_when_requested(
    tmp_path, monkeypatch, caplog
):
    """Tolerant API execution returns no results but reports the failure."""
    _answer(monkeypatch, None)

    with caplog.at_level(logging.WARNING, logger="fetchez.core"):
        results = fetchez.get(
            "icesat2",
            outdir=str(tmp_path),
            short_name="ATL08",
            filename_filter="20241107234251_08052501_007",
            version="",
            ignore_failures=True,
        )

    assert results == []

    assert any(
        record.name == "fetchez.core"
        and record.levelno >= logging.WARNING
        and record.exc_info is not None
        and isinstance(
            record.exc_info[1],
            earthdata.EarthdataSearchError,
        )
        for record in caplog.records
    )


def test_fetchez_get_empty_search_is_not_an_error(tmp_path, monkeypatch, caplog):
    """A successful empty search must remain distinct from an outage."""
    _answer(
        monkeypatch,
        (200, {"feed": {"entry": []}}),
    )

    with caplog.at_level(logging.WARNING, logger="fetchez.core"):
        results = fetchez.get(
            "icesat2",
            outdir=str(tmp_path),
            short_name="ATL08",
            filename_filter="20241107234251_08052501_007",
            version="",
        )

    assert results == []

    assert not any(
        record.name == "fetchez.core" and record.levelno >= logging.ERROR
        for record in caplog.records
    )


@pytest.mark.parametrize(
    "response",
    [None, (503, {"message": "Service unavailable"}), (200, b"not JSON")],
    ids=["connection-error", "http-error", "unreadable"],
)
@pytest.mark.parametrize("strict_search", [False, "false"])
def test_with_strict_search_off_a_failed_search_warns_and_finds_nothing(
    tmp_path, monkeypatch, caplog, response, strict_search
):
    """strict_search off keeps going, but never silently; a string from the command line works too."""
    _answer(monkeypatch, response)

    with caplog.at_level(logging.WARNING, logger="fetchez.modules.earthdata"):
        module = _search(tmp_path, strict_search=strict_search)

    assert module.results == []
    assert module._discovery_failed is True
    assert "Treating it as no results" in caplog.text
