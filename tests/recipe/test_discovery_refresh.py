"""Persistent discovery snapshot and refresh contracts (no remote requests)."""

import json
import shutil
from pathlib import Path

import pytest

from fetchez.core import Fetch
from fetchez.modules.base import FetchModule
from fetchez.recipe import Recipe, RecipeContext


class SnapshotModule(FetchModule):
    name = "snapshot_test"
    response = ["old.bin"]
    calls = 0
    failure = None

    def run(self):
        type(self).calls += 1
        self.results = []
        if self.failure == "raise":
            raise RuntimeError("provider unavailable")
        if self.failure == "flag":
            self._discovery_failed = True
            return self
        for name in self.response:
            self.add_entry_to_results(f"https://example.invalid/{name}", name, "file")
        return self


@pytest.fixture(autouse=True)
def reset_provider(monkeypatch):
    monkeypatch.setattr(SnapshotModule, "response", ["old.bin"])
    monkeypatch.setattr(SnapshotModule, "calls", 0)
    monkeypatch.setattr(SnapshotModule, "failure", None)


def snapshot(module):
    return (
        Path(module._outdir)
        / ".fetchez_cache"
        / f"{module.name}_{module._generate_cache_key()}.json"
    )


def names(module):
    return [Path(entry["dst_fn"]).name for entry in module.results]


def test_refresh_replaces_snapshot(tmp_path, monkeypatch):
    original = SnapshotModule(outdir=tmp_path).run()
    monkeypatch.setattr(SnapshotModule, "response", ["new.bin"])
    assert names(SnapshotModule(outdir=tmp_path).run()) == ["old.bin"]
    fresh = SnapshotModule(outdir=tmp_path, refresh=True).run()
    assert fresh.module_id() == original.module_id()
    assert snapshot(fresh) == snapshot(original)
    assert names(fresh) == ["new.bin"]
    assert names(SnapshotModule(outdir=tmp_path).run()) == ["new.bin"]
    assert SnapshotModule.calls == 2


def test_refresh_on_cache_miss(tmp_path):
    module = SnapshotModule(outdir=tmp_path, refresh=True).run()
    assert snapshot(module).is_file()
    assert names(SnapshotModule(outdir=tmp_path).run()) == ["old.bin"]
    assert SnapshotModule.calls == 1


@pytest.mark.parametrize("failure", ["raise", "flag", "serialize"])
def test_failed_refresh_preserves_snapshot(tmp_path, monkeypatch, failure):
    module = SnapshotModule(outdir=tmp_path).run()
    path = snapshot(module)
    original = path.read_bytes()
    if failure == "serialize":
        import fetchez.modules.base as base

        def fail(entry):
            raise ValueError("cannot serialize")

        with monkeypatch.context() as patch:
            patch.setattr(base, "serialize_entry", fail)
            SnapshotModule(outdir=tmp_path, refresh=True).run()
    else:
        monkeypatch.setattr(SnapshotModule, "failure", failure)
        if failure == "raise":
            with pytest.raises(RuntimeError, match="provider unavailable"):
                SnapshotModule(outdir=tmp_path, refresh=True).run()
        else:
            SnapshotModule(outdir=tmp_path, refresh=True).run()
    assert path.read_bytes() == original
    assert names(SnapshotModule(outdir=tmp_path).run()) == ["old.bin"]


def test_empty_refresh_is_valid(tmp_path, monkeypatch):
    SnapshotModule(outdir=tmp_path).run()
    monkeypatch.setattr(SnapshotModule, "response", [])
    fresh = SnapshotModule(outdir=tmp_path, refresh=True).run()
    assert json.loads(snapshot(fresh).read_text()) == []
    assert SnapshotModule(outdir=tmp_path).run().results == []
    assert SnapshotModule.calls == 2


@pytest.mark.parametrize(
    "capability,use_cache", [(False, True), (True, False), (False, False)]
)
@pytest.mark.parametrize("refresh", [False, True])
def test_cache_opt_out(tmp_path, monkeypatch, capability, use_cache, refresh):
    old = SnapshotModule(outdir=tmp_path).run()
    path = snapshot(old)
    original = path.read_bytes()
    monkeypatch.setattr(SnapshotModule, "cache_discovery", capability)
    monkeypatch.setattr(SnapshotModule, "response", ["new.bin"])
    module = SnapshotModule(outdir=tmp_path, use_cache=use_cache, refresh=refresh).run()
    assert names(module) == ["new.bin"]
    assert path.read_bytes() == original
    uncached = SnapshotModule(
        outdir=tmp_path / "new", use_cache=use_cache, refresh=refresh
    ).run()
    assert not snapshot(uncached).exists()
    assert SnapshotModule.calls == 3


@pytest.mark.parametrize("use_cache", [True, False])
def test_recipe_refresh_preserves_cache_preference(use_cache):
    recipe = Recipe.from_dict(
        {"modules": [{"module": SnapshotModule, "args": {"use_cache": use_cache}}]}
    )
    module = recipe.compile(RecipeContext(refresh=True)).modules[0]
    assert module.refresh is True
    assert module.use_cache is use_cache
    assert module.overwrite is False


def test_refresh_and_relocation_reuse_acquired_data(tmp_path, monkeypatch):
    # Use the actual HTTP acquisition cache-hit path, not a fake downloader.
    def no_network(*args, **kwargs):
        pytest.fail("Unexpected remote acquisition")

    monkeypatch.setattr(Fetch, "_execute_request", no_network)
    old_root = tmp_path / "original"
    module = SnapshotModule(outdir=old_root).run()
    destination = Path(module.results[0]["dst_fn"])
    destination.write_bytes(b"archived source")
    refreshed = SnapshotModule(outdir=old_root, refresh=True).run()
    assert refreshed.fetch_entry(refreshed.results[0]) == 0
    assert destination.read_bytes() == b"archived source"
    new_root = tmp_path / "restored"
    shutil.copytree(old_root, new_root)
    shutil.rmtree(old_root)
    monkeypatch.setattr(SnapshotModule, "failure", "raise")
    restored = SnapshotModule(outdir=new_root).run()
    assert Path(restored.results[0]["dst_fn"]) == new_root / module.name / "old.bin"
    assert restored.fetch_entry(restored.results[0]) == 0
    assert Path(restored.results[0]["dst_fn"]).read_bytes() == b"archived source"
    assert SnapshotModule.calls == 2
