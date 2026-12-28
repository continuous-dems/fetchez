"""fetch_file() against servers that compress, using a local HTTP server."""

import gzip
import os
import threading
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from fetchez import core

TEXT = b"1.0,2.0,3.0\n" * 2000
GZ_FILE = gzip.compress(TEXT, mtime=0)
MULTI_MEMBER_GZIP = gzip.compress(b"first member\n", mtime=0) + gzip.compress(
    b"second member\n", mtime=0
)
LARGE = os.urandom(1024 * 1024)
BODIES = {"/data.csv": TEXT, "/data.xyz.gz": GZ_FILE, "/large.bin": LARGE}


class _Server(BaseHTTPRequestHandler):
    """Gzips when the client accepts it.

    As in RFC 9110, Range and Content-Range count bytes of the selected
    representation, which is the gzip stream when the response is encoded.
    """

    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.requests.append(self.headers)
        path, _, query = self.path.partition("?")

        if path == "/multi-member.csv":
            # Send two concatenated gzip members without recompressing them.
            body = MULTI_MEMBER_GZIP
            encoded = True
        else:
            body = BODIES[path]
            accepted = self.headers.get("Accept-Encoding", "")
            force_gzip = query in ("forcegzip", "interruptgzip")
            encoded = force_gzip or "gzip" in accepted.lower()

            if encoded:
                body = gzip.compress(body, mtime=0)

        status, content_range = 200, None
        requested = self.headers.get("Range")
        if requested:
            start = int(requested.removeprefix("bytes=").rstrip("-"))
            if start >= len(body):
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{len(body)}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            status = 206
            content_range = f"bytes {start}-{len(body) - 1}/{len(body)}"
            body = body[start:]

        self.send_response(status)
        if encoded:
            self.send_header("Content-Encoding", "gzip")
        if content_range:
            self.send_header("Content-Range", content_range)
        if query == "nolength":
            # The body ends when the connection closes.
            self.send_header("Connection", "close")
        else:
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()

        if query == "interruptgzip" and self.server.interrupt_count == 0:
            self.server.interrupt_count += 1
            self.wfile.write(body[: len(body) // 2])
            self.wfile.flush()
            self.close_connection = True
            return

        self.wfile.write(body)


@pytest.fixture
def server(monkeypatch):
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Server)
    httpd.requests = []
    httpd.interrupt_count = 0
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield httpd
    httpd.shutdown()
    httpd.server_close()


def _fetch(server, path, dst, **kwargs):
    url = f"http://127.0.0.1:{server.server_port}{path}"
    return core.Fetch(url).fetch_file(dst, tries=1, verbose=False, **kwargs)


@pytest.mark.parametrize(
    "path",
    [
        "/data.csv",  # server would gzip this in transit
        "/data.xyz.gz",  # a real .gz file must be saved byte for byte
        "/large.bin",  # many chunks
        "/data.csv?nolength",
        "/data.xyz.gz?nolength",
    ],
)
def test_saves_the_unencoded_file(server, tmp_path, path):
    dst = tmp_path / "out"
    assert _fetch(server, path, dst) == 0
    assert dst.read_bytes() == BODIES[path.partition("?")[0]]
    assert server.requests[0]["Accept-Encoding"] == "identity"


@pytest.mark.parametrize(
    "name",
    ["Accept-Encoding", "accept-encoding", "ACCEPT-ENCODING", "aCcEpT-eNcOdInG"],
)
def test_caller_value_is_kept_in_any_case(server, tmp_path, name):
    url = f"http://127.0.0.1:{server.server_port}/data.csv"
    fetch = core.Fetch(url, headers={name: "gzip"})
    assert fetch.fetch_file(tmp_path / "out", verbose=False) == 0
    assert server.requests[0].get_all("Accept-Encoding") == ["gzip"]
    assert (tmp_path / "out").read_bytes() == TEXT


def test_identity_is_added_beside_other_headers(server, tmp_path):
    url = f"http://127.0.0.1:{server.server_port}/data.csv"
    fetch = core.Fetch(url, headers={"X-Test": "1"})
    assert fetch.fetch_file(tmp_path / "out", verbose=False) == 0
    assert server.requests[0].get_all("Accept-Encoding") == ["identity"]
    assert server.requests[0]["X-Test"] == "1"
    assert fetch.headers == {"X-Test": "1"}


def test_resume_uses_unencoded_offsets(server, tmp_path):
    dst = tmp_path / "out"
    (tmp_path / "out.part").write_bytes(TEXT[:100])
    assert _fetch(server, "/data.csv", dst) == 0
    assert server.requests[0]["Range"] == "bytes=100-"
    assert dst.read_bytes() == TEXT


def test_recovers_from_part_left_by_the_old_failure(server, tmp_path):
    # Before the fix, a failed run left the whole decoded body in .part.
    dst = tmp_path / "out"
    (tmp_path / "out.part").write_bytes(TEXT)
    assert _fetch(server, "/data.csv", dst) == 0
    assert dst.read_bytes() == TEXT
    assert not (tmp_path / "out.part").exists()


def test_existing_file_is_reused_unless_overwrite(server, tmp_path):
    dst = tmp_path / "out"
    dst.write_bytes(b"cached")
    assert _fetch(server, "/data.csv", dst) == 0
    assert dst.read_bytes() == b"cached"
    assert server.requests == []

    assert _fetch(server, "/data.csv", dst, overwrite=True) == 0
    assert dst.read_bytes() == TEXT


def test_handles_server_ignoring_identity(server, tmp_path):
    dst = tmp_path / "out"

    assert _fetch(server, "/data.csv?forcegzip", dst) == 0

    assert server.requests[0]["Accept-Encoding"] == "identity"
    assert dst.read_bytes() == TEXT


def test_restarts_interrupted_gzip_download_from_zero(server, tmp_path):
    dst = tmp_path / "out"
    url = f"http://127.0.0.1:{server.server_port}/data.csv?interruptgzip"
    fetch = core.Fetch(url, headers={"Accept-Encoding": "gzip"})

    assert fetch.fetch_file(dst, tries=2, verbose=False) == 0

    assert len(server.requests) == 2
    assert all("Range" not in request for request in server.requests)
    assert dst.read_bytes() == TEXT
    assert not (tmp_path / "out.part").exists()


def test_cancellation_during_gzip_download_cleans_partial_file(server, tmp_path):
    dst = tmp_path / "out"
    fetch = core.Fetch(
        f"http://127.0.0.1:{server.server_port}/data.csv",
        headers={"Accept-Encoding": "gzip"},
    )

    checks = 0

    def cancel_after_first_chunk():
        nonlocal checks
        checks += 1
        if checks > 1:
            raise core.FetchCancelled("Fetch cancelled")

    fetch._check_cancelled = cancel_after_first_chunk

    with pytest.raises(core.FetchCancelled):
        fetch.fetch_file(dst, tries=1, verbose=False)

    assert not dst.exists()
    assert not (tmp_path / "out.part").exists()


def test_decodes_concatenated_gzip_members(server, tmp_path):
    dst = tmp_path / "out"

    url = f"http://127.0.0.1:{server.server_port}/multi-member.csv"
    fetch = core.Fetch(url, headers={"Accept-Encoding": "gzip"})

    assert fetch.fetch_file(dst, verbose=False) == 0
    assert dst.read_bytes() == b"first member\nsecond member\n"


class _Fixed(BaseHTTPRequestHandler):
    """Sends server.body with server.coding, whatever the request asks for."""

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.server.requests.append(self.headers)
        self.send_response(200)
        self.send_header("Content-Encoding", self.server.coding)
        if self.server.length:
            self.send_header("Content-Length", str(len(self.server.body)))
        self.end_headers()
        self.wfile.write(self.server.body)


@pytest.fixture
def fixed(server):
    server.RequestHandlerClass = _Fixed
    server.length = True
    return server


@pytest.mark.parametrize("length", [True, False])
@pytest.mark.parametrize(
    "coding,body",
    [
        ("deflate", zlib.compress(TEXT)),
        ("x-gzip", GZ_FILE),
        ("none", TEXT),
        ("utf-8", TEXT),
    ],
)
def test_other_codings_still_work(fixed, tmp_path, coding, body, length):
    fixed.coding, fixed.body, fixed.length = coding, body, length
    assert _fetch(fixed, "/x", tmp_path / "out") == 0
    assert (tmp_path / "out").read_bytes() == TEXT
    assert [p.name for p in tmp_path.glob("out.*") if p.suffix != ".lock"] == []


@pytest.mark.parametrize("name", ["a.gz", "a.tgz"])
@pytest.mark.parametrize("length", [True, False])
def test_mislabelled_gz_file_is_saved_as_sent(fixed, tmp_path, name, length):
    fixed.coding, fixed.body, fixed.length = "gzip", GZ_FILE, length
    assert _fetch(fixed, "/x", tmp_path / name) == 0
    assert (tmp_path / name).read_bytes() == GZ_FILE


def test_gzip_encoded_gz_file_is_decoded_once(fixed, tmp_path):
    fixed.coding, fixed.body = "gzip", gzip.compress(GZ_FILE, mtime=0)
    assert _fetch(fixed, "/x", tmp_path / "a.gz") == 0
    assert (tmp_path / "a.gz").read_bytes() == GZ_FILE


@pytest.mark.parametrize("length", [True, False])
@pytest.mark.parametrize(
    "coding,body",
    [
        ("gzip", GZ_FILE[:-10]),
        ("gzip", b"not gzip" * 10),
        ("gzip", b""),
        ("deflate", b"not deflate" * 10),
    ],
)
def test_bad_encoded_response_is_rejected(fixed, tmp_path, coding, body, length):
    fixed.coding, fixed.body, fixed.length = coding, body, length
    with pytest.raises(core.FetchError):
        _fetch(fixed, "/x", tmp_path / "out")
    assert [p.name for p in tmp_path.iterdir() if p.suffix != ".lock"] == []


@pytest.mark.parametrize("coding", ["gzip", "deflate"])
def test_failed_replace_leaves_nothing_to_resume(fixed, tmp_path, monkeypatch, coding):
    fixed.coding = coding
    fixed.body = GZ_FILE if coding == "gzip" else zlib.compress(TEXT)

    def fail(*args):
        raise OSError("replace failed")

    monkeypatch.setattr(core.os, "replace", fail)
    with pytest.raises(OSError, match="replace failed"):
        _fetch(fixed, "/x", tmp_path / "out")
    assert [p.name for p in tmp_path.iterdir() if p.suffix != ".lock"] == []


@pytest.mark.parametrize("coding", ["gzip", "deflate"])
def test_progress_counts_encoded_bytes(fixed, tmp_path, monkeypatch, coding):
    fixed.coding = coding
    fixed.body = GZ_FILE if coding == "gzip" else zlib.compress(TEXT)
    bars = []

    class Bar:
        def __init__(self, total=None, initial=0, **kwargs):
            self.total, self.n = total, initial
            bars.append(self)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def update(self, amount):
            self.n += amount

    monkeypatch.setattr(core, "tqdm", Bar)
    assert _fetch(fixed, "/x", tmp_path / "out") == 0
    assert bars[0].n == bars[0].total == len(fixed.body)


@pytest.mark.parametrize(
    "session_value,header_value,sent",
    [
        (None, None, "identity"),
        ("gzip", None, "gzip"),
        ("gzip", "identity", "identity"),
        ("identity", "gzip", "gzip"),
    ],
)
def test_accept_encoding_precedence(
    server, tmp_path, session_value, header_value, sent
):
    url = f"http://127.0.0.1:{server.server_port}/data.csv"
    headers = {"Accept-Encoding": header_value} if header_value else None
    fetch = core.Fetch(url, headers=headers)
    if session_value:
        fetch.session.headers["Accept-Encoding"] = session_value
    assert fetch.fetch_file(tmp_path / "out", verbose=False) == 0
    assert server.requests[0].get_all("Accept-Encoding") == [sent]
    assert (tmp_path / "out").read_bytes() == TEXT


@pytest.mark.parametrize("path", ["/data.xyz.gz", "/data.xyz.gz?forcegzip"])
def test_temp_files_from_a_killed_run_are_ignored(server, tmp_path, path):
    (tmp_path / "a.gz.part.encoded").write_bytes(b"stale")
    (tmp_path / "a.gz.part.decoded").write_bytes(b"stale")
    assert _fetch(server, path, tmp_path / "a.gz") == 0
    assert (tmp_path / "a.gz").read_bytes() == GZ_FILE
