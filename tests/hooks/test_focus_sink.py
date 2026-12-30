"""Regression tests for collection-level artifact selection."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from fetchez.hooks import focus
from fetchez.hooks.focus import FocusSink


@pytest.fixture
def runtime(monkeypatch):
    # Isolate ownership lookup and the catalog interface from runtime setup.
    monkeypatch.setattr(focus, "artifact_owner", lambda mod: mod.owner)
    mod = SimpleNamespace(owner="source")
    scratch = SimpleNamespace(owner="scratch")
    catalog = Mock()
    catalog.find.return_value = []
    context = SimpleNamespace(artifacts=catalog, scratch=scratch, plan=None)
    return mod, context


def make_hook(runtime, **kwargs):
    hook = FocusSink(**kwargs)
    hook.context = runtime[1]
    return hook


def entry(mod, **artifacts):
    return mod, {"dst_fn": "original.tif", "artifacts": artifacts}


def artifact(name, path, owner=None):
    return SimpleNamespace(name=name, path=path, owner=owner)


def catalog_items(runtime, **items):
    runtime[1].artifacts.find.side_effect = lambda name: items.get(name, [])


def test_target_wins_across_collection(runtime):
    mod, context = runtime
    entries = [entry(mod, multi_stack="base.tif"), entry(mod, river_bathy="river.tif")]
    hook = make_hook(
        runtime, target="river_bathy", fallback="multi_stack", required=True
    )
    result = hook.run(entries)
    assert [e["dst_fn"] for _, e in result] == ["river.tif"]
    context.artifacts.find.assert_called_once_with("river_bathy")


def test_fallback_preserves_actual_identity(runtime):
    mod, _ = runtime
    entries = [entry(mod, multi_stack="base.tif", other="other.tif")]
    hook = make_hook(
        runtime, target="river_bathy", fallback="multi_stack", required=True
    )
    [(owner, result)] = hook.run(entries)
    assert owner is mod
    assert result == {
        "url": "file://base.tif",
        "dst_fn": "base.tif",
        "status": 0,
        "data_type": "multi_stack_artifact",
        "artifacts": entries[0][1]["artifacts"],
    }
    assert hook.target == "river_bathy"
    assert (
        hook.run([entry(mod, river_bathy="river.tif")])[0][1]["dst_fn"] == "river.tif"
    )
    assert entries[0][1]["dst_fn"] == "original.tif"


def test_catalog_target_beats_entry_fallback(runtime):
    mod, context = runtime
    catalog_items(runtime, river_bathy=[artifact("river_bathy", "river.tif", "source")])
    hook = make_hook(runtime, target="river_bathy", fallback="multi_stack")
    [(owner, result)] = hook.run([entry(mod, multi_stack="base.tif")])
    assert owner is mod
    assert result["dst_fn"] == "river.tif"
    assert result["artifact_name"] == "river_bathy"
    context.artifacts.find.assert_called_once_with("river_bathy")


def test_catalog_fallback_with_empty_entries_and_plan_owner(runtime):
    mod, context = runtime
    context.plan = SimpleNamespace(modules_by_id={"source": mod})
    catalog_items(runtime, multi_stack=[artifact("multi_stack", "base.tif", "source")])
    hook = make_hook(
        runtime, target="river_bathy", fallback="multi_stack", required=True
    )
    [(owner, result)] = hook.run([])
    assert owner is mod
    assert result["artifact_owner"] == "source"
    assert result["artifact_name"] == "multi_stack"
    assert result["data_type"] == "multi_stack_artifact"
    assert result["artifacts"] == {"multi_stack": "base.tif"}


def test_catalog_fallback_uses_scratch(runtime):
    _, context = runtime
    catalog_items(runtime, multi_stack=[artifact("multi_stack", "base.tif")])
    hook = make_hook(runtime, target="river_bathy", fallback="multi_stack")
    assert hook.run([])[0][0] is context.scratch


def test_unresolvable_target_uses_fallback(runtime):
    mod, context = runtime
    context.scratch = None
    catalog_items(
        runtime, river_bathy=[artifact("river_bathy", "river.tif", "unknown")]
    )
    hook = make_hook(
        runtime, target="river_bathy", fallback="multi_stack", required=True
    )
    assert hook.run([entry(mod, multi_stack="base.tif")])[0][1]["dst_fn"] == "base.tif"


def test_fallback_deduplicates_paths(runtime):
    mod, _ = runtime
    catalog_items(
        runtime,
        multi_stack=[
            artifact("multi_stack", "a.tif", "source"),
            artifact("multi_stack", "b.tif", "source"),
        ],
    )
    hook = make_hook(runtime, target="missing", fallback="multi_stack")
    result = hook.run(
        [entry(mod, multi_stack=["a.tif", "a.tif"]), entry(mod, multi_stack="a.tif")]
    )
    assert [e["dst_fn"] for _, e in result] == ["a.tif", "b.tif"]


@pytest.mark.parametrize("required", [False, "false", "0", 0])
def test_missing_optional_returns_original(runtime, required):
    entries = [entry(runtime[0])]
    hook = make_hook(
        runtime, target="missing", fallback="also_missing", required=required
    )
    assert hook.run(entries) is entries


@pytest.mark.parametrize("required", [True, "true", "1", "yes", 1])
@pytest.mark.parametrize("fallback", [None, "also_missing"])
def test_missing_required_raises(runtime, required, fallback):
    hook = make_hook(runtime, target="missing", fallback=fallback, required=required)
    with pytest.raises(RuntimeError, match="target 'missing'") as exc:
        hook.run([entry(runtime[0])])
    if fallback:
        assert "fallback 'also_missing'" in str(exc.value)


def test_default_missing_is_passthrough(runtime):
    entries = [entry(runtime[0])]
    assert make_hook(runtime, target="missing").run(entries) is entries
    assert make_hook(runtime).run(entries) is entries


def test_required_without_target_raises(runtime):
    with pytest.raises(ValueError, match="no target specified"):
        make_hook(runtime, required=True).run([])


def test_same_fallback_not_resolved_twice(runtime):
    _, context = runtime
    hook = make_hook(runtime, target="missing", fallback="missing")
    assert hook.run([]) == []
    context.artifacts.find.assert_called_once_with("missing")


def test_resolution_error_not_swallowed(runtime):
    _, context = runtime
    context.artifacts.find.side_effect = OSError("catalog failure")
    hook = make_hook(runtime, target="missing", fallback="other")
    with pytest.raises(OSError, match="catalog failure"):
        hook.run([])
    context.artifacts.find.assert_called_once_with("missing")
