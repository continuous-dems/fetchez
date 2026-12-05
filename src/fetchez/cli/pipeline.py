#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
fetchez.cli.pipeline
~~~~~~~~~~~~~~~~~~~~

Build a fetchez pipeline.

:copyright: (c) 2010-2026 Regents of the University of Colorado
:license: MIT, see LICENSE for more details.
"""

import click
import yaml
import re
from typing import get_args, get_origin
from fetchez.recipe import Recipe
from fetchez.registry import (
    ModuleRegistry,
    BundleRegistry,
    PresetRegistry,
    HookRegistry,
    # SchemaRegistry,
)
from fetchez.spatial import parse_region, region_help_msg
from fetchez.utils import parse_hook_string, parse_arg_to_list
from fetchez.cli.utils import (
    FetchezMainGroup,
    FetchezMainCommand,
    DICT,
)


def type_contains_dict(tp) -> bool:
    if tp is dict or get_origin(tp) is dict:
        return True

    return any(type_contains_dict(arg) for arg in get_args(tp))


def add_options(options):
    def decorator(f):
        for opt in reversed(options or []):
            default = opt[2]
            annotation = opt[3]

            kwargs = {
                "default": default,
                "help": opt[1],
            }

            if isinstance(default, dict) or type_contains_dict(annotation):
                kwargs["type"] = DICT

            f = click.option(opt[0], **kwargs)(f)

        return f

    return decorator


def _component_cli_options(meta, exclude=None):
    exclude = set(exclude or ())
    exclude.update(
        {
            "self",
            "kwargs",
            "src_region",
            "callback",
            "name",
            "params",
        }
    )

    options = []

    for key, val in meta.get("cli_args", {}).items():
        if key in exclude:
            continue

        options.append(
            [
                f"--{key.replace('_', '-')}",
                val["desc"],
                val["default"],
                val.get("annotation"),
            ]
        )

    return options


def _parse_bundle_selectors(values):
    def _parse_selector_value(value):
        try:
            return yaml.safe_load(value)
        except yaml.YAMLError:
            return value
        except Exception:
            raise

    selectors = {}
    for value in values or []:
        if "=" not in value:
            raise click.BadParameter(f"Invalid selector '{value}'. Expected KEY=VALUE.")

        key, raw_value = value.split("=", 1)
        key = key.strip()

        if not key:
            raise click.BadParameter(
                f"Invalid selector '{value}'. Missing selector key."
            )

        values = parse_arg_to_list(raw_value, str)
        parsed = [_parse_selector_value(value) for value in values]

        selectors[key] = parsed[0] if len(parsed) == 1 else parsed

    return selectors


# A --set path is a dotted mapping path, with optional selectors on
# component collections, e.g. modules[id=survey].hooks[name=filter].args.match.
_SET_SEGMENT = re.compile(
    r"(?P<key>[A-Za-z_][A-Za-z0-9_-]*)(?:\[(?P<selector>id|name|module)=(?P<target>[^\[\]]+)\])?\Z"
)
_SET_COLLECTIONS = {"modules": "module", "hooks": "name", "global_hooks": "name"}


def _split_set_expression(expression):
    """Split PATH=VALUE at the first equals sign outside selectors."""
    depth = 0
    for index, character in enumerate(expression):
        if character == "[":
            depth += 1
        elif character == "]":
            depth -= 1
            if depth < 0:
                break
        elif character == "=" and depth == 0:
            if index == 0:
                break
            return expression[:index], expression[index + 1 :]
    raise click.BadParameter(f"Invalid override {expression!r}; expected PATH=VALUE.")


def _parse_set_path(path):
    """Parse a dotted path without splitting dots inside [selectors]."""
    pieces = []
    depth = 0
    start = 0
    for index, character in enumerate(path):
        if character == "[":
            depth += 1
        elif character == "]":
            depth -= 1
            if depth < 0:
                raise click.BadParameter(f"Invalid --set path {path!r}: unmatched ']'.")
        elif character == "." and depth == 0:
            pieces.append(path[start:index])
            start = index + 1
    if depth != 0:
        raise click.BadParameter(f"Invalid --set path {path!r}: unmatched '['.")
    pieces.append(path[start:])

    segments = []
    for piece in pieces:
        match = _SET_SEGMENT.fullmatch(piece)
        if match is None:
            raise click.BadParameter(f"Invalid --set path segment {piece!r}.")
        key, selector, target = match.group("key", "selector", "target")
        if selector is not None:
            if key not in _SET_COLLECTIONS:
                raise click.BadParameter(
                    f"--set selector on {key!r} is not a component collection."
                )
            if selector not in ("id", _SET_COLLECTIONS[key]):
                raise click.BadParameter(
                    f"--set selector {selector!r} is invalid for {key!r}."
                )
            if not target.strip() or target != target.strip():
                raise click.BadParameter(f"Invalid --set selector in {piece!r}.")
        elif key in _SET_COLLECTIONS:
            raise click.BadParameter(
                f"--set collection {key!r} needs [id=...] or "
                f"[{_SET_COLLECTIONS[key]}=...]."
            )
        segments.append((key, selector, target))
    return segments


def _parse_component_overrides(values):
    """Translate repeated --set PATH=VALUE expressions into YAML overrides.

    This only builds patches; apply_overrides() remains responsible for matching
    targets, ambiguity handling, validation, and actual configuration merging.
    """
    overrides = {}
    for expression in values or ():
        path, raw_value = _split_set_expression(expression)
        segments = _parse_set_path(path)
        try:
            value = yaml.safe_load(raw_value)
        except yaml.YAMLError as exc:
            raise click.BadParameter(
                f"Invalid YAML value in --set {expression!r}: {exc}"
            ) from exc

        current = overrides
        for index, (key, selector, target) in enumerate(segments):
            last = index == len(segments) - 1
            if selector is not None:
                members = current.setdefault(key, [])
                if not isinstance(members, list):
                    raise click.BadParameter(f"Conflicting --set paths at {key!r}.")
                member = next(
                    (entry for entry in members if entry.get(selector) == target),
                    None,
                )
                if member is None:
                    member = {selector: target}
                    members.append(member)
                if last:
                    raise click.BadParameter(
                        f"--set must address a field within {key}[{selector}={target}]."
                    )
                current = member
            elif last:
                current[key] = value
            else:
                nested = current.setdefault(key, {})
                if not isinstance(nested, dict):
                    raise click.BadParameter(f"Conflicting --set paths at {key!r}.")
                current = nested
    return overrides


def make_module_command(name, mod_meta):
    help_text = mod_meta.get("cli_help_text", f"Run the {name} module")
    mod_args = _component_cli_options(
        mod_meta,
        exclude={"hook", "weight"},
    )

    @click.command(name=name, help=help_text, hidden=False, cls=FetchezMainCommand)
    @click.option("--weight", type=float, default=1.0)
    @click.option("--hook", multiple=True, help="Attach a processing hook")
    @add_options(mod_args)
    def dynamic_module_cmd(weight, hook, **kwargs):
        parsed_hooks = [parse_hook_string(h) for h in hook]
        return {
            "type": "module",
            "module": name,
            "args": {"weight": weight, **kwargs},
            "hooks": parsed_hooks,
        }

    return dynamic_module_cmd


# These examples appear in the help for every dynamically registered preset/bundle.
# Keep the full syntax guide in hooks_and_presets.md and modules_and_bundles.md.
_PRESET_OVERRIDE_HELP = """\b
Selection and overrides:
  --select name=checksum/audit
  --set 'hooks[id=audit_report].args.file=report.json'
  --set 'hooks[name=checksum].args.algo=sha512'

--select filters preset hooks; --set changes fields on matching hooks.
Selectors use [id=...] or [name=...]; IDs are preferred for duplicates.
Repeat --set for multiple fields. Values use YAML types (true, 3, [a,b]).
Quote PATH=VALUE in your shell. See Hooks & Presets documentation.
"""

_BUNDLE_OVERRIDE_HELP = """\b
Selection and overrides:
  --select module=nos_hydro
  --set 'modules[id=hydro_surveys].args.weight=0.6'
  --set 'modules[id=nautical_charts].hooks[id=chart_file_filter].args.match=.001'

--select filters bundle modules; --set changes fields on matched members.
Selectors use [id=...], [module=...] or [name=...] for hooks.
IDs are preferred for repeated components. Repeat --set for more fields.
Values use YAML types (true, 3, [a,b]). Quote PATH=VALUE in your shell.
See Modules & Bundles documentation.
"""


def make_bundle_command(name, bundle_def):
    help_text = bundle_def.get("description", "")

    @click.command(
        name=name,
        help=help_text,
        epilog=_BUNDLE_OVERRIDE_HELP,
        hidden=False,
        cls=FetchezMainCommand,
    )
    @click.option("--weight", type=float, default=1.0)
    @click.option(
        "--select",
        type=str,
        multiple=True,
        metavar="KEY=VALUE",
        help=(
            "Select bundle members by configuration value. "
            "Slash-delimit multiple accepted values."
        ),
    )
    @click.option(
        "--set",
        "set_values",
        multiple=True,
        metavar="PATH=VALUE",
        help="Override a member: modules[id=NAME].args.KEY=VALUE (repeatable).",
    )
    @click.option("--hook", multiple=True, help="Attach a processing hook")
    def bundle_cmd(weight, select, set_values, hook):
        selectors = _parse_bundle_selectors(select)
        overrides = _parse_component_overrides(set_values)
        parsed_hooks = [parse_hook_string(h) for h in hook]
        result = {
            "type": "module",
            "bundle": name,
            "args": {
                "weight": weight,
            },
            "append_hooks": parsed_hooks,
        }

        if selectors:
            result["select"] = selectors
        if overrides:
            result["overrides"] = overrides

        return result

    return bundle_cmd


def make_hook_command(name, hook_def):
    help_text = hook_def.get(
        "cli_help_text",
        f"Apply the {name} hook",
    )
    hook_args = _component_cli_options(hook_def)

    @click.command(
        name=name,
        help=help_text,
        hidden=False,
        cls=FetchezMainCommand,
    )
    @add_options(hook_args)
    def dynamic_hook_cmd(**kwargs):
        return {
            "type": "hook",
            "name": name,
            "args": kwargs,
        }

    return dynamic_hook_cmd


def make_preset_command(name, preset_def):
    help_text = preset_def.get(
        "description",
        f"Apply the {name} preset",
    )

    @click.command(
        name=name,
        help=help_text,
        hidden=False,
        cls=FetchezMainCommand,
        epilog=_PRESET_OVERRIDE_HELP,
    )
    @click.option(
        "--select",
        type=str,
        multiple=True,
        metavar="KEY=VALUE",
        help="Select preset hooks by configuration value (repeatable).",
    )
    @click.option(
        "--set",
        "set_values",
        multiple=True,
        metavar="PATH=VALUE",
        help="Override a hook: hooks[id=NAME].args.KEY=VALUE (repeatable).",
    )
    def dynamic_preset_cmd(select, set_values):
        result = {
            "type": "preset",
            "preset": name,
        }
        selectors = _parse_bundle_selectors(select)
        overrides = _parse_component_overrides(set_values)
        if selectors:
            result["select"] = selectors
        if overrides:
            result["overrides"] = overrides
        return result

    return dynamic_preset_cmd


def make_pipeline_config(
    commands,
    *,
    name="cli_pipeline",
    region=None,
    region_srs="EPSG:4326",
    global_hooks=None,
    modifiers=None,
    schemas=None,
    threads=1,
    discover_only=False,
    overwrite=None,
    resume=None,
):
    config = {
        "project": {
            "name": name,
        },
        "region": str(region) if region else None,
        "region_srs": region_srs,
        "modules": commands,
        "global_hooks": global_hooks or [],
    }

    if modifiers:
        config["modifiers"] = modifiers

    if schemas:
        config["schemas"] = schemas

    config["execution"] = {
        "threads": threads,
        "discover_only": discover_only,
    }

    if overwrite is not None:
        config["execution"]["overwrite"] = overwrite

    if resume is not None:
        config["execution"]["resume"] = resume

    return config


def _attach_module_hook(component, hook):
    if "bundle" in component:
        component.setdefault("append_hooks", []).append(hook)
    else:
        component.setdefault("hooks", []).append(hook)


def organize_pipeline_commands(commands):
    modules = []
    global_hooks = []
    current_module = None

    for command in commands:
        command_type = command.get("type")

        if command_type == "module":
            current_module = {
                key: value for key, value in command.items() if key != "type"
            }
            modules.append(current_module)
            continue

        if command_type in {"hook", "preset"}:
            hook = {key: value for key, value in command.items() if key != "type"}

            if current_module is None:
                global_hooks.append(hook)
            else:
                _attach_module_hook(current_module, hook)

            continue

        raise ValueError(f"Unsupported pipeline command type: {command_type!r}")

    return modules, global_hooks


# class PipelineExecutor(click.Group):
class PipelineExecutor(FetchezMainGroup):
    def module_allowed(self, name, meta):
        return True

    def bundle_allowed(self, name, bundle):
        return True

    def hook_allowed(self, name, meta):
        return True

    def preset_allowed(self, name, preset):
        return True

    def list_commands(self, ctx):
        ModuleRegistry.load_all()
        BundleRegistry.load_all()
        HookRegistry.load_all()
        PresetRegistry.load_all()

        names = {
            name
            for name, meta in ModuleRegistry.get_registry().items()
            if self.module_allowed(name, meta)
        }

        names.update(
            name
            for name, bundle in BundleRegistry.get_registry().items()
            if self.bundle_allowed(name, bundle)
        )

        names.update(
            name
            for name, meta in HookRegistry.get_registry().items()
            if self.hook_allowed(name, meta)
        )

        names.update(
            name
            for name, preset in PresetRegistry.get_registry().items()
            if self.preset_allowed(name, preset)
        )

        return sorted(names)

    def get_command(self, ctx, name):
        ModuleRegistry.load_all()

        mod_meta = ModuleRegistry.get_info(name)
        if mod_meta:
            if not self.module_allowed(name, mod_meta):
                return None
            return make_module_command(name, mod_meta)

        BundleRegistry.load_all()

        bundle_def = BundleRegistry.get_yaml(name)
        if bundle_def:
            if not self.bundle_allowed(name, bundle_def):
                return None
            return make_bundle_command(name, bundle_def)

        HookRegistry.load_all()
        hook_meta = HookRegistry.get_info(name)

        if hook_meta:
            if not self.hook_allowed(name, hook_meta):
                return None
            return make_hook_command(name, hook_meta)

        PresetRegistry.load_all()
        preset_def = PresetRegistry.get_yaml(name)

        if preset_def:
            if not self.preset_allowed(name, preset_def):
                return None
            return make_preset_command(name, preset_def)

        return None

    def format_commands(self, ctx, formatter):
        # Dynamic pipeline components are intentionally omitted from build help.
        # Discover them through the registry-specific list commands instead.
        pass


@click.command(
    cls=PipelineExecutor,
    chain=True,
    # epilog="\bhttps://fetchez.readthedocs.io/en/latest/index.html"
)
@click.option(
    "-R",
    "--region",
    help=f"""\b
Bounding box (W/E/S/N)
{region_help_msg()}
""",
)
@click.option(
    "--region-srs",
    default="EPSG:4326",
    help="Set the SRS of the input bounding box (default: EPSG:4326).",
)
@click.option("--global-hook", multiple=True, help="Attach a global processing hook.")
@click.option(
    "--modifier", multiple=True, help="Apply a recipe modifier to mutate the pipeline."
)
@click.option(
    "--schema", multiple=True, help="Apply validation schemas (e.g., 'cudem')."
)
@click.option(
    "--threads", default=1, help="Number of parallel download threads (default: 1)."
)
@click.option(
    "--export", type=click.Path(), help="Export to YAML instead of executing."
)
@click.option(
    "--shared-cache",
    type=click.Path(resolve_path=True),
    help="Centralized directory to cache fetched data.",
)
@click.option(
    "--discover-only",
    is_flag=True,
    default=False,
    help=(
        "Run discovery, manifest, and finalize hooks without "
        "downloading data or running file, stream, or collection hooks."
    ),
)
@click.option(
    "--refresh",
    is_flag=True,
    help="Bypass cached discovery results without "
    "overwriting previously downloaded data.",
)
@click.option(
    "--overwrite/--no-overwrite",
    default=None,
    help="Override reuse of previously acquired source files.",
)
@click.option(
    "--resume/--no-resume",
    default=None,
    help="Skip previously completed recipe batches.",
)
@click.option(
    "--ignore-failures",
    is_flag=True,
    default=False,
    help="Continue processing after recoverable failures. "
    "Failed entries are reported instead of aborting the pipeline.",
)
@click.option(
    "--fail-fast",
    is_flag=True,
    default=False,
    hidden=True,
    help="Deprecated: strict failure handling is now the default.",
)
@click.pass_context
# """Initializes the context before the chained subcommands run."""
def pipeline_group(
    ctx,
    region,
    region_srs,
    export,
    global_hook,
    modifier,
    schema,
    threads,
    shared_cache,
    refresh,
    overwrite,
    resume,
    ignore_failures,
    fail_fast,
    discover_only,
):
    """Build and optionally execute an ad-hoc Fetchez pipeline.

    \b
    Components are chained from left to right:
      * Modules and Bundles provide data sources.
      * Hooks and Presets before the first source are global.
      * Hooks and Presets after a source apply to that source.

    \b
    Examples:
      fetchez build audit tnm
      fetchez build tnm raster_warp --res 1s
      fetchez build -R <W/E/S/N> glob-tnm --select products=1m/1_9as
      fetchez build charts audit-full --set 'hooks[id=audit_report].args.file=report.json'

    For preset/bundle-specific --set and --select syntax, run:
      fetchez build <preset-or-bundle> --help

    \b
    Use:
      fetchez modules list
      fetchez modules bundles list
      fetchez hooks list
      fetchez hooks presets list

    \b
    Export a reusable recipe with --export and run it later with:
      fetchez run recipe.yaml
    """

    ctx.ensure_object(dict)
    src_region = parse_region(region) if region else None
    ctx.obj["region"] = src_region
    ctx.obj["export"] = export
    # ctx.obj["global_hook"] = parsed_global_hooks


@pipeline_group.result_callback()
def process_pipeline(
    commands,
    region,
    region_srs,
    export,
    global_hook,
    modifier,
    schema,
    threads,
    shared_cache,
    refresh,
    overwrite,
    resume,
    ignore_failures,
    fail_fast,
    discover_only,
):
    """Executes after all chained commands have returned their dictionaries."""

    if fail_fast and ignore_failures:
        raise click.UsageError(
            "--fail-fast and --ignore-failures cannot be used together."
        )

    if fail_fast:
        click.secho(
            "Warning: --fail-fast is deprecated; "
            "strict failure handling is now the default.",
            fg="yellow",
            err=True,
        )

    HookRegistry.load_all()
    PresetRegistry.load_all()

    modules, command_global_hooks = organize_pipeline_commands(commands)

    parsed_global_hooks = []
    for h in global_hook:
        parsed_h = parse_hook_string(h)
        if parsed_h.get("name") in PresetRegistry.get_registry().keys():
            parsed_h["preset"] = parsed_h.pop("name")
        elif parsed_h.get("name") not in HookRegistry.get_registry().keys():
            if ignore_failures:
                click.secho(
                    f"Warning: Hook or Preset '{h}' not found in registry!",
                    fg="yellow",
                )
                continue
            else:
                raise ValueError(f"Hook or Preset '{h}' not found in registry!")

        parsed_global_hooks.append(parsed_h)

    parsed_global_hooks.extend(command_global_hooks)

    # parsed_global_hooks = [parse_hook_string(h) for h in global_hook]
    parsed_modifiers = [parse_hook_string(m) for m in modifier]
    parsed_schemas = [s for s in schema]

    # Build the recipe configuration dictionary
    config = make_pipeline_config(
        modules,
        region=region,
        region_srs=region_srs,
        global_hooks=parsed_global_hooks,
        modifiers=parsed_modifiers,
        schemas=parsed_schemas,
        threads=threads,
        discover_only=discover_only,
        overwrite=overwrite,
        resume=resume,
    )

    if export:
        with open(export, "w", encoding="utf-8") as f:
            yaml.dump(config, f, sort_keys=False)
        click.secho(f"Pipeline recipe exported to {export}", fg="green", bold=True)
    else:
        click.secho("Executing dynamic pipeline...", fg="cyan", bold=True, err=True)
        [
            r
            for r in Recipe.from_dict(config).run(
                shared_cache=shared_cache,
                refresh=refresh,
                ignore_failures=ignore_failures,
            )
        ]
