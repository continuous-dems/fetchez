import io
import re
import random
import threading
import zipfile

from http.server import (
    BaseHTTPRequestHandler,
    ThreadingHTTPServer,
)

import pytest
import requests

from fetchez.core import HttpFile


@pytest.fixture
def range_server():
    """Serve a binary resource with HTTP byte-range support."""

    state = {
        "data": bytes(range(256)) * 1024,
        "etag": '"version-1"',
        "requests": [],
    }

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            range_header = self.headers.get("Range")

            state["requests"].append(
                {
                    "path": self.path,
                    "range": range_header,
                    "if_match": self.headers.get("If-Match"),
                }
            )

            data = state["data"]
            size = len(data)

            if_match = self.headers.get("If-Match")

            if if_match and if_match != state["etag"]:
                self.send_response(412)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return

            if not range_header:
                self.send_response(200)
                self.send_header("Content-Length", str(size))
                self.end_headers()
                self.wfile.write(data)
                return

            match = re.fullmatch(
                r"bytes=(\d+)-(\d+)",
                range_header,
            )

            if match is None:
                self.send_error(400)
                return

            start, end = map(int, match.groups())

            if start >= size or end < start:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{size}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return

            end = min(end, size - 1)
            payload = data[start : end + 1]

            self.send_response(206)

            self.send_header(
                "Content-Range",
                f"bytes {start}-{end}/{size}",
            )

            self.send_header(
                "Content-Length",
                str(len(payload)),
            )

            self.send_header("Accept-Ranges", "bytes")
            self.send_header("ETag", state["etag"])

            self.end_headers()
            self.wfile.write(payload)

    server = ThreadingHTTPServer(
        ("127.0.0.1", 0),
        Handler,
    )

    thread = threading.Thread(
        target=server.serve_forever,
        daemon=True,
    )

    thread.start()

    host, port = server.server_address

    state["url"] = f"http://{host}:{port}/data"

    try:
        yield state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_httpfile_random_access(range_server):
    data = range_server["data"]

    with HttpFile(range_server["url"]) as remote:
        assert remote.size == len(data)
        assert remote.tell() == 0
        assert remote.readable()
        assert remote.seekable()
        assert not remote.writable()

        assert remote.read(32) == data[:32]
        assert remote.tell() == 32

        remote.seek(100)
        assert remote.read(20) == data[100:120]

        remote.seek(-10, io.SEEK_CUR)
        assert remote.tell() == 110

        remote.seek(-16, io.SEEK_END)
        assert remote.read() == data[-16:]

        assert remote.read(1) == b""


@pytest.mark.parametrize(
    "cache_size",
    [0, 4096, 16384],
)
def test_httpfile_matches_bytesio(
    range_server,
    cache_size,
):
    rng = random.Random(42)

    data = range_server["data"]

    with (
        io.BytesIO(data) as expected,
        HttpFile(
            range_server["url"],
            block_size=1024,
            cache_size=cache_size,
        ) as remote,
    ):
        for _ in range(50):
            offset = rng.randrange(len(data) + 100)
            size = rng.randrange(0, 2048)

            assert remote.seek(offset) == expected.seek(offset)

            assert remote.read(size) == expected.read(size)

            assert remote.tell() == expected.tell()


def test_httpfile_cache_hit(range_server):
    with HttpFile(
        range_server["url"],
        block_size=1024,
        cache_size=4096,
    ) as remote:
        assert remote.read(10) == range_server["data"][:10]

        before = len(range_server["requests"])

        remote.seek(100)

        assert remote.read(20) == range_server["data"][100:120]

        assert len(range_server["requests"]) == before
        assert remote.stats["cache_hits"] == 1


def test_httpfile_cross_block_read(range_server):
    with HttpFile(
        range_server["url"],
        block_size=1024,
        cache_size=4096,
    ) as remote:
        remote.seek(1000)

        assert remote.read(100) == range_server["data"][1000:1100]

        assert remote.stats["cache_misses"] == 2


def test_httpfile_large_read_bypasses_cache(range_server):
    with HttpFile(
        range_server["url"],
        block_size=1024,
        cache_size=4096,
    ) as remote:
        before = len(range_server["requests"])

        remote.seek(500)

        assert remote.read(8192) == range_server["data"][500:8692]

        assert len(range_server["requests"]) == before + 1

        assert range_server["requests"][-1]["range"] == "bytes=500-8691"

        assert remote.stats["cache_misses"] == 0


def test_httpfile_resource_changed(range_server):
    from fetchez.core import RemoteResourceChanged

    with HttpFile(
        range_server["url"],
        block_size=1024,
        cache_size=4096,
    ) as remote:
        remote.read(10)

        # Replace the representation without changing its size.
        range_server["etag"] = '"version-2"'
        range_server["data"] = bytes(len(range_server["data"]))

        remote.seek(4096)

        with pytest.raises(RemoteResourceChanged):
            remote.read(10)

        # Even previously cached bytes must no longer
        # be accessible.
        remote.seek(0)

        with pytest.raises(RemoteResourceChanged):
            remote.read(10)


def test_httpfile_external_session(range_server, monkeypatch):
    with requests.Session() as session:
        closed = []

        original_close = session.close

        def track_close():
            closed.append(True)
            original_close()

        monkeypatch.setattr(session, "close", track_close)

        with HttpFile(
            range_server["url"],
            session=session,
        ) as remote:
            assert remote.read(10)

        assert remote.closed
        assert not closed


@pytest.mark.parametrize(
    "cache_size",
    [0, 1024**2],
)
def test_httpfile_remote_zip(
    range_server,
    cache_size,
):
    buffer = io.BytesIO()

    members = {
        "index/footprint.shp": b"sample geometry",
        "index/footprint.shx": b"sample index",
        "index/footprint.dbf": b"sample attributes",
        "index/footprint.prj": b"sample projection",
    }

    with zipfile.ZipFile(
        buffer,
        mode="w",
        compression=zipfile.ZIP_DEFLATED,
    ) as archive:
        for name, content in members.items():
            archive.writestr(name, content)

        # An unrelated, large member that should never
        # need to be downloaded.
        archive.writestr(
            "data/large_dataset.bin",
            bytes(4 * 1024**2),
            compress_type=zipfile.ZIP_STORED,
        )

    range_server["data"] = buffer.getvalue()

    with HttpFile(
        range_server["url"],
        cache_size=cache_size,
    ) as remote:
        with zipfile.ZipFile(remote) as archive:
            assert set(members).issubset(archive.namelist())

            for name, expected in members.items():
                with archive.open(name) as source:
                    assert source.read() == expected

        assert remote.stats["bytes_received"] < remote.size * 0.05

    assert remote.closed


def test_httpfile_remote_hdf5(range_server):
    h5py = pytest.importorskip("h5py")
    np = pytest.importorskip("numpy")

    expected = np.arange(
        512 * 512,
        dtype=np.float64,
    ).reshape(512, 512)

    buffer = io.BytesIO()

    with h5py.File(buffer, "w") as ds:
        ds.create_dataset(
            "elevation",
            data=expected,
            chunks=(128, 128),
            compression="gzip",
        )

    range_server["data"] = buffer.getvalue()

    with HttpFile(
        range_server["url"],
        block_size=4096,
        cache_size=1024**2,
    ) as remote:
        with h5py.File(
            remote,
            "r",
            rdcc_nbytes=8 * 1024**2,
        ) as ds:
            elevation = ds["elevation"]

            subset = elevation[30:60, 40:70]

            np.testing.assert_array_equal(
                subset,
                expected[30:60, 40:70],
            )

            before = len(range_server["requests"])

            neighboring = elevation[60:90, 70:100]

            np.testing.assert_array_equal(
                neighboring,
                expected[60:90, 70:100],
            )

            assert len(range_server["requests"]) == before
