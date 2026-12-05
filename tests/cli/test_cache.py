"""Read-only verification and selective discovery snapshot maintenance."""

import json
import os
import time

import pytest
from click.testing import CliRunner

from fetchez.cli.cache import cache_group
from fetchez.entry import serialize_entry


def write_snapshot(root, module, name, destinations, age=0):
    path = root / module / ".fetchez_cache" / f"{module}_{name}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    entries = [
        serialize_entry(
            {
                "url": "https://example.invalid/data",
                "dst_fn": str(dest),
                "data_type": "file",
            }
        )
        for dest in destinations
    ]
    path.write_text(json.dumps(entries), encoding="utf-8")
    timestamp = time.time() - age * 86400
    os.utime(path, (timestamp, timestamp))
    return path


def invoke(*args):
    return CliRunner().invoke(cache_group, list(map(str, args)))


def test_info_and_selective_clear(tmp_path):
    old = write_snapshot(tmp_path, "tnm", "old", [], age=40)
    new = write_snapshot(tmp_path, "tnm", "new", [], age=2)
    other = write_snapshot(tmp_path, "stac", "old", [], age=40)
    artifact = old.parent.parent / "source.bin"
    artifact.write_bytes(b"keep")
    lock = old.parent / "test.lock"
    lock.touch()
    temporary = old.parent / "test.tmp"
    temporary.touch()
    result = invoke("info", "-D", tmp_path)
    assert result.exit_code == 0, result.output
    assert "Discovery snapshots: 3" in result.output
    result = invoke(
        "info", "-D", tmp_path, "--module", "tnm", "--older-than", 30, "--verbose"
    )
    assert result.exit_code == 0, result.output
    assert str(old) in result.output
    assert str(new) not in result.output
    assert str(other) not in result.output
    result = invoke(
        "clear", "-D", tmp_path, "--module", "tnm", "--older-than", 30, "--dry-run"
    )
    assert result.exit_code == 0, result.output
    assert "Would remove 1 snapshot(s)" in result.output
    assert old.exists()
    result = invoke("clear", "-D", tmp_path, "--module", "tnm", "--older-than", 30)
    assert result.exit_code == 0, result.output
    assert not old.exists()
    assert new.exists() and other.exists() and lock.exists() and temporary.exists()
    assert artifact.read_bytes() == b"keep"
    assert "No matching" not in result.output
    result = invoke("clear", "-D", tmp_path)
    assert result.exit_code == 0, result.output
    assert not new.exists() and not other.exists()
    assert artifact.exists() and lock.exists()


def test_verify_deduplicates_and_resolves_paths(tmp_path):
    first = write_snapshot(tmp_path, "tnm", "first", ["source.bin"])
    source = first.parent.parent / "source.bin"
    source.write_bytes(b"abc")
    second = write_snapshot(tmp_path, "tnm", "second", [source, "source.bin"])
    before = {p: p.read_bytes() for p in (first, second, source)}
    result = invoke("verify", "-D", tmp_path, "--verbose")
    assert result.exit_code == 0, result.output
    assert "Discovery snapshots: 2" in result.output
    assert "Unique recorded local paths: 1" in result.output
    assert "Available artifacts: 1" in result.output
    assert "(3 bytes)" in result.output
    assert {p: p.read_bytes() for p in before} == before


def test_verify_reports_missing_empty_and_corrupt(tmp_path):
    path = write_snapshot(tmp_path, "tnm", "first", ["missing.bin", "empty.bin"])
    (path.parent.parent / "empty.bin").touch()
    corrupt = write_snapshot(tmp_path, "tnm", "corrupt", [])
    corrupt.write_text("not JSON")
    malformed = write_snapshot(tmp_path, "tnm", "malformed", [])
    malformed.write_text("[{}]")
    result = invoke("verify", "-D", tmp_path)
    assert result.exit_code != 0
    assert "Missing artifacts: 1" in result.output
    assert "Empty artifacts: 1" in result.output
    assert "Invalid or unverifiable snapshots: 2" in result.output


def test_verify_valid_empty_snapshot(tmp_path):
    write_snapshot(tmp_path, "tnm", "empty", [])
    result = invoke("verify", "-D", tmp_path)
    assert result.exit_code == 0, result.output
    assert "Unique recorded local paths: 0" in result.output


@pytest.mark.parametrize("command,code", [("info", 0), ("clear", 0), ("verify", 1)])
def test_no_matching_snapshots(tmp_path, command, code):
    result = invoke(command, "-D", tmp_path)
    assert result.exit_code == code, result.output
    assert "No matching discovery snapshots" in result.output


def test_cache_symlinks_are_not_followed(tmp_path):
    external = tmp_path / "external"
    source = write_snapshot(external, "tnm", "outside", [])
    root = tmp_path / "project"
    root.mkdir()
    try:
        (root / "linked").symlink_to(external, target_is_directory=True)
        local = write_snapshot(root, "tnm", "inside", [])
        (local.parent / "linked.json").symlink_to(source)
    except OSError:
        pytest.skip("Symlinks unavailable")
    result = invoke("clear", "-D", root)
    assert result.exit_code == 0, result.output
    assert source.exists() and not local.exists()
    assert (local.parent / "linked.json").is_symlink()


@pytest.mark.parametrize(
    "args", [["--older-than", "-1"], ["-D", "nonexistent-directory-for-cache-test"]]
)
def test_invalid_options(args):
    assert invoke("info", *args).exit_code != 0
