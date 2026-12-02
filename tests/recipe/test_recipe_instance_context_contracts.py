"""Offline Recipe/PipelinePlan compilation contracts for named occurrences."""

import pytest

from fetchez.modules.base import FetchModule
from fetchez.recipe import Recipe


class NamedModule(FetchModule):
    name = "contract-named-module"

    def __init__(self, **kwargs):
        super().__init__(use_cache=False, **kwargs)

    def run(self):
        return self


def test_compilation_keeps_instance_id_out_of_provider_cache_identity(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    plan = Recipe(
        {
            "modules": [
                {"module": NamedModule, "id": "bottom"},
                {"module": NamedModule, "id": "reference"},
            ]
        }
    ).compile()
    a, b = plan.modules
    assert a is not b
    assert a.instance_id == "bottom" and b.instance_id == "reference"
    assert a.module_id() == b.module_id()
    assert a._generate_cache_key() == b._generate_cache_key()
    assert plan.modules_by_id == {"bottom": a, "reference": b}
    assert "instance_id" not in a._init_kwargs
    assert "id" not in a._init_kwargs


def test_expanded_positions_generate_display_ids_without_changing_cache(
    tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    plan = Recipe(
        {
            "modules": [
                {"module": NamedModule},
                {"module": NamedModule, "id": "entry_1"},
                {"module": NamedModule},
            ]
        }
    ).compile()
    assert [m.instance_id for m in plan.modules] == ["entry_1_2", "entry_1", "entry_3"]
    assert len(plan.modules_by_id) == 3
    assert len({m.module_id() for m in plan.modules}) == 1


def test_duplicate_ids_from_post_expansion_definitions_fail():
    with pytest.raises(ValueError, match="Duplicate"):
        Recipe(
            {
                "modules": [
                    {"module": NamedModule, "id": "same"},
                    {"module": NamedModule, "id": "same"},
                ]
            }
        ).compile()


def test_preconfigured_python_instance_keeps_its_existing_label():
    instance = NamedModule()
    instance.instance_id = "from_python"
    plan = Recipe({"modules": [instance]}).compile()
    assert plan.modules[0] is instance
    assert plan.modules_by_id["from_python"] is instance


def test_explicit_recipe_id_overrides_preconfigured_python_label():
    instance = NamedModule()
    instance.instance_id = "from_python"
    plan = Recipe({"modules": [{"module": instance, "id": "yaml_override"}]}).compile()
    assert plan.modules_by_id["yaml_override"] is instance
    assert instance.instance_id == "yaml_override"


def test_python_instance_id_takes_precedence_over_generated_label():
    existing = NamedModule()
    existing.instance_id = "entry_2"

    plan = Recipe(
        {
            "modules": [
                existing,
                {"module": NamedModule},
            ]
        }
    ).compile()

    assert [m.instance_id for m in plan.modules] == [
        "entry_2",
        "entry_2_2",
    ]

    assert plan.modules_by_id["entry_2"] is existing
    assert plan.modules_by_id["entry_2_2"] is plan.modules[1]


# @pytest.mark.xfail(
#     strict=True,
#     reason="Current _module_entry_ids validates YAML ids but not pre-existing Python instance_id collisions",
# )
def test_duplicate_python_instance_ids_are_rejected():
    a, b = NamedModule(), NamedModule()
    a.instance_id = b.instance_id = "same"
    with pytest.raises(ValueError, match="Duplicate"):
        Recipe({"modules": [a, b]}).compile()
