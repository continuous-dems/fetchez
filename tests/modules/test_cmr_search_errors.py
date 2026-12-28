"""A CMR search that fails must say so, not look like one that found nothing.

The search used to log an error and return no results when the request failed
or its answer could not be read. Callers that run a module directly (globato's
lookup of ICESat-2 ATL08/ATL24 granules, for one) then took an outage for a
granule that does not exist and carried on without it.
"""

import logging

import pytest

import fetchez
from fetchez.modules import earthdata


class FakeResponse:
    def __init__(self, status_code=200, payload=None, bad_json=False):
        self.status_code = status_code
        self._payload = payload
        self._bad_json = bad_json

    def __bool__(self):
        # requests.Response is falsy for an HTTP error status.
        return self.status_code < 400

    def json(self):
        if self._bad_json:
            raise ValueError("Expecting value: line 1 column 1 (char 0)")
        return self._payload


@pytest.fixture(autouse=True)
def no_credentials(monkeypatch):
    """Building an Earthdata module reads Earthdata login credentials, and asks for
    them on the terminal when there are none (as on CI)."""
    monkeypatch.setattr(earthdata.core, "get_credentials", lambda **kwargs: None)


def _answer(monkeypatch, response):
    class FakeFetch:
        def __init__(self, *args, **kwargs):
            pass

        def fetch_req(self, *args, **kwargs):
            return response

    monkeypatch.setattr(earthdata.core, "Fetch", FakeFetch)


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
        (None, "no response"),
        (FakeResponse(status_code=503), "HTTP 503"),
    ],
)
def test_a_failed_search_raises(tmp_path, monkeypatch, response, message):
    _answer(monkeypatch, response)

    with pytest.raises(earthdata.EarthdataSearchError, match=message):
        _search(tmp_path)


def test_an_unreadable_answer_raises(tmp_path, monkeypatch):
    _answer(monkeypatch, FakeResponse(bad_json=True))

    with pytest.raises(earthdata.EarthdataSearchError, match="Could not read"):
        _search(tmp_path)


def test_a_search_that_finds_nothing_is_not_an_error(tmp_path, monkeypatch):
    _answer(monkeypatch, FakeResponse(payload={"feed": {"entry": []}}))

    assert _search(tmp_path).results == []


def test_fetchez_get_propagates_failed_search_by_default(tmp_path, monkeypatch):
    """Strict API execution must propagate the original search error."""
    _answer(monkeypatch, None)

    with pytest.raises(
        earthdata.EarthdataSearchError,
        match="no response",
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
        FakeResponse(payload={"feed": {"entry": []}}),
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


# def test_fetchez_get_propagates_failed_search_by_default(tmp_path, monkeypatch):
#     """Strict API execution must propagate search errors.

#     Historically fetchez.get() caught discovery exceptions and returned
#     [], conflating failed searches with successful empty searches.

#     Since ignore_failures now defaults to False throughout Fetchez,
#     discovery failures are propagated unless tolerance is requested.
#     """

#     _answer(monkeypatch, None)

#     with pytest.raises(RuntimeError, match="Query failed"):
#         fetchez.get(
#             "icesat2",
#             outdir=str(tmp_path),
#             short_name="ATL08",
#             filename_filter="20241107234251_08052501_007",
#             version="",
#         )


# def test_fetchez_get_ignores_failed_search_when_requested(
#     tmp_path, monkeypatch, caplog
# ):
#     """Tolerant API execution preserves the former empty-result behavior."""
#     _answer(monkeypatch, None)

#     with caplog.at_level(logging.WARNING, logger="fetchez.api"):
#         results = fetchez.get(
#             "icesat2",
#             outdir=str(tmp_path),
#             short_name="ATL08",
#             filename_filter="20241107234251_08052501_007",
#             version="",
#             ignore_failures=True,
#         )

#     assert results == []
#     assert "Query failed" in caplog.text


@pytest.mark.parametrize(
    "response",
    [None, FakeResponse(status_code=503), FakeResponse(bad_json=True)],
    ids=["no-response", "http-error", "unreadable"],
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
    assert "Treating it as no results" in caplog.text
