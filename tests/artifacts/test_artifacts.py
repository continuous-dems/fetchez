# tests/artifacts/test_artifacts

import json
import multiprocessing
import shutil

import pytest

from fetchez.artifacts import (
    ArtifactBuildCancelled,
    ArtifactCache,
    ArtifactCatalog,
    ArtifactIntegrityError,
    ArtifactReceipt,
    ArtifactWorkspace,
)


def _build(cache, key="test:key", value=b"abcd", **kwargs):
    with cache.build(key, **kwargs) as build:
        if build.hit:
            return build.bundle
        (build.path / "state.bin").write_bytes(value)
        (build.path / "lineage.json").write_text("{}")
        return build.commit(
            primary="state.bin",
            companions={"lineage.json": "lineage"},
            artifact_id="artifact:a",
        )


def test_catalog(tmp_path):
    catalog = ArtifactCatalog()
    p = tmp_path / "a"
    p.touch()
    a = catalog.publish("state", p, owner="hook", metadata={"id": 1})
    assert catalog.add("state", p, owner="hook", metadata={"id": 2}) is a
    with pytest.raises(ValueError):
        catalog.publish("state", p, owner="hook", metadata={"id": 2}, conflict="error")
    b = catalog.publish(
        "state", p, owner="hook", metadata={"id": 2}, conflict="replace"
    )
    assert catalog.get("state", metadata={"id": 2}) is b
    assert not catalog.discard(a)
    catalog.publish("state", p, owner="other")
    with pytest.raises(ValueError):
        catalog.get("state")
    assert catalog.discard(b) and p.exists()
    assert catalog.names() == ("state",)
    catalog.clear()
    assert not catalog.find()


def test_cache_hit_and_catalog(tmp_path):
    cache = ArtifactCache(tmp_path)
    assert cache.get("test:key") is None
    first = _build(cache)
    second = _build(cache, value=b"ignored")
    assert first == second
    assert second.path.read_bytes() == b"abcd"
    catalog = ArtifactCatalog()
    record = second.publish(catalog, "state", owner="producer")
    assert record.metadata["receipt_id"] == first.receipt.receipt_id
    assert catalog.get("state") == record


def test_refresh_preserves_old_reader(tmp_path):
    cache = ArtifactCache(tmp_path)
    a = _build(cache)
    b = _build(cache, value=b"efgh", refresh=True)
    assert a.root != b.root
    assert a.path.read_bytes() == b"abcd"
    assert cache.get("test:key").path.read_bytes() == b"efgh"


def test_failure_and_no_implicit_commit(tmp_path):
    cache = ArtifactCache(tmp_path)
    a = _build(cache)
    with pytest.raises(RuntimeError):
        with cache.build("test:key", refresh=True) as work:
            (work.path / "data").touch()
            raise RuntimeError("failed")
    assert cache.get("test:key") == a
    with cache.build("new") as work:
        path = work.path
        (path / "data").touch()
    assert not path.exists() and cache.get("new") is None
    with pytest.raises(RuntimeError):
        work.commit(primary="data")


def test_integrity_and_repair(tmp_path):
    cache = ArtifactCache(tmp_path)
    a = _build(cache)
    a.path.write_bytes(b"xxxx")
    with pytest.raises(ArtifactIntegrityError):
        cache.get("test:key")
    with pytest.raises(ArtifactIntegrityError):
        _build(cache)
    assert _build(cache, repair=True).path.read_bytes() == b"abcd"


def test_missing_companion(tmp_path):
    cache = ArtifactCache(tmp_path)
    a = _build(cache)
    (a.root / "lineage.json").unlink()
    with pytest.raises(ArtifactIntegrityError):
        cache.get("test:key")


def test_portable_receipt(tmp_path):
    cache = ArtifactCache(tmp_path / "cache")
    a = _build(cache)
    dest = tmp_path / "moved"
    shutil.copytree(a.root, dest)
    receipt = ArtifactReceipt.load(dest)
    receipt.verify(dest)
    assert receipt.receipt_id == a.receipt.receipt_id


@pytest.mark.parametrize(
    "path", ["../a", "/a", "a/../b", "C:/x", "a\\b", "receipt.json"]
)
def test_bad_paths(tmp_path, path):
    with pytest.raises(ArtifactIntegrityError):
        ArtifactReceipt.create(tmp_path, cache_key="key", primary=path)


def test_symlink(tmp_path):
    cache = ArtifactCache(tmp_path / "cache")
    external = tmp_path / "external"
    external.touch()
    with cache.build("key") as build:
        try:
            (build.path / "data").symlink_to(external)
        except OSError:
            pytest.skip("symlink unavailable")
        with pytest.raises(ArtifactIntegrityError):
            build.commit(primary="data")
    assert external.exists()


def test_undeclared_files(tmp_path):
    cache = ArtifactCache(tmp_path)
    with cache.build("key") as build:
        (build.path / "data").touch()
        (build.path / "extra").touch()
        with pytest.raises(ArtifactIntegrityError):
            build.commit(primary="data")
    assert cache.get("key") is None


def test_validator_and_cancel(tmp_path):
    cache = ArtifactCache(tmp_path)
    a = _build(cache)
    with pytest.raises(ArtifactIntegrityError):
        _build(cache, refresh=True, validator=lambda b: False)
    cancelled = False
    with cache.build("test:key", refresh=True, cancelled=lambda: cancelled) as build:
        (build.path / "data").touch()
        cancelled = True
        with pytest.raises(ArtifactBuildCancelled):
            build.commit(primary="data")
    assert cache.get("test:key") == a


def test_pointer_failure(tmp_path, monkeypatch):
    import fetchez.artifacts as artifacts

    cache = ArtifactCache(tmp_path)
    a = _build(cache)
    original = artifacts._write_json

    def fail(path, data):
        if path.name == "current.json":
            raise OSError("simulated pointer publication failure")
        return original(path, data)

    monkeypatch.setattr(artifacts, "_write_json", fail)
    with pytest.raises(OSError):
        _build(cache, refresh=True)
    assert cache.get("test:key") == a


def test_workspace(tmp_path):
    borrowed = tmp_path / "borrowed"
    borrowed.touch()
    with ArtifactWorkspace(tmp_path) as work:
        path = work.path
        (path / "owned").touch()
    assert not path.exists() and borrowed.exists()


def _worker(root, queue):
    cache = ArtifactCache(root)
    with cache.build("shared") as work:
        hit = work.hit
        if not hit:
            (work.path / "data").write_bytes(b"shared")
            work.commit(primary="data")
        queue.put((hit, str(work.bundle.path)))


def test_concurrent_build(tmp_path):
    ctx = multiprocessing.get_context("spawn")
    queue = ctx.Queue()
    workers = [ctx.Process(target=_worker, args=(tmp_path, queue)) for _ in range(3)]
    for p in workers:
        p.start()
    try:
        results = [queue.get(timeout=20) for _ in workers]
        for p in workers:
            p.join(10)
            assert p.exitcode == 0
        assert sum(not hit for hit, _ in results) == 1
        assert len({path for _, path in results}) == 1
    finally:
        for p in workers:
            if p.is_alive():
                p.terminate()
                p.join()
        queue.close()


def test_receipt_pointer_binding(tmp_path):
    cache = ArtifactCache(tmp_path)
    a = _build(cache)
    p = a.root / "receipt.json"
    data = json.loads(p.read_text())
    data["metadata"]["changed"] = True
    p.write_text(json.dumps(data))
    with pytest.raises(ArtifactIntegrityError):
        cache.get("test:key")


def test_hardlink_rejected(tmp_path):
    import os

    borrowed = tmp_path / "borrowed"
    borrowed.write_bytes(b"borrowed")
    cache = ArtifactCache(tmp_path / "cache")
    with cache.build("key") as build:
        try:
            os.link(borrowed, build.path / "data")
        except OSError:
            pytest.skip("hardlink unavailable")
        with pytest.raises(ArtifactIntegrityError):
            build.commit(primary="data")
    assert borrowed.read_bytes() == b"borrowed"


def _crash_worker(root):
    import os

    with ArtifactCache(root).build("test:key", refresh=True) as work:
        (work.path / "data").write_bytes(b"partial")
        os._exit(17)


def test_process_interruption(tmp_path):
    cache = ArtifactCache(tmp_path)
    previous = _build(cache)
    ctx = multiprocessing.get_context("spawn")
    p = ctx.Process(target=_crash_worker, args=(tmp_path,))
    p.start()
    p.join(20)
    if p.is_alive():
        p.terminate()
        p.join()
        pytest.fail("crash worker did not exit")
    assert p.exitcode == 17
    assert cache.get("test:key") == previous
    assert _build(cache, refresh=True).root != previous.root
