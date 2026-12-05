"""Discovery caching, acquisition replacement and batch resumption are independent."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from fetchez.core import Fetch
from fetchez.modules.base import FetchModule, HttpDataset
from fetchez.recipe import Recipe, RecipeContext
from fetchez.spatial import Region


URL = "https://example.invalid/data.bin"


class PolicyModule(FetchModule):
    name = "policy_test"
    discoveries = 0

    def run(self):
        type(self).discoveries += 1
        self.results = []
        self.add_entry_to_results(URL, "data.bin", "binary")
        return self


@pytest.mark.parametrize("use_cache", [True, False])
@pytest.mark.parametrize("overwrite", [True, False])
def test_discovery_and_acquisition_are_independent(
    tmp_path, monkeypatch, use_cache, overwrite
):
    calls = []
    monkeypatch.setattr(PolicyModule, "discoveries", 0)

    def fetch_file(self, dst_fn, *, overwrite=False, **kwargs):
        path = Path(dst_fn)
        if not path.exists() or overwrite:
            calls.append(self.url)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"payload")
        return 0

    monkeypatch.setattr(Fetch, "fetch_file", fetch_file)
    first = PolicyModule(outdir=tmp_path)
    first.run()
    assert first.fetch_entry(first.results[0]) == 0
    second = PolicyModule(outdir=tmp_path, use_cache=use_cache, overwrite=overwrite)
    second.run()
    assert second.fetch_entry(second.results[0]) == 0
    assert PolicyModule.discoveries == (1 if use_cache else 2)
    assert len(calls) == (2 if overwrite else 1)
    assert first.module_id() == second.module_id()
    assert first._generate_cache_key() == second._generate_cache_key()


@pytest.mark.parametrize(
    "scheme,method", [("https", "fetch_file"), ("ftp", "fetch_ftp_file")]
)
@pytest.mark.parametrize("overwrite", [True, False])
def test_base_forwards_overwrite(tmp_path, monkeypatch, scheme, method, overwrite):
    seen = []

    def acquire(self, dst_fn, **kwargs):
        seen.append(kwargs.get("overwrite"))
        return 0

    monkeypatch.setattr(Fetch, method, acquire)
    module = HttpDataset(
        url=f"{scheme}://example.invalid/file.bin", outdir=tmp_path, overwrite=overwrite
    )
    module.run()
    assert module.fetch_entry(module.results[0]) == 0
    assert seen == [overwrite]


@pytest.mark.parametrize(
    "runtime,global_setting,local,expected",
    [
        (None, None, True, True),
        (None, None, False, False),
        (None, True, False, True),
        (None, False, True, False),
        (False, True, True, False),
        (True, False, False, True),
    ],
)
def test_recipe_overwrite_precedence(runtime, global_setting, local, expected):
    config = {
        "modules": [{"module": HttpDataset, "args": {"url": URL, "overwrite": local}}]
    }
    if global_setting is not None:
        config["execution"] = {"overwrite": global_setting}
    recipe = Recipe.from_dict(config)
    plan = recipe.compile(RecipeContext(overwrite=runtime))
    assert plan.modules[0].overwrite is expected
    assert config["modules"][0]["args"]["overwrite"] is local


def test_recipe_refresh_does_not_override_acquisition():
    recipe = Recipe.from_dict(
        {
            "modules": [
                {
                    "module": HttpDataset,
                    "args": {"url": URL},
                }
            ]
        }
    )

    plan = recipe.compile(RecipeContext(refresh=True))

    assert plan.modules[0].use_cache is True
    assert plan.modules[0].refresh is True
    assert plan.modules[0].overwrite is False


def test_live_module_retains_own_policy():
    module = HttpDataset(url=URL, use_cache=True, overwrite=False)
    recipe = Recipe.from_dict({"modules": [module]})
    plan = recipe.compile(RecipeContext(refresh=True, overwrite=True))
    assert plan.modules[0] is module
    assert module.use_cache is True
    assert module.overwrite is False


@pytest.mark.parametrize("resume", [None, True, False])
@pytest.mark.parametrize("overwrite", [None, True, False])
def test_batch_resume_independent_of_overwrite(
    tmp_path, monkeypatch, resume, overwrite
):
    recipe = Recipe.from_dict({"modules": []})
    state = tmp_path / "fetchez_batch_state.json"
    state.write_text(json.dumps(["done"]))
    monkeypatch.setattr(
        recipe,
        "_iter_batches",
        lambda: iter([(Region(-10, -9, 1, 2), "done"), (Region(-9, -8, 1, 2), "new")]),
    )
    executed = []

    def compile_batch(context, **kwargs):
        assert context.overwrite is overwrite
        return SimpleNamespace(
            config={},
            modules=[object()],
            region=context.region,
            execute=lambda: executed.append(context.batch_name),
        )

    monkeypatch.setattr(recipe, "compile", compile_batch)
    monkeypatch.setattr(recipe, "to_markdown", lambda *args, **kwargs: None)
    list(recipe.run(outdir=tmp_path, resume=resume, overwrite=overwrite))
    assert executed == (["done", "new"] if resume is False else ["new"])
    assert set(json.loads(state.read_text())) == {"done", "new"}


@pytest.mark.parametrize(
    "runtime,configured,expected",
    [
        (None, False, False),
        (None, True, True),
        (True, False, True),
        (False, True, False),
    ],
)
def test_recipe_resume_precedence(tmp_path, monkeypatch, runtime, configured, expected):
    recipe = Recipe.from_dict({"execution": {"resume": configured}})
    (tmp_path / "fetchez_batch_state.json").write_text('["done"]')
    monkeypatch.setattr(
        recipe, "_iter_batches", lambda: iter([(Region(0, 1, 0, 1), "done")])
    )
    seen = []
    monkeypatch.setattr(
        recipe,
        "compile",
        lambda context, **kw: (
            seen.append(context.batch_name)
            or SimpleNamespace(modules=[], config={"execution": {}})
        ),
    )
    list(recipe.run(outdir=tmp_path, resume=runtime))
    assert seen == ([] if expected else ["done"])
