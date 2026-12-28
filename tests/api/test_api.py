# tests/test_api.py

from pathlib import Path

import pytest

import fetchez
from fetchez import api
from fetchez.core import PipelineResult
from fetchez.modules import FetchModule
from fetchez.recipe import PipelinePlan


def test_api_import():
    assert callable(fetchez.get)
    assert callable(fetchez.run_recipe)


def test_api_modules():
    modules = fetchez.list_modules()
    module_keys = modules.keys()
    assert "charts" in module_keys
    assert "osm" in module_keys

    # Make sure all mods have a 'cli_args'
    for mod in module_keys:
        assert modules[mod].get("cli_args")

    for mod in module_keys:
        assert modules[mod].get("category")

    mbdb_results = fetchez.search_modules("mbdb")
    assert len(mbdb_results) >= 1
    assert isinstance(mbdb_results, dict)
    assert mbdb_results.get("mbdb")


class DummyRegistry:
    _registry = {
        "alpha": {
            "desc": "Coastal bathymetry provider",
            "tags": ["ocean", "elevation"],
            "aliases": ["a", "first"],
            "category": "Bathymetry",
            "nested": {"value": 1},
        },
        "beta": {
            "desc": "Generic topography source",
            "tags": ["land"],
            "aliases": ["b"],
            "category": "Topography",
        },
    }
    load_count = 0

    @classmethod
    def load_all(cls):
        cls.load_count += 1
        return cls._registry

    @classmethod
    def get_registry(cls):
        return cls._registry


@pytest.fixture(autouse=True)
def reset_dummy_registry():
    DummyRegistry.load_count = 0
    DummyRegistry._registry["alpha"]["nested"]["value"] = 1


def test_search_registry_loads_registry():
    result = api._search_registry(DummyRegistry)

    assert DummyRegistry.load_count == 1
    assert set(result) == {"alpha", "beta"}


def test_search_registry_without_term_returns_copy():
    result = api._search_registry(DummyRegistry)

    result["alpha"]["nested"]["value"] = 999
    result["alpha"]["tags"].append("mutated")

    assert DummyRegistry._registry["alpha"]["nested"]["value"] == 1
    assert "mutated" not in DummyRegistry._registry["alpha"]["tags"]


@pytest.mark.parametrize(
    ("term", "expected"),
    [
        ("alpha", {"alpha"}),  # name
        ("coast", {"alpha"}),  # description
        ("elev", {"alpha"}),  # tag substring
        ("fir", {"alpha"}),  # alias substring
        ("bathy", {"alpha"}),  # category substring
        ("topo", {"beta"}),  # category substring
    ],
)
def test_search_registry_matches_metadata(term, expected):
    result = api._search_registry(DummyRegistry, term)
    assert set(result) == expected


def test_search_registry_is_case_insensitive():
    lower = api._search_registry(DummyRegistry, "coastal")
    upper = api._search_registry(DummyRegistry, "COASTAL")

    assert lower == upper


def test_search_registry_returns_empty_dict_for_no_match():
    assert api._search_registry(DummyRegistry, "does-not-exist") == {}


def test_search_registry_results_are_independent():
    result = api._search_registry(DummyRegistry, "alpha")
    result["alpha"]["nested"]["value"] = 999

    second = api._search_registry(DummyRegistry, "alpha")

    assert second["alpha"]["nested"]["value"] == 1


@pytest.mark.parametrize(
    ("func", "registry"),
    [
        (api.list_modules, api.ModuleRegistry),
        (api.list_bundles, api.BundleRegistry),
        (api.list_hooks, api.HookRegistry),
        (api.list_recipes, api.RecipeRegistry),
        (api.list_schemas, api.SchemaRegistry),
        (api.list_modifiers, api.ModifierRegistry),
        (api.list_presets, api.PresetRegistry),
        (api.list_streams, api.StreamRegistry),
        (api.list_readers, api.ReaderRegistry),
        (api.list_profiles, api.ProfileRegistry),
        (api.list_data_types, api.DataTypeRegistry),
        (api.list_detectors, api.DetectorRegistry),
    ],
)
def test_list_helpers_use_correct_registry(monkeypatch, func, registry):
    seen = {}

    def fake_search(registry_cls, term=None):
        seen["registry"] = registry_cls
        seen["term"] = term
        return {"ok": {}}

    monkeypatch.setattr(api, "_search_registry", fake_search)

    assert func() == {"ok": {}}
    assert seen == {"registry": registry, "term": None}


@pytest.mark.parametrize(
    ("func", "registry"),
    [
        (api.search_modules, api.ModuleRegistry),
        (api.search_bundles, api.BundleRegistry),
        (api.search_hooks, api.HookRegistry),
        (api.search_recipes, api.RecipeRegistry),
        (api.search_schemas, api.SchemaRegistry),
        (api.search_modifiers, api.ModifierRegistry),
        (api.search_presets, api.PresetRegistry),
        (api.search_streams, api.StreamRegistry),
        (api.search_readers, api.ReaderRegistry),
        (api.search_profiles, api.ProfileRegistry),
        (api.search_data_types, api.DataTypeRegistry),
        (api.search_detectors, api.DetectorRegistry),
    ],
)
def test_search_helpers_use_correct_registry(monkeypatch, func, registry):
    seen = {}

    def fake_search(registry_cls, term=None):
        seen["registry"] = registry_cls
        seen["term"] = term
        return {"match": {}}

    monkeypatch.setattr(api, "_search_registry", fake_search)

    assert func("needle") == {"match": {}}
    assert seen == {"registry": registry, "term": "needle"}


def test_search_queries_all_registries(monkeypatch):
    calls = []

    def fake_search(registry_cls, term=None):
        calls.append((registry_cls, term))
        return {"result": {}}

    monkeypatch.setattr(api, "_search_registry", fake_search)

    result = api.search("coastal")

    assert set(result) == {
        "modules",
        "bundles",
        "hooks",
        "recipes",
        "schemas",
        "modifiers",
        "presets",
        "streams",
        "readers",
        "profiles",
        "data_types",
        "detectors",
    }

    assert len(calls) == 12
    assert all(term == "coastal" for _, term in calls)


def test_search_registry_tags_support_substring_matching():
    result = api._search_registry(DummyRegistry, "elev")

    assert "alpha" in result


def test_search_registry_aliases_support_substring_matching():
    result = api._search_registry(DummyRegistry, "fir")

    assert "alpha" in result


# Offline acquisition fixtures. Keep the real Recipe compiler, context and
# executor; replace only the provider's discovery and acquisition operations.
REGION_A = [-120, -119, 33, 34]
REGION_B = [-124, -123, 40, 41]
SOURCE = "api_test_source"
BUNDLE = "api-test-bundle"


class ApiTestModule(FetchModule):
    name = SOURCE

    def __init__(
        self,
        src_region=None,
        hook=None,
        outdir=None,
        product="default",
        shared_file=False,
        empty=False,
        **kwargs,
    ):
        # The synthetic provider does not use the base discovery cache or HTTP.
        # Supply the runtime attributes used by the compiler and executor.
        self.src_region = src_region
        self.hooks = list(hook or [])
        self.outdir = Path(outdir or Path.cwd())
        self.product = product
        self.shared_file = shared_file
        self.empty = empty
        self.options = kwargs
        self.results = []
        self.context = None
        self.fetch_calls = []
        self.writes = 0

    @property
    def hooks(self):
        return self._hooks

    @hooks.setter
    def hooks(self, value):
        self._hooks = value

    @classmethod
    def _module_id_from_config(cls, config):
        return repr((config.get("module"), config.get("args", {})))

    def run(self):
        if self.empty:
            return
        suffix = (
            "shared"
            if self.shared_file
            else (
                str(self.src_region.to_list()[0])
                if self.src_region is not None
                else "global"
            )
        )
        filename = f"{self.product}-{suffix}.txt"
        self.results = [
            {
                "url": f"https://example.invalid/{filename}",
                "dst_fn": str(self.outdir / filename),
                "status": 0,
            }
        ]

    def fetch_entry(self, entry, *, check_size=True, verbose=True, retries=None):
        self.fetch_calls.append(retries)
        path = Path(entry["dst_fn"])
        if not path.exists() or self.options.get("overwrite"):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(self.product, encoding="utf-8")
            self.writes += 1
        return 0


@pytest.fixture
def offline_source(monkeypatch, tmp_path):
    """Register a synthetic module and bundle without touching real providers."""
    monkeypatch.chdir(tmp_path)
    module_registry = api.ModuleRegistry.load_all()
    bundle_registry = api.BundleRegistry.load_all()
    monkeypatch.setitem(
        module_registry,
        SOURCE,
        {
            "import_path": f"{ApiTestModule.__module__}.{ApiTestModule.__name__}",
            "_class_obj": ApiTestModule,
        },
    )
    monkeypatch.setitem(
        bundle_registry,
        BUNDLE,
        {
            "name": BUNDLE,
            "modules": [
                {
                    "module": SOURCE,
                    "id": "subset",
                    "args": {"product": "bundle"},
                }
            ],
        },
    )
    # Avoid relying on pytest's import mode to resolve a test module by name.
    original_get_class = api.ModuleRegistry.get_class
    monkeypatch.setattr(
        api.ModuleRegistry,
        "get_class",
        classmethod(
            lambda cls, name: (
                ApiTestModule if name == SOURCE else original_get_class(name)
            )
        ),
    )
    return tmp_path


@pytest.mark.parametrize("keyword", [False, True])
def test_get_legacy_module_and_kwargs(offline_source, keyword):
    options = {"region": REGION_A, "product": "custom", "outdir": "cache"}
    paths = api.get(module=SOURCE, **options) if keyword else api.get(SOURCE, **options)
    assert len(paths) == 1
    assert isinstance(paths[0], str)
    path = Path(paths[0])
    assert path.is_absolute()
    assert path.parent == offline_source / "cache"
    assert path.read_text(encoding="utf-8") == "custom"


@pytest.mark.parametrize("source", [BUNDLE, {"bundle": BUNDLE}])
def test_get_registered_bundle(offline_source, source):
    paths = api.get(source, region=REGION_A)
    assert len(paths) == 1
    assert Path(paths[0]).read_text(encoding="utf-8") == "bundle"


def test_get_bundle_overrides(offline_source):
    paths = api.get(
        {
            "bundle": BUNDLE,
            "overrides": {
                "modules": [
                    {"id": "subset", "args": {"product": "override"}},
                ]
            },
        },
        region=REGION_A,
    )
    assert len(paths) == 1
    assert Path(paths[0]).read_text(encoding="utf-8") == "override"


def test_get_multiple_sources_and_regions(offline_source):
    results = api.get(
        sources=[SOURCE, BUNDLE],
        region=[REGION_A, REGION_B],
        return_result=True,
    )
    assert len(results) == 2
    for result, bounds in zip(results, [REGION_A, REGION_B], strict=True):
        assert isinstance(result, PipelineResult)
        assert list(result.context.plan.region.to_list()[:4]) == bounds
        assert len(result.entries) == 2
        assert {module.product for module, _ in result.entries} == {"default", "bundle"}
    assert results[0].context is not results[1].context
    assert results[0].artifacts is not results[1].artifacts
    assert not any(
        a is b
        for a in results[0].context.plan.modules
        for b in results[1].context.plan.modules
    )


def test_get_regionless_result(offline_source):
    results = api.get(SOURCE, return_result=True)
    assert isinstance(results, list)
    assert len(results) == 1
    assert isinstance(results[0], PipelineResult)
    assert results[0].context.plan.region is None
    assert len(results[0].entries) == 1


def test_get_single_region_result_is_list(offline_source):
    results = api.get(SOURCE, region=REGION_A, return_result=True)
    assert len(results) == 1
    assert isinstance(results[0], PipelineResult)


def test_get_flattens_regional_paths_and_forwards_kwargs(offline_source):
    paths = api.get(SOURCE, region=[REGION_A, REGION_B], product="custom")
    assert len(paths) == 2
    assert len(set(paths)) == 2
    assert all(isinstance(path, str) and Path(path).is_absolute() for path in paths)
    assert all(Path(path).read_text(encoding="utf-8") == "custom" for path in paths)


def test_get_empty_region_result_retained(offline_source):
    results = api.get(
        {"module": SOURCE, "args": {"empty": True}},
        region=[REGION_A, REGION_B],
        return_result=True,
    )
    assert len(results) == 2
    assert all(result.entries == [] for result in results)


def test_dry_run_returns_urls_without_acquisition(offline_source):
    manifest = api.get(SOURCE, region=[REGION_A, REGION_B], dry_run=True, verbose=False)
    assert len(manifest) == 2
    assert len(set(manifest)) == 2
    assert all(url.startswith("https://example.invalid/") for url in manifest)
    assert not list(offline_source.glob("*.txt"))


def test_dry_run_full_results(offline_source):
    results = api.get(
        SOURCE, region=[REGION_A, REGION_B], dry_run=True, return_result=True
    )
    assert len(results) == 2
    for result in results:
        assert result.context.plan.discover_only
        assert len(result.entries) == 1
        module, entry = result.entries[0]
        assert module.fetch_calls == []
        assert not Path(entry["dst_fn"]).exists()


def test_get_shared_cache_reused_across_regions(offline_source):
    cache = offline_source / "cache"
    results = api.get(
        SOURCE,
        region=[REGION_A, REGION_B],
        shared_cache=cache,
        shared_file=True,
        return_result=True,
    )
    modules = [result.entries[0][0] for result in results]
    paths = [Path(result.entries[0][1]["dst_fn"]) for result in results]
    assert paths[0] == paths[1]
    assert paths[0].parent == cache
    assert paths[0].is_file()
    assert [module.writes for module in modules] == [1, 0]
    # The flat-path duplicate policy is deliberately not prescribed here.
    flat = api.get(
        SOURCE, region=[REGION_A, REGION_B], shared_cache=cache, shared_file=True
    )
    assert set(flat) == {str(paths[0].resolve())}


def test_get_execution_options_reach_each_plan(offline_source):
    results = api.get(
        SOURCE,
        region=[REGION_A, REGION_B],
        threads=2,
        tries=3,
        refresh=True,
        overwrite=True,
        return_result=True,
    )
    for result in results:
        assert result.context.plan.threads == 2
        module, _ = result.entries[0]
        assert module.fetch_calls == [3]
        assert module.options["refresh"] is True
        assert module.options["overwrite"] is True


def test_get_source_definition_not_mutated(offline_source):
    source = {"module": SOURCE, "args": {"product": "original"}}
    paths = api.get(source, region=REGION_A, product="temporary")
    assert source == {"module": SOURCE, "args": {"product": "original"}}
    assert Path(paths[0]).read_text(encoding="utf-8") == "temporary"


@pytest.mark.parametrize(
    "kwargs",
    [
        {},
        {"sources": []},
        {"module": SOURCE, "sources": SOURCE},
        {"sources": [SOURCE, BUNDLE], "product": "ambiguous"},
        {"module": BUNDLE, "product": "ambiguous"},
    ],
)
def test_get_rejects_ambiguous_or_missing_sources(offline_source, kwargs):
    with pytest.raises(ValueError):
        api.get(region=REGION_A, **kwargs)


def test_get_rejects_conflicting_cache_paths(offline_source):
    with pytest.raises(ValueError):
        api.get(SOURCE, outdir="one", shared_cache="two")


def test_get_accepts_equivalent_cache_paths(offline_source):
    paths = api.get(SOURCE, outdir="cache", shared_cache=offline_source / "cache")
    assert Path(paths[0]).parent == offline_source / "cache"


def test_get_local_source(tmp_path):
    path = tmp_path / "local.csv"
    path.write_text("x,y,z\n1,2,3\n", encoding="utf-8")
    assert api.get(str(path)) == [str(path.resolve())]


def test_get_runtime_module_class(offline_source):
    results = api.get(
        {"module": ApiTestModule, "args": {"product": "runtime"}},
        region=[REGION_A, REGION_B],
        return_result=True,
    )
    assert len(results) == 2
    assert all(result.entries[0][0].product == "runtime" for result in results)
    assert results[0].entries[0][0] is not results[1].entries[0][0]


def test_get_projected_region_crs(offline_source):
    bounds = [500000, 501000, 4000000, 4001000]
    (result,) = api.get(
        SOURCE, region=bounds, region_srs="EPSG:32610", dry_run=True, return_result=True
    )
    assert result.context.plan.region.srs == "EPSG:32610"
    assert list(result.context.plan.region.to_list()[:4]) == bounds
    assert result.entries[0][0].src_region.srs == "EPSG:32610"


def test_get_default_path_projection(offline_source, monkeypatch):
    """Exercise the API projection independently of provider failure handling."""
    good = offline_source / "good.txt"
    failed = offline_source / "failed.txt"
    good.touch()
    failed.touch()

    def execute(plan, *, context=None, inputs=None):
        owner = plan.modules[0]
        return [
            (owner, entry)
            for entry in [
                {"dst_fn": Path("good.txt"), "status": 0},
                {"dst_fn": str(failed), "status": "failed"},
                {"dst_fn": "missing.txt", "status": 0},
                {"url": "https://example.invalid/remote", "status": 0},
                {"dst_fn": None},
            ]
        ]

    monkeypatch.setattr(PipelinePlan, "execute", execute)
    assert api.get(SOURCE) == [str(good.resolve())]
    (result,) = api.get(SOURCE, return_result=True)
    assert len(result.entries) == 5


@pytest.mark.parametrize("as_list", [False, True])
def test_get_parameterized_hook_strings(offline_source, monkeypatch, as_list):
    from fetchez.hooks import FetchHook

    class ApiTestHook(FetchHook):
        name = "api-test-hook"

        def __init__(self, match=None, **kwargs):
            self.match = match

        def run(self, entries):
            return entries

    original_get_class = api.HookRegistry.get_class
    registry = api.HookRegistry.load_all()
    monkeypatch.setitem(
        registry,
        ApiTestHook.name,
        {
            "import_path": f"{ApiTestHook.__module__}.{ApiTestHook.__name__}",
            "_class_obj": ApiTestHook,
        },
    )
    monkeypatch.setattr(
        api.HookRegistry,
        "get_class",
        classmethod(
            lambda cls, name: (
                ApiTestHook if name == ApiTestHook.name else original_get_class(name)
            )
        ),
    )
    seen = []

    def execute(plan, *, context=None, inputs=None):
        hooks = [
            *plan.global_hooks,
            *(hook for mod in plan.modules for hook in mod.hooks),
        ]
        assert len(hooks) == 1
        seen.append(hooks[0])
        return []

    monkeypatch.setattr(PipelinePlan, "execute", execute)
    definition = "api-test-hook:match=.txt"
    api.get(
        SOURCE,
        region=[REGION_A, REGION_B],
        hooks=[definition] if as_list else definition,
    )
    assert len(seen) == 2
    assert all(hook.match == ".txt" for hook in seen)
    assert seen[0] is not seen[1]


def test_get_regional_output_placeholders(offline_source, monkeypatch):
    from fetchez.hooks import FetchHook

    class OutputHook(FetchHook):
        name = "api-test-output"

        def __init__(self, output, **kwargs):
            self.output = Path(output)

        def run(self, entries):
            return entries

    outputs = []

    def execute(plan, *, context=None, inputs=None):
        hooks = [
            *plan.global_hooks,
            *(hook for mod in plan.modules for hook in mod.hooks),
        ]
        (hook,) = hooks
        outputs.append(hook.output)
        return []

    monkeypatch.setattr(PipelinePlan, "execute", execute)
    api.get(
        SOURCE,
        region=[REGION_A, REGION_B],
        hooks=[
            {
                "name": OutputHook,
                "args": {"output": "inventory_%batch_name%.geojson"},
            }
        ],
    )
    assert len(outputs) == 2
    assert outputs[0] != outputs[1]
    assert all("%batch_name%" not in str(path) for path in outputs)
    assert all(path.parent == offline_source for path in outputs)
