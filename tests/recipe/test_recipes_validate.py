"""CLI regression tests."""

from click.testing import CliRunner
from fetchez.cli import recipes as recipes_module


class FakeRecipe:
    def __init__(self):
        self.config = {
            "project": {"name": "demo"},
            "region": None,
            "schemas": [{"name": "validate-outputs", "args": {"strict": False}}],
        }
        self.name = "demo"
        self.prepared = []

    def prepare_config(self, context):
        self.prepared.append(context)
        return dict(self.config)

    def evaluate_schemas(self, config, *, extra_schemas=(), strict=False):
        assert config == self.config
        assert self.prepared
        assert tuple(extra_schemas) == ("globato-dem",)
        return [
            {
                "name": "validate-outputs",
                "valid": False,
                "strict": bool(strict),
                "messages": ["intentional overwrite"],
            },
            {"name": "globato-dem", "valid": True, "strict": True, "messages": []},
        ]


def test_validate_advisory_and_strict(monkeypatch):
    instance = FakeRecipe()
    monkeypatch.setattr(
        recipes_module, "load_recipe_config", lambda name: instance.config
    )
    monkeypatch.setattr(recipes_module.Recipe, "from_dict", lambda config: instance)

    args = ["validate", "demo", "--schema", "globato-dem"]
    runner = CliRunner()
    advisory = runner.invoke(recipes_module.recipes_group, args)
    assert advisory.exit_code == 0, advisory.output
    assert "WARN  validate-outputs" in advisory.output
    assert "PASS  globato-dem" in advisory.output
    assert "No pipeline was executed" in advisory.output

    blocking = runner.invoke(recipes_module.recipes_group, args + ["--strict"])
    assert blocking.exit_code != 0
    assert "FAIL  validate-outputs" in blocking.output
