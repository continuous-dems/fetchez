#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""Inspect, verify and clear persistent Fetchez discovery snapshots.

:copyright: (c) 2010-2026 Regents of the University of Colorado
:license: MIT, see LICENSE for more details.
"""

import json
import os
import time
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

import click

from fetchez.cli.utils import FetchezMainGroup, FetchezMainCommand
from fetchez.entry import deserialize_entry, validate_entry

CACHE_COMMANDS = ["info", "clear", "verify", "update-registry"]


@dataclass(frozen=True)
class CacheFile:
    path: Path
    module: str
    size: int
    age: float


def _raise_walk_error(error):
    raise error


def _inventory(directory, module=None, older_than=None):
    """Find discovery JSON files without following directory symlinks."""
    now = time.time()
    records = []
    try:
        for folder, dirs, files in os.walk(directory, onerror=_raise_walk_error):
            parent = Path(folder)
            dirs[:] = sorted(d for d in dirs if not (parent / d).is_symlink())
            if parent.name != ".fetchez_cache":
                continue
            dirs[:] = []  # The current cache format is flat.
            name = parent.parent.name
            if module and name not in module:
                continue
            for filename in sorted(files):
                path = parent / filename
                if path.suffix != ".json" or path.is_symlink() or not path.is_file():
                    continue
                stat = path.stat()
                age = max(0.0, (now - stat.st_mtime) / 86400)
                if older_than is not None and age < older_than:
                    continue
                records.append(CacheFile(path, name, stat.st_size, age))
    except OSError as exc:
        raise click.ClickException(f"Unable to inspect discovery cache: {exc}") from exc
    return sorted(records, key=lambda record: record.path)


def _filters(function):
    function = click.option(
        "--older-than",
        type=click.FloatRange(min=0),
        help="Select snapshots at least this many days old.",
    )(function)
    function = click.option(
        "--module", multiple=True, help="Select module directory name (repeatable)."
    )(function)
    return click.option(
        "-D",
        "--dir",
        "directory",
        default=".",
        show_default=True,
        type=click.Path(exists=True, file_okay=False, path_type=Path),
        help="Directory to search recursively.",
    )(function)


def _size(size):
    return f"{size / (1024 * 1024):.2f} MiB ({size:,} bytes)"


def _ages(records):
    ages = [int(record.age) for record in records]
    return f"{min(ages)}-{max(ages)}" if min(ages) != max(ages) else str(min(ages))


@click.group(cls=FetchezMainGroup, name="cache", fetchez_commands=CACHE_COMMANDS)
def cache_group():
    """Manage persistent discovery snapshots (not acquired source files)."""


@cache_group.command("info", cls=FetchezMainCommand)
@_filters
@click.option("--verbose", is_flag=True, help="List individual snapshots.")
def cache_info(directory, module, older_than, verbose):
    """Report discovery snapshot counts, sizes and ages by module."""
    records = _inventory(directory, module, older_than)
    if not records:
        click.echo("No matching discovery snapshots.")
        return
    groups = defaultdict(list)
    for record in records:
        groups[record.module].append(record)
    for name, items in sorted(groups.items()):
        click.echo(
            f"{name}: {len(items)} snapshot(s), "
            f"{_size(sum(item.size for item in items))}, age {_ages(items)} days"
        )
        if verbose:
            for item in items:
                click.echo(f"  {item.path} ({item.age:.1f} days, {item.size:,} bytes)")
    click.echo(f"Discovery snapshots: {len(records)}")
    click.echo(f"Discovery size: {_size(sum(record.size for record in records))}")
    click.echo(f"Cache age: {_ages(records)} days (advisory)")


@cache_group.command("clear", cls=FetchezMainCommand)
@_filters
@click.option("--dry-run", is_flag=True, help="Preview removal without deleting files.")
def cache_clear(directory, module, older_than, dry_run):
    """Remove selected discovery snapshots, leaving source data untouched."""
    records = _inventory(directory, module, older_than)
    if not records:
        click.echo("No matching discovery snapshots.")
        return
    count = size = 0
    errors = []
    for record in records:
        if not dry_run:
            try:
                record.path.unlink()
            except OSError as exc:
                errors.append(f"{record.path}: {exc}")
                continue
        click.echo(f"{'Would remove' if dry_run else 'Removed'}: {record.path}")
        count += 1
        size += record.size
    click.echo(
        f"{'Would remove' if dry_run else 'Removed'} {count} snapshot(s): {_size(size)}"
    )
    if errors:
        for error in errors:
            click.echo(error, err=True)
        raise click.ClickException(f"Unable to remove {len(errors)} snapshot(s).")


def _snapshot_paths(record):
    """Deserialize one snapshot, resolving destinations as FetchModule does."""
    with record.path.open(encoding="utf-8") as stream:
        entries = json.load(stream)
    if not isinstance(entries, list):
        raise ValueError("Expected a list of serialized entries")
    paths = set()
    for raw in entries:
        entry = deserialize_entry(raw)
        validate_entry(entry)
        destination = str(entry["dst_fn"])
        if destination.startswith(
            ("/vsi", "http://", "https://", "ftp://", "s3://", "gs://")
        ):
            raise ValueError(f"Nonlocal destination cannot be verified: {destination}")
        path = Path(destination)
        if not path.is_absolute():
            path = record.path.parent.parent / path
        paths.add(path.resolve())
    return paths


@cache_group.command("verify", cls=FetchezMainCommand)
@_filters
@click.option(
    "--verbose", is_flag=True, help="List available artifacts as well as failures."
)
def cache_verify(directory, module, older_than, verbose):
    """Check recorded destinations locally; never query remote providers."""
    records = _inventory(directory, module, older_than)
    if not records:
        raise click.ClickException("No matching discovery snapshots to verify.")
    paths = set()
    invalid = 0
    for record in records:
        try:
            paths.update(_snapshot_paths(record))
        except Exception as exc:
            invalid += 1
            click.echo(
                f"Invalid or unverifiable snapshot: {record.path}: {exc}", err=True
            )
    available = missing = empty = unavailable = size = 0
    for path in sorted(paths):
        try:
            stat = path.stat()
            if not path.is_file():
                unavailable += 1
                click.echo(f"Not a regular file: {path}", err=True)
            elif stat.st_size == 0:
                empty += 1
                click.echo(f"Empty: {path}", err=True)
            else:
                available += 1
                size += stat.st_size
                if verbose:
                    click.echo(f"Available: {path}")
        except FileNotFoundError:
            missing += 1
            click.echo(f"Missing: {path}", err=True)
        except OSError as exc:
            unavailable += 1
            click.echo(f"Cannot inspect: {path}: {exc}", err=True)
    click.echo(f"Discovery snapshots: {len(records)}")
    click.echo(f"Invalid or unverifiable snapshots: {invalid}")
    click.echo(f"Unique recorded local paths: {len(paths)}")
    click.echo(f"Available artifacts: {available}")
    click.echo(f"Missing artifacts: {missing}")
    click.echo(f"Empty artifacts: {empty}")
    click.echo(f"Other unavailable artifacts: {unavailable}")
    click.echo(f"Available artifact size: {_size(size)}")
    click.echo(
        "Local presence and nonzero size only; not a complete recipe or integrity check."
    )
    if invalid or missing or empty or unavailable:
        raise click.ClickException("Discovery snapshot verification failed.")
