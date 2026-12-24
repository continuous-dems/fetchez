"""Exercise both remote backends against a deterministic local range server."""

import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from fetchez.modules.remote_subset import RemoteSubset
from fetchez.spatial import Region
from fetchez.subset import subset_hdf5, subset_raster


@pytest.fixture
def range_server():
    state = {"payload": b"", "ranges": [], "ignore_range": False, "full_requests": 0}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_HEAD(self):
            self.send_response(200)
            self.send_header("Content-Length", str(len(state["payload"])))
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()

        def do_GET(self):
            data = state["payload"]
            header = self.headers.get("Range")
            if header is None or state["ignore_range"]:
                if header is None:
                    state["full_requests"] += 1
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Accept-Ranges", "bytes")
                self.end_headers()
                try:
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError):
                    pass
                return
            match = re.fullmatch(r"bytes=(\d+)-(\d*)", header)
            if not match:
                self.send_error(400)
                return
            start = int(match[1])
            end = min(int(match[2]) if match[2] else len(data) - 1, len(data) - 1)
            if start > end:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{len(data)}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            state["ranges"].append((start, end))
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
            self.send_header("Content-Length", str(end - start + 1))
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("ETag", '"fixture"')
            self.end_headers()
            self.wfile.write(data[start : end + 1])

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield state, f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def _acquire(tmp_path, url, backend, region, **kwargs):
    module = RemoteSubset(
        url=url,
        backend=backend,
        src_region=region,
        outdir=tmp_path,
        range_tries=1,
        timeout=5,
        read_timeout=5,
        **kwargs,
    )
    module.run()
    entry = module.results[0]
    assert module.fetch_entry(entry) == 0
    return entry


def test_hdf5_remote_local_equivalence(tmp_path, range_server):
    h5py = pytest.importorskip("h5py")
    state, url = range_server
    path = tmp_path / "source.h5"
    rng = np.random.default_rng(42)
    with h5py.File(path, "w") as ds:
        ds["longitude"] = np.arange(360.0)
        ds["latitude"] = np.arange(-90.0, 91.0)
        ds.create_dataset(
            "z", data=rng.normal(size=(181, 360)), chunks=(16, 32), compression="gzip"
        )
    state["payload"] = path.read_bytes()
    region = Region(-2, 2, -1, 1, srs="EPSG:4326")
    with h5py.File(path, "r") as ds:
        expected = subset_hdf5(ds, region, variable="z", periodic_x=True)
    entry = _acquire(
        tmp_path, url + "/source.h5", "hdf5", region, variable="z", periodic_x=True
    )
    with rasterio.open(entry["dst_fn"]) as ds:
        np.testing.assert_array_equal(ds.read(1), expected.data)
        assert ds.transform == expected.transform
    assert state["ranges"]
    assert entry["subset_transport"]["bytes_received"] < len(state["payload"])


def test_raster_remote_local_equivalence(tmp_path, range_server):
    state, url = range_server
    path = tmp_path / "source.tif"
    rng = np.random.default_rng(42)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=512,
        height=512,
        count=1,
        dtype="int16",
        crs="EPSG:4326",
        transform=from_origin(-4, 4, 0.01, 0.01),
        tiled=True,
        blockxsize=64,
        blockysize=64,
        compress="deflate",
        nodata=-9999,
    ) as ds:
        data = rng.integers(-100, 1000, size=(512, 512), dtype="int16")
        data[102, 102] = -9999
        ds.write(data, 1)
        ds.scales = (0.5,)
        ds.offsets = (10.0,)
    state["payload"] = path.read_bytes()
    region = Region(-3, -2.8, 2.8, 3, srs="EPSG:4326")
    with rasterio.open(path) as ds:
        expected = subset_raster(ds, region)
    entry = _acquire(tmp_path, url + "/source.tif", "raster", region)
    with rasterio.open(entry["dst_fn"]) as ds:
        np.testing.assert_array_equal(ds.read(1), expected.data)
        np.testing.assert_array_equal(ds.read(1, masked=True).mask, expected.mask)
        assert ds.transform == expected.transform
        assert ds.scales == (0.5,) and ds.offsets == (10.0,)
    assert state["ranges"]


def test_hdf5_unsupported_ranges_raise(tmp_path, range_server):
    pytest.importorskip("h5py")
    state, url = range_server
    state["payload"] = bytes(65536)
    state["ignore_range"] = True
    module = RemoteSubset(
        url=url + "/source.h5",
        variable="z",
        src_region=Region(-1, 1, -1, 1),
        outdir=tmp_path,
        range_tries=1,
    )
    module.run()
    entry = module.results[0]
    with pytest.raises(OSError, match="did not honor"):
        module.fetch_entry(entry)
    assert state["full_requests"] == 0
    assert entry["status"] == -1
    assert not list((tmp_path / "remote_subset").glob("*.tif"))
