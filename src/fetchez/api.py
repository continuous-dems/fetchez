#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
fetchez.api
~~~~~~~~~~~
High-level Python Interface for Fetchez.

Usage::

    import fetchez

    # Search
    fetchez.search("bathymetry")

    # Get Data (Returns list of local file paths)
    files = fetchez.get("nos_hydro", region=[-120, -118, 33, 34], year=2020)

    # Advanced (With Hooks)
    files = fetchez.get("charts", region=[-120, -118, 33, 34], hooks=['unzip', 'filename_filter:match=.000'])

:copyright: (c) 2010-2026 Regents of the University of Colorado
:license: MIT, see LICENSE for more details.
"""

import copy
import logging
from pathlib import Path
from typing import List, Optional, Dict, Any
from collections.abc import Iterator

from .streams.base import BaseStream
from .utils import parse_hook_string
from .core import FetchContext, PipelineResult, FetchCancelled
from .spatial import parse_region, yield_parsed_regions
from .recipe import Recipe, RecipeContext
from .registry import (
    ModuleRegistry,
    BundleRegistry,
    HookRegistry,
    RecipeRegistry,
    SchemaRegistry,
    ModifierRegistry,
    PresetRegistry,
    StreamRegistry,
    ReaderRegistry,
    ProfileRegistry,
    DataTypeRegistry,
    DetectorRegistry,
)

logger = logging.getLogger(__name__)


def _search_registry(registry_cls, term: Optional[str] = None) -> Dict[str, Any]:
    """Helper to load and search a specific registry."""

    registry_cls.load_all()
    full_reg = copy.deepcopy(registry_cls.get_registry())

    if not term:
        return full_reg

    found = {}
    term_lower = term.lower()
    for name, meta in full_reg.items():
        desc = meta.get("desc", "")
        tags = [t.lower() for t in meta.get("tags", [])]
        aliases = [a.lower() for a in meta.get("aliases", [])]
        category = meta.get("category", "")

        if (
            term_lower in name.lower()
            or term_lower in desc.lower()
            or any(term_lower in tag for tag in tags)
            or any(term_lower in alias for alias in aliases)
            or term_lower in category.lower()
        ):
            found[name] = meta

    return found


def list_modules() -> Dict[str, Any]:
    return _search_registry(ModuleRegistry)


def search_modules(term) -> Dict[str, Any]:
    return _search_registry(ModuleRegistry, term)


def list_bundles() -> Dict[str, Any]:
    return _search_registry(BundleRegistry)


def search_bundles(term) -> Dict[str, Any]:
    return _search_registry(BundleRegistry, term)


def list_hooks() -> Dict[str, Any]:
    return _search_registry(HookRegistry)


def search_hooks(term) -> Dict[str, Any]:
    return _search_registry(HookRegistry, term)


def list_recipes() -> Dict[str, Any]:
    return _search_registry(RecipeRegistry)


def search_recipes(term) -> Dict[str, Any]:
    return _search_registry(RecipeRegistry, term)


def list_schemas() -> Dict[str, Any]:
    return _search_registry(SchemaRegistry)


def search_schemas(term) -> Dict[str, Any]:
    return _search_registry(SchemaRegistry, term)


def list_modifiers() -> Dict[str, Any]:
    return _search_registry(ModifierRegistry)


def search_modifiers(term) -> Dict[str, Any]:
    return _search_registry(ModifierRegistry, term)


def list_presets() -> Dict[str, Any]:
    return _search_registry(PresetRegistry)


def search_presets(term) -> Dict[str, Any]:
    return _search_registry(PresetRegistry, term)


def list_streams() -> Dict[str, Any]:
    return _search_registry(StreamRegistry)


def search_streams(term) -> Dict[str, Any]:
    return _search_registry(StreamRegistry, term)


def list_readers() -> Dict[str, Any]:
    return _search_registry(ReaderRegistry)


def search_readers(term) -> Dict[str, Any]:
    return _search_registry(ReaderRegistry, term)


def list_profiles() -> Dict[str, Any]:
    return _search_registry(ProfileRegistry)


def search_profiles(term) -> Dict[str, Any]:
    return _search_registry(ProfileRegistry, term)


def list_data_types() -> Dict[str, Any]:
    return _search_registry(DataTypeRegistry)


def search_data_types(term) -> Dict[str, Any]:
    return _search_registry(DataTypeRegistry, term)


def list_detectors() -> Dict[str, Any]:
    return _search_registry(DetectorRegistry)


def search_detectors(term) -> Dict[str, Any]:
    return _search_registry(DetectorRegistry, term)


def search(term: str) -> Dict[str, Dict[str, Any]]:
    """Search across ALL Fetchez registries simultaneously."""
    return {
        "modules": _search_registry(ModuleRegistry, term),
        "bundles": _search_registry(BundleRegistry, term),
        "hooks": _search_registry(HookRegistry, term),
        "recipes": _search_registry(RecipeRegistry, term),
        "schemas": _search_registry(SchemaRegistry, term),
        "modifiers": _search_registry(ModifierRegistry, term),
        "presets": _search_registry(PresetRegistry, term),
        "streams": _search_registry(StreamRegistry, term),
        "readers": _search_registry(ReaderRegistry, term),
        "profiles": _search_registry(ProfileRegistry, term),
        "data_types": _search_registry(DataTypeRegistry, term),
        "detectors": _search_registry(DetectorRegistry, term),
    }


def _compile_modules(sources, region=None, shared_cache=None, **kwargs) -> List[Any]:
    """Resolves strings/dicts into initialized FetchModules with local hooks."""

    if isinstance(sources, (str, dict)):
        sources = [sources]

    BundleRegistry.load_all()
    ModuleRegistry.load_all()
    PresetRegistry.load_all()
    HookRegistry.load_all()

    # Shared Cache
    abs_cache = None
    if shared_cache:
        abs_cache = Path(shared_cache).resolve()
        abs_cache.mkdir(parents=True, exist_ok=True)
        logger.info(f"Shared cache enabled: {abs_cache}")

    expanded_defs = BundleRegistry.expand_modules(sources)
    parsed_region = parse_region(region)[0] if region else None

    initialized_modules = []
    for mod_def in expanded_defs:
        mod_name = mod_def.get("module")
        mod_args = {**mod_def.get("args", {}), **kwargs}

        if abs_cache and mod_name not in {
            "file",
            "local_fs",
            "stdin",
        }:
            mod_args["outdir"] = abs_cache

        raw_hooks = mod_def.get("hooks", [])
        expanded_hooks = PresetRegistry.expand_hooks(raw_hooks)

        active_mod_hooks = []
        for h_def in expanded_hooks:
            HookCls = HookRegistry.get_class(str(h_def.get("name")))
            if HookCls:
                active_mod_hooks.append(HookCls(**h_def.get("args", {})))

        ModCls = ModuleRegistry.get_class(str(mod_name))
        if not ModCls:
            ModCls = ModuleRegistry.get_class("local_fs")
            mod_args["path"] = mod_name

        initialized_modules.append(
            ModCls(src_region=parsed_region, hook=active_mod_hooks, **mod_args)
        )

    return initialized_modules


def run_recipe(
    target: str,
    region: Optional[str] = None,
    region_srs: Optional[str] = "EPSG:4326",
    modifiers: Optional[List[str | Dict]] = None,
    schemas: Optional[List[str]] = None,
    ignore_failures: bool = False,
    discover_only: bool | None = None,
    *,
    refresh: bool = False,
    overwrite: bool | None = None,
    resume: bool | None = None,
) -> bool:
    """Execute a YAML recipe.

    'target' can be a local file path or the name of a registered recipe.
    """

    import yaml
    from .recipe import Recipe

    RecipeRegistry.load_all()
    base_config = None

    if Path(target).exists():
        with open(target, "r", encoding="utf-8") as f:
            base_config = yaml.safe_load(f)
    else:
        recipe_meta = RecipeRegistry.get_recipe(target)
        if recipe_meta:
            base_config = recipe_meta["config"]
            logger.info(f"Loaded registered recipe: {target}")

    if not base_config:
        logger.error(f"Recipe '{target}' not found locally or in the registry.")
        return False

    if region:
        base_config["region"] = region

    if region_srs:
        base_config["region_srs"] = region_srs

    if modifiers:
        base_config["modifiers"] = base_config.get("modifiers", []) + modifiers
    if schemas:
        base_config["schemas"] = base_config.get("schemas", []) + schemas

    try:
        # Recipe.from_file(base_config).run()
        # [r for r in Recipe(base_config).run(ignore_failures=ignore_failures)]
        [
            r
            for r in Recipe(base_config).run(
                ignore_failures=ignore_failures,
                discover_only=discover_only,
                refresh=refresh,
                overwrite=overwrite,
                resume=resume,
            )
        ]
        return True
    except Exception as e:
        logger.error(f"Failed to run recipe '{target}': {e}")
        return False


class Pipeline:
    """A Builder class for orchestrating Fetchez workflows via the Recipe engine."""

    def __init__(self, sources, region=None, **kwargs):
        self.config = {
            "project": {"name": kwargs.get("name", "api_pipeline")},
            "region": region,
            "modules": sources if isinstance(sources, list) else [sources],
            "global_hooks": [],
        }

        self.kwargs = kwargs

    def modifier(self, **kwargs):
        pass

    def schema(self, **kwargs):
        pass

    def hook(self, hook_or_string, **kwargs):
        """Chain a global hook definition to the pipeline."""

        PresetRegistry.load_all()
        HookRegistry.load_all()

        def _parse_hook_str(hook_or_string):
            parsed_h = parse_hook_string(hook_or_string)
            if parsed_h.get("name") in PresetRegistry.get_registry().keys():
                parsed_h["preset"] = parsed_h.pop("name")
            elif parsed_h.get("name") not in HookRegistry.get_registry().keys():
                raise ValueError(f"Hook or Preset '{h}' not found in the Registry!")
            return parsed_h

        if isinstance(hook_or_string, str):
            parsed_h = _parse_hook_str(hook_or_string)
            self.config["global_hooks"].append(parsed_h)

        elif isinstance(hook_or_string, list):
            for h in hook_or_string:
                parsed_h = _parse_hook_str(h)
                self.config["global_hooks"].append(parsed_h)

        elif isinstance(hook_or_string, dict):
            if hook_or_string.get("name") or hook_or_string.get("preset"):
                self.config["global_hooks"].append(hook_or_string)
            else:
                raise ValueError(f"Invalid hook definition: {hook_or_string}.")
        else:
            raise ValueError(
                "Pipeline builder expects hook definitions (strings or dicts), "
                "not instantiated classes."
            )
        return self

    def execute(
        self,
        threads=4,
        shared_cache=None,
        ignore_failures=False,
        refresh=False,
        discover_only=None,
        *,
        overwrite=None,
        resume=None,
    ):
        """Execute the configured pipeline through the Recipe engine."""

        self.config.setdefault("execution", {})["threads"] = threads

        return [
            r
            for r in Recipe.from_dict(self.config).run(
                shared_cache=shared_cache,
                refresh=refresh,
                ignore_failures=ignore_failures,
                discover_only=discover_only,
                overwrite=overwrite,
                resume=resume,
            )
        ]


def read(
    sources: str | dict | list,
    region=None,
    shared_cache=None,
    *,
    refresh=False,
    overwrite=None,
) -> BaseStream:
    """Create a lazy, composable Fetchez data stream.

    Return a BaseStream backed by a Recipe. Sources and hooks are expanded,
    compiled, discovered and executed on iteration, not when read() is called.

    Sources
    -------
    Each source may be:

    - A string naming a registered module, bundle, or local file.
    - A module-definition dictionary containing "module", optional
      "args", and optional "hooks".
    - A list containing any combination of these definitions.

    Module-specific options belong in the source definition's "args"
    dictionary. They are not passed as global read() keyword arguments.

    Stream processing
    -----------------
    The returned BaseStream supports .pipe() for chaining Fetchez
    hooks. Hooks can be specified by registered name, hook definition,
    or instantiated hook object.

    Use `.pipe("stream-init", profile=..., **reader_options)` to select
    and configure a reader explicitly.

    Reader profiles may also be specified directly in entries.
    Without an explicit stream-init hook, Fetchez can automatically
    initialize streams when downstream stream hooks require one.

    The returned stream is consumed by iteration. Each iteration
    executes the underlying pipeline.

    Parameters
    ----------
    sources : str, dict, or list
        One or more Fetchez source definitions.
    region : str, list, or Region, optional
        Spatial region used for module discovery and processing.
    shared_cache : str or Path, optional
        Shared cache directory for downloaded data.

    Returns
    -------
    BaseStream
        A lazy Fetchez stream supporting .pipe() and iteration.

    Examples
    --------
    Read a local CSV file using a registered profile:

    >>> stream = read("observations.csv").pipe(
    ...     "stream-init", profile="csv-default"
    ... )
    >>> for chunk in stream:
    ...     process(chunk)

    Configure a reader explicitly:

    >>> stream = read("observations.csv").pipe(
    ...     "stream-init",
    ...     profile="csv-default",
    ...     chunk_size=10000,
    ... )

    Read a configured module:

    >>> stream = read({
    ...     "module": "tnm",
    ...     "args": {"products": "1m"},
    ... })

    Combine multiple sources:

    >>> stream = read([
    ...     "observations_a.csv",
    ...     "observations_b.csv",
    ... ]).pipe("stream-init", profile="csv-default")

    Chain additional processing hooks:

    >>> stream = read("observations.csv").pipe(
    ...     "stream-init", profile="csv-default"
    ... ).pipe("my-processing-hook")
    """
    # Keep read() lazy. Bundle expansion, local_fs shorthand normalization,
    # hook resolution and component construction all belong to Recipe.compile().
    if isinstance(sources, (str, dict)) or not isinstance(sources, list):
        sources = [sources]

    parsed_region = parse_region(region)[0] if region is not None else None
    cache_path = Path(shared_cache).resolve() if shared_cache is not None else None
    recipe = Recipe.from_dict(
        {
            "project": {"name": "api_stream"},
            "modules": sources,
            "global_hooks": [],
            "execution": {"threads": 2},  # Preserve read()'s existing default.
        }
    )
    context = RecipeContext(
        region=parsed_region,
        name="api_stream",
        shared_cache=cache_path,
        refresh=refresh,
        overwrite=overwrite,
    )
    return BaseStream(recipe=recipe, context=context, region=parsed_region)


def _normalize_sources(sources, **kwargs):
    """Normalize source definitions and legacy module arguments."""

    if sources is None:
        raise ValueError("At least one source is required")

    source_defs = list(sources) if isinstance(sources, list) else [sources]

    if not source_defs:
        raise ValueError("At least one source is required")

    if not kwargs:
        return source_defs

    if len(source_defs) != 1:
        raise ValueError(
            "Legacy keyword arguments require a single module. "
            "Use explicit source definitions with 'args' instead."
        )

    source = source_defs[0]

    if isinstance(source, str):
        if source in BundleRegistry.load_all():
            raise ValueError(
                f"Bundle '{source}' does not accept legacy keyword "
                "arguments. Use an explicit bundle definition with "
                "'overrides' instead."
            )
        # return [{"bundle": source, "args": dict(kwargs)}]

        if source not in ModuleRegistry.load_all():
            raise ValueError(f"Unknown module: {source!r}")

        return [{"module": source, "args": dict(kwargs)}]

    if isinstance(source, dict):
        if "bundle" in source or "recipe" in source:
            raise ValueError(
                "Bundles and recipes do not accept legacy keyword "
                "arguments. Use explicit overrides instead."
            )

        if "module" not in source:
            raise ValueError(f"Invalid module definition: {source!r}")

        return [
            {
                **source,
                "args": {
                    **source.get("args", {}),
                    **kwargs,
                },
            }
        ]

    raise ValueError(
        "Legacy keyword arguments require a registered module "
        "or an explicit module definition."
    )


def _normalize_hooks(hooks):
    """Normalize API hook definitions without instantiating them."""

    if hooks is None:
        return []

    definitions = hooks if isinstance(hooks, list) else [hooks]

    return [
        parse_hook_string(hook)
        if isinstance(hook, str)
        else dict(hook)
        if isinstance(hook, dict)
        else hook
        for hook in definitions
    ]


def _iter_api_results(
    sources,
    *,
    region=None,
    region_srs=None,
    hooks=None,
    threads=4,
    discover_only=False,
    verbose=True,
    ignore_failures=False,
    tries=None,
    shared_cache=None,
    refresh=False,
    overwrite=None,
) -> Iterator[PipelineResult]:

    source_defs = _normalize_sources(sources)
    hook_defs = _normalize_hooks(hooks)

    cache_path = (
        Path(shared_cache).expanduser().resolve() if shared_cache is not None else None
    )

    recipe = Recipe.from_dict(
        {
            "project": {"name": "api_get"},
            "modules": source_defs,
            "global_hooks": hook_defs,
            "execution": {
                "threads": threads,
                "discover_only": discover_only,
                "tries": tries,
            },
        }
    )

    for _index, (parsed_region, feature_name) in enumerate(
        yield_parsed_regions(region)
    ):
        # parsed_regions = (
        #     parse_region(region)
        #     if region is not None
        #     else [None]
        # )

        # for parsed_region in parsed_regions:
        if parsed_region:
            effective_region_srs = parsed_region.srs or region_srs
        else:
            effective_region_srs = region_srs

        context = RecipeContext(
            name="api_get",
            batch_name=feature_name,
            region=parsed_region,
            region_srs=effective_region_srs or "EPSG:4326",
            shared_cache=cache_path,
            refresh=refresh,
            overwrite=overwrite,
        )

        try:
            plan = recipe.compile(
                context=context,
                ignore_failures=ignore_failures,
            )
        except FetchCancelled:
            raise

        except Exception:
            if not ignore_failures:
                raise

            logger.warning(
                "Unable to compile API workflow for region '%s'; skipping",
                feature_name or parsed_region,
            )
            continue

        yield FetchContext().execute(plan)
        # result = FetchContext().execute(plan)
        # # if return_result:
        # yield result


def get(
    module=None,
    region=None,
    region_srs=None,
    outdir=None,
    threads=4,
    hooks=None,
    dry_run=False,
    verbose=True,
    ignore_failures=False,
    tries=None,
    *,
    sources=None,
    shared_cache=None,
    refresh=False,
    overwrite=None,
    return_result=False,
    **kwargs,
) -> list[str] | list[PipelineResult]:

    if sources is not None and module is not None:
        raise ValueError("Specify either module or sources, not both")

    sources = module if sources is None else sources
    source_defs = _normalize_sources(sources, **kwargs)

    if shared_cache is not None and outdir is not None:
        if Path(shared_cache).resolve() != Path(outdir).resolve():
            raise ValueError("outdir and shared_cache refer to different directories")

    cache = shared_cache if shared_cache is not None else outdir

    results = _iter_api_results(
        sources=source_defs,
        region=region,
        region_srs=region_srs,
        hooks=hooks,
        shared_cache=cache,
        threads=threads,
        discover_only=dry_run,
        ignore_failures=ignore_failures,
        tries=tries,
        refresh=refresh,
        overwrite=overwrite,
    )

    if return_result:
        return list(results)

    outputs = []

    for result in results:
        for _, entry in result.entries:
            if dry_run:
                source = (
                    entry.get("url") or entry.get("path") or entry.get("name") or entry
                )

                outputs.append(str(source))
                continue

            if entry.get("status", 0) != 0:
                continue

            dst_fn = entry.get("dst_fn")

            if not dst_fn:
                continue

            path = Path(dst_fn)

            if path.exists():
                outputs.append(str(path.resolve()))

    return list(dict.fromkeys(outputs))
