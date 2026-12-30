"""Random-access contracts over actual HTTP range responses."""

import io

import pytest

from fetchez import core

pytestmark = pytest.mark.integration


def test_sparse_reads_cache_and_retry(provider):
    with core.HttpFile(
        provider.url + "/blob",
        block_size=1024,
        cache_size=4096,
        timeout=3,
        read_timeout=3,
        tries=2,
    ) as remote:
        assert remote.size == len(provider.payload)
        provider.failures["/blob"] = 1
        remote.seek(1010)
        assert remote.read(40) == provider.payload[1010:1050]
        assert remote.stats["retries"] == 1
        before = len(provider.seen("/blob"))
        remote.seek(1010)
        buffer = bytearray(40)
        assert remote.readinto(buffer) == 40
        assert bytes(buffer) == provider.payload[1010:1050]
        assert len(provider.seen("/blob")) == before
        remote.seek(-19, io.SEEK_END)
        assert remote.read(50) == provider.payload[-19:]
        assert remote.read(1) == b""
        assert remote.stats["cache_hits"] >= 2
        assert remote.stats["bytes_received"] < len(provider.payload)
    assert all(h["Accept-Encoding"] == "identity" for h in provider.seen("/blob"))


def test_cached_redirect_refresh(provider):
    with core.HttpFile(
        provider.url + "/redirect",
        cache_redirects=True,
        timeout=3,
        read_timeout=3,
        tries=1,
    ) as remote:
        remote.seek(2000)
        assert remote.read(25) == provider.payload[2000:2025]
        assert len(provider.seen("/redirect")) == 1
        provider.expired_paths.add("/blob")
        provider.redirect_target = "/replacement"
        remote.seek(8000)
        assert remote.read(25) == provider.payload[8000:8025]
        assert remote.stats["redirect_refreshes"] == 1
        assert len(provider.seen("/redirect")) == 2
        assert provider.seen("/replacement")[-1]["Range"] == "bytes=8000-8024"


def test_changed_resource_invalidates_cached_reads(provider):
    with core.HttpFile(
        provider.url + "/blob",
        block_size=1024,
        cache_size=2048,
        timeout=3,
        read_timeout=3,
        tries=1,
    ) as remote:
        assert remote.read(10) == provider.payload[:10]
        provider.etag = '"v2"'
        remote.seek(4096)
        with pytest.raises(core.RemoteResourceChanged):
            remote.read(10)
        remote.seek(0)
        with pytest.raises(core.RemoteResourceChanged):
            remote.read(10)


def test_hdf5_consumer_reads_remote_file(provider, tmp_path):
    h5py = pytest.importorskip("h5py")
    np = pytest.importorskip("numpy")
    source = tmp_path / "grid.h5"
    values = np.arange(512 * 512, dtype="int32").reshape(512, 512)
    with h5py.File(source, "w") as local:
        local.create_dataset("elevation", data=values, chunks=(32, 32))
    provider.payload = source.read_bytes()
    with core.HttpFile(
        provider.url + "/blob",
        block_size=4096,
        cache_size=32768,
        timeout=3,
        read_timeout=3,
        tries=1,
    ) as remote:
        with h5py.File(remote, "r") as dataset:
            actual = dataset["elevation"][100:110, 200:212]
            np.testing.assert_array_equal(actual, values[100:110, 200:212])
        assert remote.stats["bytes_received"] < len(provider.payload)


def test_cancelled_remote_read_does_not_issue_request(provider):
    import threading

    cancel_event = threading.Event()
    with core.HttpFile(
        provider.url + "/blob",
        cancel_event=cancel_event,
        timeout=3,
        read_timeout=3,
        tries=1,
    ) as remote:
        before = len(provider.seen("/blob"))
        cancel_event.set()
        with pytest.raises(core.FetchCancelled):
            remote.read(32)
        assert remote.tell() == 0
        assert len(provider.seen("/blob")) == before
