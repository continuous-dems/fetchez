"""CLI and Python API execution-policy propagation."""

import pytest
import yaml
from click.testing import CliRunner

from fetchez import api
from fetchez.cli import cli
from fetchez.recipe import Recipe


@pytest.fixture
def recipe_file(tmp_path):
    path = tmp_path / "recipe.yaml"
    path.write_text(
        yaml.safe_dump({"project": {"name": "policy"}, "modules": ["url_fetcher"]})
    )
    return path


@pytest.mark.parametrize(
    "flags,expected",
    [
        ([], (None, None, False)),
        (["--overwrite", "--no-resume", "--refresh"], (True, False, True)),
        (["--no-overwrite", "--resume"], (False, True, False)),
    ],
)
def test_run_cli_forwards_policies(monkeypatch, recipe_file, flags, expected):
    seen = []

    def run(self, **kwargs):
        seen.append(
            (kwargs.get("overwrite"), kwargs.get("resume"), kwargs.get("refresh"))
        )
        return iter(())

    monkeypatch.setattr(Recipe, "run", run)
    result = CliRunner().invoke(cli, ["run", str(recipe_file), *flags])
    assert result.exit_code == 0, result.output
    assert seen == [expected]


@pytest.mark.parametrize(
    "flags,expected",
    [
        ([], {}),
        (["--overwrite", "--no-resume"], {"overwrite": True, "resume": False}),
        (["--no-overwrite", "--resume"], {"overwrite": False, "resume": True}),
    ],
)
def test_build_exports_execution_policies(tmp_path, flags, expected):
    output = tmp_path / "export.yaml"
    result = CliRunner().invoke(
        cli,
        [
            "build",
            "--export",
            str(output),
            *flags,
            "url_fetcher",
            "--url",
            "https://example.invalid/file",
        ],
    )
    assert result.exit_code == 0, result.output
    execution = yaml.safe_load(output.read_text())["execution"]
    assert {
        k: execution[k] for k in ("overwrite", "resume") if k in execution
    } == expected


@pytest.mark.parametrize("overwrite,resume", [(True, False), (False, True)])
def test_recipe_to_cli_preserves_policies(overwrite, resume):
    recipe = Recipe.from_dict(
        {
            "execution": {"overwrite": overwrite, "resume": resume},
            "modules": ["url_fetcher"],
        }
    )
    parts = recipe.to_cli().split()
    assert ("--overwrite" if overwrite else "--no-overwrite") in parts
    assert ("--resume" if resume else "--no-resume") in parts


def test_api_run_recipe_forwards_policies(monkeypatch, recipe_file):
    seen = []
    monkeypatch.setattr(Recipe, "run", lambda self, **kw: seen.append(kw) or iter(()))
    assert api.run_recipe(str(recipe_file), overwrite=True, resume=False, refresh=True)
    assert seen[0]["overwrite"] is True
    assert seen[0]["resume"] is False
    assert seen[0]["refresh"] is True


def test_pipeline_execute_forwards_policies(monkeypatch):
    seen = []
    monkeypatch.setattr(Recipe, "run", lambda self, **kw: seen.append(kw) or iter(()))
    pipeline = api.Pipeline("url_fetcher")
    pipeline.config["execution"] = {"overwrite": True}
    pipeline.execute(overwrite=False, resume=False, refresh=True)
    assert seen[0]["overwrite"] is False
    assert seen[0]["resume"] is False
    assert seen[0]["refresh"] is True
    assert pipeline.config["execution"]["overwrite"] is True


def test_read_passes_policies_without_discovery(monkeypatch):
    seen = []
    sentinel = object()

    def stream(**kwargs):
        seen.append(kwargs)
        return sentinel

    monkeypatch.setattr(api, "BaseStream", stream)
    assert api.read("url_fetcher", overwrite=True, refresh=True) is sentinel
    assert seen[0]["context"].overwrite is True
    assert seen[0]["context"].refresh is True
    assert seen[0]["recipe"].config["modules"] == ["url_fetcher"]
