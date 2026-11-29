"""Offline contracts for generic YAML overrides and registry reference resolution."""

from copy import deepcopy

import pytest

from fetchez.registry import (
    BundleRegistry,
    PresetRegistry,
    YamlRegistry,
    apply_overrides,
)


def test_deep_merge_and_ordinary_list_replacement_without_mutation():
    original = {
        "metadata": {"title": "a", "settings": {"keep": 1, "change": 2}},
        "tags": ["original", "values"],
    }
    overrides = {"metadata": {"settings": {"change": 3}}, "tags": ["new"]}
    result = apply_overrides(original, overrides)
    assert result == {
        "metadata": {"title": "a", "settings": {"keep": 1, "change": 3}},
        "tags": ["new"],
    }
    assert original["metadata"]["settings"]["change"] == 2
    assert original["tags"] == ["original", "values"]
    assert overrides["tags"] == ["new"]


def test_target_hook_ids_and_nested_module_hooks():
    original = {
        "modules": [
            {
                "id": "a",
                "module": "source",
                "args": {"keep": 1},
                "hooks": [
                    {"id": "left", "name": "filter", "args": {"keep": 2, "change": 3}},
                    {"id": "right", "name": "filter", "args": {"change": 4}},
                ],
            },
            {
                "id": "b",
                "module": "source",
                "hooks": [
                    {"id": "left", "name": "filter", "args": {"change": 5}},
                ],
            },
        ]
    }
    result = apply_overrides(
        original,
        {"modules": [{"id": "a", "hooks": [{"id": "right", "args": {"change": 9}}]}]},
    )
    assert result["modules"][0]["hooks"][1]["args"]["change"] == 9
    assert result["modules"][0]["hooks"][0]["args"]["change"] == 3
    assert result["modules"][1]["hooks"][0]["args"]["change"] == 5
    assert original["modules"][0]["hooks"][1]["args"]["change"] == 4


@pytest.mark.parametrize(
    "patch,pattern",
    [
        ({"hooks": [{"name": "filter", "args": {"v": 1}}]}, "ambiguous"),
        ({"hooks": [{"id": "missing", "args": {"v": 1}}]}, "no component matches"),
        (
            {"hooks": [{"id": "first", "name": "other", "args": {"v": 1}}]},
            "does not match",
        ),
        ({"hooks": [{"id": "first"}, {"id": "first"}]}, "duplicate override selector"),
    ],
)
def test_strict_component_targeting(patch, pattern):
    definition = {
        "hooks": [
            {"name": "filter", "id": "first", "args": {"v": 0}},
            {"name": "filter", "id": "second", "args": {"v": 0}},
        ]
    }
    with pytest.raises(ValueError, match=pattern):
        apply_overrides(definition, patch)


def test_missing_component_collection_fails():
    with pytest.raises(ValueError, match="does not exist"):
        apply_overrides({"name": "empty"}, {"hooks": [{"id": "x"}]})


def test_names_work_when_unique_and_preserve_order():
    original = {"hooks": [{"name": "a"}, {"name": "b", "args": {"x": 1}}]}
    result = apply_overrides(original, {"hooks": [{"name": "b", "args": {"y": 2}}]})
    assert result["hooks"] == [{"name": "a"}, {"name": "b", "args": {"x": 1, "y": 2}}]


def test_runtime_objects_not_deepcopied():
    sentinel = object()
    original = {"obj": sentinel, "args": {"v": 1}}
    result = apply_overrides(original, {"args": {"v": 2}})
    assert result["obj"] is sentinel


def test_yamlregistry_resolve_is_copy_and_preserves_registry(monkeypatch):
    class LocalRegistry(YamlRegistry):
        pass

    entry = {
        "name": "demo",
        "hooks": [{"id": "warp", "name": "warp", "args": {"res": "3s"}}],
    }
    monkeypatch.setattr(LocalRegistry, "load_all", classmethod(lambda cls: None))
    monkeypatch.setattr(
        LocalRegistry,
        "get_yaml",
        classmethod(lambda cls, name: deepcopy(entry) if name == "demo" else None),
    )
    result = LocalRegistry.resolve(
        "demo", overrides={"hooks": [{"id": "warp", "args": {"res": "1s"}}]}
    )
    assert result["hooks"][0]["args"]["res"] == "1s"
    assert entry["hooks"][0]["args"]["res"] == "3s"
    with pytest.raises(ValueError, match="Unknown"):
        LocalRegistry.resolve("missing")


def test_preset_legacy_and_strict_overrides_reach_nested_hooks(monkeypatch):
    presets = {
        "base": {
            "hooks": [
                {"id": "first", "name": "filter", "args": {"match": "A", "keep": True}},
                {"id": "second", "name": "filter", "args": {"match": "B"}},
            ]
        },
        "outer": {"hooks": [{"preset": "base"}]},
    }
    monkeypatch.setattr(
        PresetRegistry,
        "get_yaml",
        classmethod(lambda cls, name: deepcopy(presets.get(name))),
    )
    result = PresetRegistry._expand_hooks(
        [
            {
                "preset": "outer",
                "overrides": {"hooks": [{"id": "second", "args": {"match": "C"}}]},
            }
        ]
    )
    assert [h["args"]["match"] for h in result] == ["A", "C"]
    assert result[0]["args"]["keep"] is True
    legacy = PresetRegistry._expand_hooks(
        [{"preset": "outer", "args": {"filter": {"legacy": True}}}]
    )
    assert all(h["args"]["legacy"] for h in legacy)
    with pytest.raises(ValueError, match="ambiguous"):
        PresetRegistry._expand_hooks(
            [
                {
                    "preset": "outer",
                    "overrides": {"hooks": [{"name": "filter", "args": {"x": 1}}]},
                }
            ]
        )


def test_bundle_overrides_target_one_module_and_local_hook(monkeypatch):
    bundle = {
        "modules": [
            {
                "module": "source",
                "id": "a",
                "args": {"weight": 2},
                "hooks": [
                    {"name": "filter", "id": "left", "args": {"v": 1}},
                    {"name": "filter", "id": "right", "args": {"v": 2}},
                ],
            },
            {"module": "source", "id": "b", "args": {"weight": 3}},
        ]
    }
    monkeypatch.setattr(
        BundleRegistry,
        "get_yaml",
        classmethod(lambda cls, name: deepcopy(bundle) if name == "demo" else None),
    )
    monkeypatch.setattr(
        BundleRegistry,
        "get_module_signature",
        staticmethod(lambda definition: definition.get("id", definition.get("module"))),
    )
    monkeypatch.setattr(
        PresetRegistry, "expand_hooks", classmethod(lambda cls, hooks, **kw: hooks)
    )
    expanded = BundleRegistry._expand_modules(
        [
            {
                "bundle": "demo",
                "args": {"weight": 2},
                "overrides": {
                    "modules": [
                        {"id": "a", "hooks": [{"id": "right", "args": {"v": 8}}]}
                    ]
                },
            }
        ]
    )
    assert [m["id"] for m in expanded] == ["a", "b"]
    assert [m["args"]["weight"] for m in expanded] == [4.0, 6.0]
    assert expanded[0]["hooks"][1]["args"]["v"] == 8
    assert expanded[0]["hooks"][0]["args"]["v"] == 1
