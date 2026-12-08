"""Regression tests for recipe preparation and schema enforcement.

Registry discovery and runtime component construction are isolated; the real
Recipe preparation, schema initialization, evaluation and compilation run.
"""

import copy
import logging
from unittest.mock import Mock
from pathlib import Path

import pytest

from fetchez import recipe as recipe_module
from fetchez.recipe import Recipe, RecipeContext
from fetchez.recipes.schemas.base import BaseSchema
from fetchez.spatial import Region


class RejectingSchema(BaseSchema):
    name = "test-rejecting"

    def validate(self, config):
        self.errors.append(self.name + " finding")


class AdvisorySchema(RejectingSchema):
    name = "test-advisory"
    default_strict = False


class EmptyFailureSchema(BaseSchema):
    name = "test-empty-failure"

    def run(self, config):
        return False, []


class RecordingSchema(BaseSchema):
    name = "test-recording"

    def validate(self, config):
        self.seen.append(copy.deepcopy(config))


class CrashingSchema(BaseSchema):
    name = "test-crashing"
    default_strict = False

    def validate(self, config):
        raise RuntimeError("schema implementation failed")


class RegionModifier:
    def apply(self, config):
        config["region"] = [-121, -120, 34, 35]
        config["global_hooks"].append(
            {
                "name": "inserted-hook",
                "args": {"output": "%tile_dir%/result.tif"},
            }
        )
        return config


@pytest.fixture
def isolated_recipe(monkeypatch, tmp_path):
    """Avoid plugin discovery, but retain real compiler and schema logic."""
    for registry in (
        recipe_module.ModuleRegistry,
        recipe_module.BundleRegistry,
        recipe_module.ModifierRegistry,
        recipe_module.SchemaRegistry,
        recipe_module.HookRegistry,
        recipe_module.PresetRegistry,
    ):
        monkeypatch.setattr(registry, "load_all", staticmethod(lambda: None))

    schemas = {
        cls.name: cls
        for cls in (
            RejectingSchema,
            AdvisorySchema,
            EmptyFailureSchema,
            RecordingSchema,
            CrashingSchema,
        )
    }
    monkeypatch.setattr(RecordingSchema, "seen", [], raising=False)
    monkeypatch.setattr(
        recipe_module.SchemaRegistry, "get_class", staticmethod(schemas.get)
    )
    monkeypatch.setattr(
        recipe_module.ModifierRegistry,
        "get_class",
        staticmethod({"test-modifier": RegionModifier}.get),
    )

    # Registry expansion is deliberately an identity operation, but retain
    # the real recipe expansion calls so duplicate passes are observable.
    monkeypatch.setattr(
        recipe_module.BundleRegistry,
        "expand_modules",
        staticmethod(lambda definitions, **kw: list(definitions)),
    )
    monkeypatch.setattr(
        recipe_module.PresetRegistry,
        "expand_hooks",
        staticmethod(lambda definitions, **kw: list(definitions)),
    )
    monkeypatch.setattr(
        Recipe, "_normalize_local_sources", lambda self, definitions: definitions
    )
    monkeypatch.setattr(Recipe, "_init_hooks", lambda self, defs, **kw: [])
    monkeypatch.setattr(Recipe, "_init_modules", lambda self, defs, **kw: [])
    monkeypatch.setattr(
        recipe_module,
        "run_fetchez",
        Mock(
            side_effect=AssertionError(
                "Compilation/validation must not execute the pipeline"
            )
        ),
    )

    def make(*, schemas=(), **config):
        return Recipe(
            {"modules": [], "global_hooks": [], "schemas": list(schemas), **config},
            base_dir=tmp_path,
        )

    return make


@pytest.fixture
def context(tmp_path):
    return RecipeContext(
        region=Region.from_list([-120, -119, 33, 34]),
        name="demo",
        batch_name="tile_001",
        outdir=tmp_path,
        tile_dir=tmp_path / "tile_001",
    )


def declaration(cls, **args):
    return {"name": cls.name, "args": args}


def test_compile_prepares_config_once(isolated_recipe, context, monkeypatch):
    recipe = isolated_recipe()
    # Spying on prepare_config alone would miss the duplicated inline block.
    for name in (
        "prepare_config",
        "_expand_modules",
        "_expand_hooks",
        "_apply_execution_options",
        "_check_integrity",
    ):
        monkeypatch.setattr(recipe, name, Mock(wraps=getattr(recipe, name)))
    recipe.compile(context)
    for name in (
        "prepare_config",
        "_expand_modules",
        "_expand_hooks",
        "_apply_execution_options",
        "_check_integrity",
    ):
        assert getattr(recipe, name).call_count == 1, name


def test_compile_preserves_modified_region(isolated_recipe, context, monkeypatch):
    recipe = isolated_recipe(modifiers=[{"name": "test-modifier"}])
    init = Mock(return_value=[])
    monkeypatch.setattr(recipe, "_init_modules", init)
    plan = recipe.compile(context)
    expected = [-121, -120, 34, 35]
    assert plan.config["region"] == expected
    assert plan.region.to_list() == expected
    assert init.call_args.kwargs["target_region"].to_list() == expected
    assert context.region.to_list() == [-120, -119, 33, 34]


def test_compile_and_validate_use_same_config(isolated_recipe, context):
    recipe = isolated_recipe(
        schemas=[declaration(RecordingSchema)],
        modifiers=[{"name": "test-modifier"}],
    )
    original = copy.deepcopy(recipe.config)
    prepared = recipe.prepare_config(context)
    findings = recipe.evaluate_schemas(prepared)
    plan = recipe.compile(context)

    assert findings[0]["valid"] is True
    assert RecordingSchema.seen == [prepared, prepared]
    assert plan.config == prepared
    assert recipe.config == original

    (hook,) = prepared["global_hooks"]
    assert hook["name"] == "inserted-hook"
    assert Path(hook["args"]["output"]) == context.tile_dir / "result.tif"

    assert "modifiers" not in prepared


@pytest.mark.parametrize(
    "cls,args,blocking",
    [
        (RejectingSchema, {}, True),
        (AdvisorySchema, {}, False),
        (AdvisorySchema, {"strict": True}, True),
        (RejectingSchema, {"strict": False}, False),
        (RejectingSchema, {"strict": None}, True),
        (AdvisorySchema, {"strict": None}, False),
        (RejectingSchema, {"strict": "false"}, False),
        (AdvisorySchema, {"strict": "true"}, True),
    ],
)
def test_schema_strictness(isolated_recipe, context, caplog, cls, args, blocking):
    recipe = isolated_recipe(schemas=[declaration(cls, **args)])
    (result,) = recipe.evaluate_schemas(recipe.prepare_config(context))
    assert result == {
        "name": cls.name,
        "valid": False,
        "strict": blocking,
        "messages": [cls.name + " finding"],
    }
    with caplog.at_level(logging.WARNING, logger=recipe_module.__name__):
        if blocking:
            with pytest.raises(ValueError, match=cls.name + " finding"):
                recipe.compile(context)
        else:
            assert recipe.compile(context).config
            assert f"[{cls.name}] {cls.name} finding" in caplog.messages


def test_mixed_schemas_only_strict_findings_block(isolated_recipe, context, caplog):
    recipe = isolated_recipe(
        schemas=[declaration(AdvisorySchema), declaration(RejectingSchema)]
    )
    with pytest.raises(ValueError, match="test-rejecting finding") as exc:
        recipe.compile(context)
    assert "test-advisory finding" not in str(exc.value)
    assert "[test-advisory] test-advisory finding" in caplog.messages


def test_schema_failure_without_messages(isolated_recipe, context):
    recipe = isolated_recipe(schemas=[declaration(EmptyFailureSchema)])
    with pytest.raises(ValueError, match="Validation failed"):
        recipe.compile(context)


def test_extra_schema_preserves_declared_args(isolated_recipe, context):
    recipe = isolated_recipe(schemas=[declaration(RejectingSchema, strict=False)])
    prepared = recipe.prepare_config(context)
    original = copy.deepcopy(prepared)
    results = recipe.evaluate_schemas(
        prepared,
        extra_schemas=[
            declaration(RejectingSchema, strict=True),
            AdvisorySchema.name,
            AdvisorySchema.name,
        ],
    )
    assert [(r["name"], r["strict"]) for r in results] == [
        (RejectingSchema.name, False),
        (AdvisorySchema.name, False),
    ]
    assert prepared == original
    forced = recipe.evaluate_schemas(prepared, strict=True)
    assert forced[0]["strict"] is True
    assert recipe.evaluate_schemas(prepared)[0]["strict"] is False


def test_advisory_schema_exception_is_not_suppressed(isolated_recipe, context):
    recipe = isolated_recipe(schemas=[declaration(CrashingSchema)])
    with pytest.raises(RuntimeError, match="schema implementation failed"):
        recipe.compile(context)


def test_schema_findings_reset_and_are_independent():
    class ConditionalSchema(BaseSchema):
        def validate(self, config):
            if config.get("reject"):
                self.errors.append("rejected")

    schema = ConditionalSchema()
    valid, messages = schema.run({"reject": True})
    assert valid is False
    assert messages == ["rejected"]
    assert messages is not schema.errors
    assert schema.run({"reject": False}) == (True, [])
    assert messages == ["rejected"]


def test_cli_strict_with_real_advisory_schema(isolated_recipe, monkeypatch):
    from click.testing import CliRunner
    from fetchez.cli import recipes as recipes_module

    recipe = isolated_recipe(schemas=[declaration(AdvisorySchema)])
    monkeypatch.setattr(
        recipes_module, "load_recipe_config", lambda name: recipe.config
    )
    monkeypatch.setattr(recipes_module.Recipe, "from_dict", lambda config: recipe)
    runner = CliRunner()
    advisory = runner.invoke(recipes_module.recipes_group, ["validate", "demo"])
    assert advisory.exit_code == 0, (advisory.output, advisory.exception)
    assert "WARN  test-advisory" in advisory.output
    strict = runner.invoke(
        recipes_module.recipes_group, ["validate", "demo", "--strict"]
    )
    assert strict.exit_code != 0
    assert "FAIL  test-advisory" in strict.output
