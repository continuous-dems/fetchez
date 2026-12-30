"""Fetch on a caller's HTTP session, using a local HTTP server."""

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import requests

from fetchez import core
from fetchez.modules import FetchModule

DATA = b"0123456789" * 100


class _Server(BaseHTTPRequestHandler):
    """A portal: /project issues a cookie, and /download refuses requests without it."""

    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.requests.append((self.path, self.headers))
        status, body, headers = 200, b"ok", {}

        if self.path == "/project":
            headers["Set-Cookie"] = "gate=open; Path=/"
        elif self.path == "/download":
            if self.headers.get("Cookie") != "gate=open":
                status = 403
            elif self.headers.get("Range"):
                first, last = self.headers["Range"].removeprefix("bytes=").split("-")
                start, end = int(first), int(last or len(DATA) - 1)
                status, body = 206, DATA[start : end + 1]
                headers["Content-Range"] = f"bytes {start}-{end}/{len(DATA)}"
            else:
                body = DATA
        elif self.path == "/flaky" and len(self.server.requests) == 1:
            status = 503
        elif self.path.startswith("/redirect"):
            status = 302
            host = "localhost" if self.path == "/redirect-host" else "127.0.0.1"
            headers["Location"] = f"http://{host}:{self.server.server_port}/end"

        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def server(monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setattr(core.Fetch, "_retry_delay", lambda *_: 0)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Server)
    httpd.requests = []
    httpd.url = f"http://127.0.0.1:{httpd.server_port}"
    threading.Thread(target=httpd.serve_forever, args=(0.01,), daemon=True).start()
    yield httpd
    httpd.shutdown()
    httpd.server_close()


def _track_close(session, monkeypatch):
    closed = []
    close = session.close
    monkeypatch.setattr(session, "close", lambda: (closed.append(True), close()))
    return closed


def _sent(server, **options):
    """The headers of one request on /end."""
    with core.Fetch(f"{server.url}/end", **options).fetch_req(tries=1):
        pass
    return server.requests[-1][1]


@pytest.mark.parametrize("session_type", [requests.Session, core.fetchezSession])
def test_fetches_on_one_session_share_its_cookies(server, tmp_path, session_type):
    dst = tmp_path / "data"
    (tmp_path / "data.part").write_bytes(DATA[:100])

    with session_type() as session:
        with core.Fetch(f"{server.url}/project", session=session).fetch_req():
            pass
        download = core.Fetch(f"{server.url}/download", session=session)
        assert download.fetch_file(dst, verbose=False) == 0

    assert dst.read_bytes() == DATA
    assert server.requests[-1][1]["Range"] == "bytes=100-"


def test_fetches_without_a_session_stay_separate(server, tmp_path):
    with core.Fetch(f"{server.url}/project").fetch_req():
        pass
    with pytest.raises(core.FetchError, match="403"):
        core.Fetch(f"{server.url}/download").fetch_file(tmp_path / "x", verbose=False)


def test_supplied_session_is_never_closed(server, tmp_path, monkeypatch):
    with requests.Session() as session:
        closed = _track_close(session, monkeypatch)

        with core.Fetch(f"{server.url}/project", session=session) as fetch:
            assert fetch.session is session
            fetch.fetch_file(tmp_path / "project", verbose=False)
        with pytest.raises(core.FetchError, match="403"):
            session.cookies.clear()
            with core.Fetch(f"{server.url}/download", session=session) as fetch:
                fetch.fetch_file(tmp_path / "download", verbose=False)

        assert closed == []


def test_own_session_is_closed(monkeypatch):
    with core.Fetch("https://example.test/data") as fetch:
        closed = _track_close(fetch.session, monkeypatch)
    assert closed == [True]


@pytest.mark.parametrize("shared", [False, True])
def test_fetch_entry_closes_only_its_own_session(server, tmp_path, monkeypatch, shared):
    closed = []

    class Module(FetchModule):
        name = "session_test"

        def make_fetch(self, url, **kwargs):
            fetch = super().make_fetch(
                url, session=session if shared else None, **kwargs
            )
            closed.append(_track_close(fetch.session, monkeypatch))
            return fetch

    with requests.Session() as session:
        module = Module(outdir=str(tmp_path))
        entry = {"url": f"{server.url}/end", "dst_fn": str(tmp_path / "end")}
        assert module.fetch_entry(entry, verbose=False) == 0
        assert closed == [[] if shared else [True]]


@pytest.mark.parametrize(
    "session_headers,fetch_headers,expected",
    [
        ({}, None, core.R_HEADERS["User-Agent"]),
        ({"user-agent": "session"}, None, "session"),
        ({"User-Agent": "session"}, {"user-agent": "fetch"}, "fetch"),
        ({"User-Agent": "session"}, {}, "session"),
    ],
)
def test_header_precedence(server, session_headers, fetch_headers, expected):
    with requests.Session() as session:
        session.headers.update({"X-Session": "1", **session_headers})
        before = dict(session.headers)
        sent = _sent(server, session=session, headers=fetch_headers)

        assert sent.get_all("User-Agent") == [expected]
        assert sent["X-Session"] == "1"
        assert dict(session.headers) == before


BASIC = requests.auth._basic_auth_str


@pytest.mark.parametrize(
    "options,expected",
    [
        ({}, BASIC("session", "s")),
        ({"auth": ("fetch", "f")}, BASIC("fetch", "f")),
        ({"headers": {"authorization": "Bearer fetch"}}, "Bearer fetch"),
        (
            {"headers": {"Authorization": "Bearer fetch"}, "auth": ("fetch", "f")},
            BASIC("fetch", "f"),
        ),
    ],
)
def test_auth_precedence(server, options, expected):
    with requests.Session() as session:
        session.auth = ("session", "s")
        sent = _sent(server, session=session, **options)
        assert sent.get_all("Authorization") == [expected]


@pytest.mark.parametrize(
    "path,session_type,kept",
    [
        ("/redirect", requests.Session, True),
        ("/redirect-host", requests.Session, False),
        ("/redirect-host", core.fetchezSession, False),
    ],
)
def test_credentials_of_a_fetch_do_not_follow_it_to_another_host(
    server, path, session_type, kept
):
    with session_type() as session:
        url = f"{server.url}{path}"
        with core.Fetch(url, session=session, auth=("fetch", "f")).fetch_req():
            pass
    assert [request[0] for request in server.requests] == [path, "/end"]
    assert ("Authorization" in server.requests[-1][1]) is kept


def test_fetchez_session_keeps_its_own_credentials_on_a_redirect(server):
    auth = requests.auth.HTTPBasicAuth("login", "l")
    with core.fetchezSession(rauth=auth) as session:
        url = f"{server.url}/redirect-host"
        with core.Fetch(url, session=session, auth=auth).fetch_req():
            pass
    assert server.requests[-1][1]["Authorization"] == BASIC("login", "l")


@pytest.mark.parametrize(
    "options,session_verify,expected",
    [
        ({}, "ca.pem", "ca.pem"),
        ({}, False, False),
        ({"verify": True}, False, True),
        ({"verify": False}, True, False),
    ],
)
def test_verify_precedence(monkeypatch, options, session_verify, expected):
    seen = []

    class Stop(Exception):
        pass

    def send(self, request, **kwargs):
        seen.append(kwargs["verify"])
        raise Stop

    monkeypatch.delenv("REQUESTS_CA_BUNDLE", raising=False)
    monkeypatch.delenv("CURL_CA_BUNDLE", raising=False)
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    with requests.Session() as session:
        session.verify = session_verify
        with pytest.raises(Stop):
            core.Fetch("https://example.test/", session=session, **options).fetch_req()
    assert seen == [expected]


def test_retry_and_cancellation_on_a_supplied_session(server, tmp_path):
    cancel_event = threading.Event()
    with requests.Session() as session:
        fetch = core.Fetch(
            f"{server.url}/flaky", session=session, cancel_event=cancel_event
        )
        assert fetch.fetch_file(tmp_path / "data", verbose=False) == 0
        assert len(server.requests) == 2

        cancel_event.set()
        with pytest.raises(core.FetchCancelled):
            fetch.fetch_req()
        assert len(server.requests) == 2

        # The session still works for the caller.
        assert session.get(f"{server.url}/end").status_code == 200


def test_fetch_and_http_file_share_a_session(server, tmp_path):
    with requests.Session() as session:
        with core.Fetch(f"{server.url}/project", session=session).fetch_req():
            pass
        with core.HttpFile(f"{server.url}/download", session=session) as remote:
            assert remote.read(10) == DATA[:10]
        download = core.Fetch(f"{server.url}/download", session=session)
        assert download.fetch_file(tmp_path / "data", verbose=False) == 0
