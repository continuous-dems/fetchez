"""CLI contract tests for per-preset/bundle --select and --set options."""

import pytest
from click.testing import CliRunner

from fetchez.cli.pipeline import (
    _parse_component_overrides,
    make_bundle_command,
    make_preset_command,
    organize_pipeline_commands,
)


def test_set_merges_paths_into_one_component_patch():
    result = _parse_component_overrides(
        [
            "hooks[id=primary_stack].args.res=1s",
            "hooks[id=primary_stack].args.cache_dir=./cache",
            "hooks[name=audit].args.enabled=true",
            "description=Custom workflow",
        ]
    )
    assert result == {
        "hooks": [
            {"id": "primary_stack", "args": {"res": "1s", "cache_dir": "./cache"}},
            {"name": "audit", "args": {"enabled": True}},
        ],
        "description": "Custom workflow",
    }


def test_set_supports_nested_module_hooks_and_equals_in_values():
    result = _parse_component_overrides(
        [
            "modules[id=bathy].hooks[id=filter].args.match=a=b",
            "modules[id=bathy].args.weight=0.5",
        ]
    )
    assert result == {
        "modules": [
            {
                "id": "bathy",
                "hooks": [{"id": "filter", "args": {"match": "a=b"}}],
                "args": {"weight": 0.5},
            }
        ]
    }


@pytest.mark.parametrize(
    "expression",
    [
        "hooks[id=foo].args.res",  # no assigned value
        "hooks.args.res=1s",  # collection needs a selector
        "hooks[id=foo]=1s",  # a member is not a scalar field
        "hooks[other=foo].args.res=1s",
        "args[id=foo].value=3",
        "hooks[id=foo.args.res=1s",  # unmatched bracket
    ],
)
def test_set_rejects_invalid_paths(expression):
    import click

    with pytest.raises(click.BadParameter):
        _parse_component_overrides([expression])


def test_preset_command_select_and_set():
    cmd = make_preset_command("example-preset", {"description": "Test preset"})
    result = CliRunner().invoke(
        cmd,
        [
            "--select",
            "name=audit/checksum",
            "--set",
            "hooks[id=audit_log].args.file=report.json",
            "--set",
            "hooks[id=audit_log].args.enabled=true",
        ],
    )
    assert result.exit_code == 0, result.output
    assert (
        result.return_value is None
    )  # Click's runner doesn't return callback data by default.
    # Pipeline commands use Click callbacks returning config dicts; verify directly via callback.
    assert cmd.callback(
        select=("name=audit/checksum",),
        set_values=("hooks[id=audit_log].args.file=report.json",),
    ) == {
        "type": "preset",
        "preset": "example-preset",
        "select": {"name": ["audit", "checksum"]},
        "overrides": {"hooks": [{"id": "audit_log", "args": {"file": "report.json"}}]},
    }


def test_bundle_command_select_and_set():
    cmd = make_bundle_command("example-bundle", {"description": "Test bundle"})
    result = CliRunner().invoke(
        cmd,
        [
            "--select",
            "module=tnm",
            "--set",
            "modules[id=target].args.weight=2",
        ],
    )
    assert result.exit_code == 0, result.output
    command = cmd.callback(
        weight=1.0,
        select=("module=tnm",),
        hook=(),
        set_values=("modules[id=target].args.weight=2",),
    )
    assert command["select"] == {"module": "tnm"}
    assert command["overrides"] == {
        "modules": [{"id": "target", "args": {"weight": 2}}]
    }
    modules, global_hooks = organize_pipeline_commands([command])
    assert modules[0]["overrides"] == command["overrides"]
    assert global_hooks == []
