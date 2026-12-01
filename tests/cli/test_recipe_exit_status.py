"""Shell exit statuses for native recipe runs."""

import subprocess
import sys

import pytest
import yaml


FAILING_HOOK = {
    "name": "exec",
    "args": {"cmd": [sys.executable, "-c", "raise SystemExit(7)"]},
}
HOOK_ERROR = "returned non-zero exit status 7"
SUCCESS = "Successfully executed"


@pytest.mark.parametrize(
    ("hooks", "flags", "exit_code", "message"),
    [
        ([], [], 0, SUCCESS),
        ([{"name": "missing_hook"}], [], 1, "Unknown component"),
        ([FAILING_HOOK], [], 1, HOOK_ERROR),
        ([FAILING_HOOK], ["--ignore-failures"], 0, HOOK_ERROR),
    ],
    ids=["success", "invalid-recipe", "execution-error", "ignored-entry-error"],
)
def test_recipe_exit_status(tmp_path, hooks, flags, exit_code, message):
    source = tmp_path / "points.xyz"
    source.write_text("-71 42 1\n", encoding="utf-8")
    recipe = tmp_path / "recipe.yaml"
    local_source = {"module": "local_fs", "args": {"path": str(source)}, "hooks": hooks}
    config = {"project": {"name": "recipe_exit_status"}, "modules": [local_source]}
    recipe.write_text(yaml.safe_dump(config), encoding="utf-8")

    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "fetchez.cli.__init__",
            "run",
            str(recipe),
            "--outdir",
            str(tmp_path / "output"),
            *flags,
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=30,
    )

    output = result.stdout + result.stderr
    assert result.returncode == exit_code, output
    assert message in output
    if exit_code:
        assert "Failed to execute" in result.stderr
    else:
        assert SUCCESS in result.stdout
