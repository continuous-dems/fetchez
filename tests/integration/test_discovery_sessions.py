"""Discovery snapshots, worker-local sessions and acquisition lifecycle."""

import threading
from pathlib import Path

import pytest
import requests

from fetchez import core
from fetchez.modules.base import FetchModule

pytestmark = pytest.mark.integration


class CatalogModule(FetchModule):
    """A minimal REST catalog exercising the real base class cache."""

    name = "integration_catalog"

    def __init__(self, url, **kwargs):
        super().__init__(**kwargs)
        self.url = url

    def run(self):
        self.results = []
        fetch = self.make_fetch(self.url + "/catalog")
        with fetch.session:
            with fetch.fetch_req(tries=1, timeout=3, read_timeout=3) as response:
                items = response.json()
        for item in items:
            self.add_entry_to_results(
                self.url + "/blob", item + ".bin", "binary", metadata={"item": item}
            )
        return self


class GatedCatalog(CatalogModule):
    name = "integration_gated_catalog"

    def run(self):
        super().run()
        for entry in self.results:
            entry["url"] = self.url + "/data/" + entry["metadata"]["item"]
        return self

    def fetch_entry(
        self, entry, check_size=True, retries=core.DEFAULT_TRIES, verbose=True
    ):
        item = entry["metadata"]["item"]
        dst = Path(entry["dst_fn"])
        if not self.overwrite and dst.is_file() and dst.stat().st_size:
            entry["status"] = 0
            return 0
        with requests.Session() as session:
            with self.make_fetch(self.url + "/gate/" + item, session=session) as gate:
                with gate.fetch_req(
                    tries=retries, timeout=3, read_timeout=3
                ) as response:
                    assert response.content == b"ok"
            # Force overlap in the two-worker test without timing assumptions.
            self.barrier.wait(timeout=5)
            with self.make_fetch(entry["url"], session=session) as fetch:
                entry["status"] = fetch.fetch_file(
                    entry["dst_fn"],
                    overwrite=self.overwrite,
                    check_size=check_size,
                    tries=retries,
                    timeout=3,
                    read_timeout=3,
                    verbose=verbose,
                )
        return entry["status"]


def test_snapshot_refresh_and_failed_refresh(provider, tmp_path):
    def module(**kwargs):
        return CatalogModule(provider.url, outdir=tmp_path, **kwargs)

    first = module()
    first.run()
    assert [e["metadata"]["item"] for e in first.results] == ["a", "b"]
    [snapshot] = (Path(first._outdir) / ".fetchez_cache").glob("*.json")
    original = snapshot.read_bytes()
    provider.catalog = ["c"]
    reused = module()
    reused.run()
    assert reused.results == first.results
    assert len(provider.seen("/catalog")) == 1
    assert (
        module(refresh=True, overwrite=True, use_cache=False).module_id()
        == first.module_id()
    )
    # A failed refresh must leave the existing snapshot available.
    provider.catalog_status = 503
    with pytest.raises(core.FetchRetryExhausted):
        module(refresh=True).run()
    assert snapshot.read_bytes() == original
    provider.catalog_status = 200
    refreshed = module(refresh=True)
    refreshed.run()
    assert [e["metadata"]["item"] for e in refreshed.results] == ["c"]
    assert snapshot.read_bytes() != original
    assert len(list(snapshot.parent.glob("*.json"))) == 1
    provider.catalog = ["d"]
    uncached = module(use_cache=False, refresh=True)
    uncached.run()
    assert uncached.results[0]["metadata"]["item"] == "d"
    final = module()
    final.run()
    assert final.results[0]["metadata"]["item"] == "c"
    assert len(provider.seen("/catalog")) == 4


def test_empty_snapshot_is_valid(provider, tmp_path):
    provider.catalog = []
    first = CatalogModule(provider.url, outdir=tmp_path)
    first.run()
    provider.catalog = ["a"]
    second = CatalogModule(provider.url, outdir=tmp_path)
    second.run()
    assert first.results == second.results == []
    assert len(provider.seen("/catalog")) == 1


def test_parallel_session_acquisition_from_cached_discovery(provider, tmp_path):
    """Requires #650: fresh cookies per worker, even when discovery is skipped."""

    def execute():
        mod = GatedCatalog(provider.url, outdir=tmp_path)
        mod.barrier = threading.Barrier(2)
        results = core.run_fetchez([mod], discover=True, threads=2, tries=1)
        assert len(results) == 2
        for owner, entry in results:
            assert owner is mod
            assert entry["status"] == 0
            assert Path(entry["dst_fn"]).read_bytes() == provider.payload
        assert mod.context is None
        return results

    first = execute()
    for _, entry in first:
        Path(entry["dst_fn"]).unlink()
    provider.catalog_status = 503  # Discovery must not happen on the second run.
    execute()
    assert len(provider.seen("/catalog")) == 1
    for item in ("a", "b"):
        assert len(provider.seen("/gate/" + item)) == 2
        assert [h["Cookie"] for h in provider.seen("/data/" + item)] == [
            f"gate={item}"
        ] * 2


def test_session_reused_across_remote_reads_and_resumed_download(provider, tmp_path):
    """Requires #650: combine Fetch, HttpFile, and a resumed file transfer."""
    dst = tmp_path / "data.bin"
    (tmp_path / "data.bin.part").write_bytes(provider.payload[:8192])
    with requests.Session() as session:
        session.headers["X-Integration"] = "shared"
        before = dict(session.headers)
        with core.Fetch(provider.url + "/gate/a", session=session) as fetch:
            with fetch.fetch_req(tries=1, timeout=3, read_timeout=3) as response:
                assert response.content == b"ok"
        with core.HttpFile(
            provider.url + "/data/a",
            session=session,
            tries=1,
            timeout=3,
            read_timeout=3,
        ) as remote:
            remote.seek(1024)
            assert remote.read(30) == provider.payload[1024:1054]
        provider.failures["/data/a"] = 1
        with core.Fetch(provider.url + "/data/a", session=session) as fetch:
            assert (
                fetch.fetch_file(dst, tries=2, timeout=3, read_timeout=3, verbose=False)
                == 0
            )
        assert dict(session.headers) == before
    assert dst.read_bytes() == provider.payload
    sent = provider.seen("/data/a")
    assert [h["Range"] for h in sent] == [
        "bytes=0-0",
        "bytes=1024-1053",
        "bytes=8192-",
        "bytes=8192-",
    ]
    assert all(h["Cookie"] == "gate=a" and h["X-Integration"] == "shared" for h in sent)
