"""Real transfers through Fetch and the base module acquisition path."""

import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from fetchez import core
from fetchez.modules.base import HttpDataset

pytestmark = pytest.mark.integration


@pytest.mark.parametrize("endpoint", ["/blob", "/ignore-range", "/gzip"])
def test_resume_publishes_exact_bytes(provider, tmp_path, endpoint):
    dst = tmp_path / "data.bin"
    part = tmp_path / "data.bin.part"
    offset = 128 if endpoint == "/gzip" else 8192
    part.write_bytes(provider.payload[:offset])
    fetch = core.Fetch(provider.url + endpoint)
    with fetch.session:
        assert (
            fetch.fetch_file(dst, tries=2, timeout=3, read_timeout=3, verbose=False)
            == 0
        )
    assert dst.read_bytes() == provider.payload
    assert not part.exists()
    assert not (tmp_path / "data.bin.part.decoded").exists()
    sent = provider.seen(endpoint)
    assert sent[0]["Range"] == f"bytes={offset}-"
    assert sent[0]["Accept-Encoding"] == "identity"
    if endpoint == "/gzip":
        assert len(sent) == 2
        assert "Range" not in sent[1]


def test_failed_overwrite_preserves_previous_output(provider, tmp_path):
    dst = tmp_path / "data.bin"
    dst.write_bytes(b"previous valid output")
    fetch = core.Fetch(provider.url + "/broken")
    with fetch.session, pytest.raises(core.FetchRetryExhausted):
        fetch.fetch_file(
            dst, overwrite=True, tries=1, timeout=3, read_timeout=3, verbose=False
        )
    assert dst.read_bytes() == b"previous valid output"
    assert len(provider.seen("/broken")) == 1
    assert not (tmp_path / "data.bin.part.decoded").exists()


def test_generic_module_retry_and_reuse(provider, tmp_path):
    provider.failures["/blob"] = 1
    mod = HttpDataset(url=provider.url + "/blob", outdir=tmp_path)
    [(owner, entry)] = core.run_fetchez([mod], discover=True, threads=1, tries=2)
    assert owner is mod
    assert entry["status"] == 0
    assert Path(entry["dst_fn"]).read_bytes() == provider.payload
    assert len(provider.seen("/blob")) == 2
    again = HttpDataset(url=provider.url + "/blob", outdir=tmp_path)
    core.run_fetchez([again], discover=True, threads=1, tries=1)
    assert len(provider.seen("/blob")) == 2


def test_concurrent_downloads_to_same_destination(provider, tmp_path):
    dst = tmp_path / "shared.bin"
    barrier = threading.Barrier(2, timeout=5)

    def acquire():
        fetch = core.Fetch(provider.url + "/blob")
        with fetch.session:
            barrier.wait()
            return fetch.fetch_file(
                dst, tries=1, timeout=3, read_timeout=3, verbose=False
            )

    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(acquire) for _ in range(2)]
        assert [job.result(timeout=10) for job in jobs] == [0, 0]
    assert dst.read_bytes() == provider.payload
    assert len(provider.seen("/blob")) == 1
    assert not (tmp_path / "shared.bin.part").exists()


def test_base_module_propagates_cancellation(provider, tmp_path):
    mod = HttpDataset(url=provider.url + "/blob", outdir=tmp_path, use_cache=False)
    mod.run()
    mod.context = core.FetchContext()
    mod.context.cancel()
    entry = mod.results[0]
    with pytest.raises(core.FetchCancelled):
        mod.fetch_entry(entry, retries=1, verbose=False)
    assert not Path(entry["dst_fn"]).exists()
    assert not provider.seen("/blob")


def test_stale_partial_file_restarts_after_416(provider, tmp_path):
    dst = tmp_path / "data.bin"
    part = tmp_path / "data.bin.part"
    part.write_bytes(provider.payload + b"stale bytes")
    fetch = core.Fetch(provider.url + "/blob")
    with fetch.session:
        assert (
            fetch.fetch_file(dst, tries=1, timeout=3, read_timeout=3, verbose=False)
            == 0
        )
    assert dst.read_bytes() == provider.payload
    assert not part.exists()
    sent = provider.seen("/blob")
    assert len(sent) == 2
    assert sent[0]["Range"] == f"bytes={len(provider.payload) + len(b'stale bytes')}-"
    assert "Range" not in sent[1]
