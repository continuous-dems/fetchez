#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
fetchez.artifacts
~~~~~~~~~~~~~~~~~

Execution artifact registration and local persistent artifact bundles.

The catalog does not own files. A cache owns immutable generations; its current
pointer is the commit point. Domain validation is supplied by the caller.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
import stat
import tempfile
import threading
import uuid
from collections.abc import Callable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from filelock import FileLock

from .utils.identity import canonical_json, canonicalize, make_id


@dataclass(frozen=True)
class Artifact:
    """An output registered during a Fetchez execution (not a file owner)."""

    name: str
    path: str
    owner: str | None = None
    metadata: dict = field(default_factory=dict)


class ArtifactCatalog:
    """Execution-scoped registry; retains the original core.py API."""

    def __init__(self):
        self._artifacts: list[Artifact] = []
        self._lock = threading.RLock()

    def publish(self, name, path, *, owner=None, metadata=None, conflict="keep"):
        """Register a record. Conflict policies: keep (legacy), error, replace."""
        if conflict not in {"keep", "error", "replace"}:
            raise ValueError("Unknown artifact conflict policy")

        artifact = Artifact(name, str(path), owner, dict(metadata or {}))
        with self._lock:
            for index, existing in enumerate(self._artifacts):
                if (existing.name, existing.path, existing.owner) != (
                    artifact.name,
                    artifact.path,
                    artifact.owner,
                ):
                    continue

                if conflict == "keep":
                    return existing

                if existing.metadata == artifact.metadata:
                    return existing

                if conflict == "error":
                    raise ValueError(f"Conflicting metadata for artifact {name!r}")

                self._artifacts[index] = artifact
                return artifact

            self._artifacts.append(artifact)
        return artifact

    add = publish

    def find(self, name=None, *, owner=None, metadata=None):
        with self._lock:
            return [
                a
                for a in self._artifacts
                if (name is None or a.name == name)
                and (owner is None or a.owner == owner)
                and (
                    metadata is None
                    or all(
                        k in a.metadata and a.metadata[k] == v
                        for k, v in metadata.items()
                    )
                )
            ]

    def get(self, name, *, owner=None, metadata=None):
        matches = self.find(name, owner=owner, metadata=metadata)
        if not matches:
            raise KeyError(f"Artifact {name!r} not found")

        if len(matches) != 1:
            raise ValueError(
                f"Artifact {name!r} is ambiguous: {len(matches)} matching records"
            )

        return matches[0]

    def discard(self, artifact):
        """Remove this exact registration, never its underlying file."""
        with self._lock:
            for index, existing in enumerate(self._artifacts):
                if existing is artifact:
                    del self._artifacts[index]
                    return True

        return False

    def names(self):
        with self._lock:
            return tuple(dict.fromkeys(a.name for a in self._artifacts))

    def clear(self):
        with self._lock:
            self._artifacts.clear()


RECEIPT_SCHEMA = "fetchez.artifact-receipt/v1"
POINTER_SCHEMA = "fetchez.artifact-pointer/v1"
RECEIPT_NAME = "receipt.json"


class ArtifactIntegrityError(ValueError):
    """A persisted artifact is missing, malformed or inconsistent."""


def file_digest(path: str | Path) -> str:
    """SHA-256 of file bytes, not a semantic identity."""
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _relative(value: str | Path) -> str:
    # Receipt paths use portable POSIX spelling, even on Windows.
    raw = value.as_posix() if isinstance(value, Path) else value
    if not isinstance(raw, str) or not raw or "\\" in raw or ":" in raw:
        raise ArtifactIntegrityError(f"Invalid bundle path: {raw!r}")

    p = PurePosixPath(raw)
    if p.is_absolute() or any(x in {"", ".", ".."} for x in raw.split("/")):
        raise ArtifactIntegrityError(f"Invalid bundle path: {raw!r}")

    return p.as_posix()


def _regular(root: Path, relative: str) -> Path:
    path = root
    for part in PurePosixPath(_relative(relative)).parts:
        path = path / part
        if path.is_symlink():
            raise ArtifactIntegrityError(f"Symlink in artifact bundle: {path}")

    if not path.is_file():
        raise ArtifactIntegrityError(f"Missing regular artifact file: {path}")

    return path


def _read_json(path: Path) -> dict:
    try:
        with path.open(encoding="utf-8") as stream:
            data = json.load(stream)

        if not isinstance(data, dict):
            raise ValueError("Expected an object")

        return data
    except (OSError, ValueError) as exc:
        raise ArtifactIntegrityError(f"Invalid artifact JSON: {path}") from exc


def _write_json(path: Path, data: Mapping) -> None:
    # Use Fetchez's existing atomic-output primitive, not another file publisher.
    from .utils import atomic_output

    with atomic_output(path) as tmp:
        Path(tmp).write_text(canonical_json(data) + "\n", encoding="utf-8")


@dataclass(frozen=True)
class ArtifactFile:
    path: str
    role: str
    size: int
    sha256: str

    def to_dict(self):
        return dict(path=self.path, role=self.role, size=self.size, sha256=self.sha256)


@dataclass(frozen=True)
class ArtifactReceipt:
    """Portable completion record. A receipt is not a scientific validator."""

    cache_key: str
    files: tuple[ArtifactFile, ...]
    artifact_id: str | None = None
    metadata: dict = field(default_factory=dict)

    def __post_init__(self):
        if not isinstance(self.cache_key, str) or not self.cache_key.strip():
            raise ArtifactIntegrityError("Empty cache key")

        if self.artifact_id is not None and not isinstance(self.artifact_id, str):
            raise ArtifactIntegrityError("Invalid artifact identity")

        if not isinstance(self.metadata, dict):
            raise ArtifactIntegrityError("Receipt metadata must be a mapping")

        paths = set()
        primary = 0
        for f in self.files:
            if _relative(f.path) != f.path or f.path == RECEIPT_NAME or f.path in paths:
                raise ArtifactIntegrityError("Duplicate or reserved receipt path")

            paths.add(f.path)
            if not isinstance(f.role, str) or not f.role:
                raise ArtifactIntegrityError("Invalid file role")

            primary += f.role == "primary"
            if type(f.size) is not int or f.size < 0:
                raise ArtifactIntegrityError("Invalid file size")

            if (
                not isinstance(f.sha256, str)
                or len(f.sha256) != 64
                or any(c not in "0123456789abcdef" for c in f.sha256)
            ):
                raise ArtifactIntegrityError("Invalid SHA-256")

        if primary != 1:
            raise ArtifactIntegrityError("Receipt requires exactly one primary file")

        canonicalize(self.metadata)

    @property
    def primary(self) -> ArtifactFile:
        return next(f for f in self.files if f.role == "primary")

    @property
    def receipt_id(self) -> str:
        return make_id("fetchez:artifact-receipt:v1", self.to_dict(), length=32)

    def to_dict(self):
        return dict(
            schema=RECEIPT_SCHEMA,
            cache_key=self.cache_key,
            artifact_id=self.artifact_id,
            metadata=copy.deepcopy(self.metadata),
            files=[f.to_dict() for f in self.files],
        )

    @classmethod
    def from_dict(cls, data):
        try:
            if data["schema"] != RECEIPT_SCHEMA:
                raise ArtifactIntegrityError("Unsupported receipt schema")

            return cls(
                cache_key=data["cache_key"],
                files=tuple(ArtifactFile(**f) for f in data["files"]),
                artifact_id=data.get("artifact_id"),
                metadata=data.get("metadata", {}),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise ArtifactIntegrityError("Malformed artifact receipt") from exc

    @classmethod
    def load(cls, root):
        return cls.from_dict(_read_json(_regular(Path(root), RECEIPT_NAME)))

    @classmethod
    def create(
        cls, root, *, cache_key, primary, companions=(), artifact_id=None, metadata=None
    ):
        """Capture closed files. Companions may be paths or {path: role} mappings."""
        root = Path(root)
        entries = [(primary, "primary")]
        entries.extend(
            companions.items()
            if isinstance(companions, Mapping)
            else ((p, "companion") for p in companions)
        )
        files = []
        for name, role in entries:
            name = _relative(name)
            path = _regular(root, name)
            before = path.stat()
            digest = file_digest(path)
            after = path.stat()
            if (before.st_size, before.st_mtime_ns, before.st_ino) != (
                after.st_size,
                after.st_mtime_ns,
                after.st_ino,
            ):
                raise ArtifactIntegrityError(f"File changed during hashing: {path}")
            files.append(ArtifactFile(name, role, after.st_size, digest))

        return cls(
            cache_key, tuple(files), artifact_id, canonicalize(dict(metadata or {}))
        )

    def verify(self, root, *, integrity="sha256") -> None:
        """Check required files. Size-only mode is explicitly weaker."""
        if integrity not in {"size", "sha256"}:
            raise ValueError("integrity must be size or sha256")

        for f in self.files:
            path = _regular(Path(root), f.path)
            if path.stat().st_size != f.size:
                raise ArtifactIntegrityError(f"Size mismatch: {path}")

            if integrity == "sha256" and file_digest(path) != f.sha256:
                raise ArtifactIntegrityError(f"Checksum mismatch: {path}")

    def write(self, root):
        _write_json(Path(root) / RECEIPT_NAME, self.to_dict())


@dataclass(frozen=True)
class ArtifactBundle:
    root: Path
    receipt: ArtifactReceipt

    @property
    def path(self) -> Path:
        return self.root / self.receipt.primary.path

    def publish(
        self,
        catalog: ArtifactCatalog,
        name: str,
        *,
        owner=None,
        metadata=None,
        conflict="error",
    ) -> Artifact:
        """Register this completed bundle; no implicit cache or file mutation."""
        values = dict(metadata or {})
        values.update(
            cache_key=self.receipt.cache_key,
            artifact_id=self.receipt.artifact_id,
            receipt=str(self.root / RECEIPT_NAME),
            receipt_id=self.receipt.receipt_id,
        )
        return catalog.publish(
            name, self.path, owner=owner, metadata=values, conflict=conflict
        )


class ArtifactWorkspace:
    """Owned temporary directory; exit always cleans up, never commits implicitly."""

    def __init__(self, parent=None, *, prefix=".artifact-"):
        self.parent = None if parent is None else Path(parent)
        self.prefix = prefix
        self.path: Path | None = None

    def __enter__(self):
        if self.path is not None:
            raise RuntimeError("Workspace already active")

        if self.parent is not None:
            self.parent.mkdir(parents=True, exist_ok=True)

        self.path = Path(tempfile.mkdtemp(prefix=self.prefix, dir=self.parent))
        return self

    def __exit__(self, *exc):
        if self.path is not None:
            if self.path.exists():
                shutil.rmtree(self.path)

            self.path = None


Validator = Callable[[ArtifactBundle], Any]


def _validate(bundle: ArtifactBundle, validator: Validator | None):
    if validator is not None and validator(bundle) is False:
        raise ArtifactIntegrityError("Artifact failed domain validation")


class ArtifactCache:
    """Local, locked cache of completed immutable generations.

    No automatic pruning: readers may hold paths to old generations. The root
    is trusted, and all writers must follow the same locking protocol.
    """

    def __init__(self, root, *, timeout=3600, integrity="sha256"):
        self.root = Path(root).resolve()
        self.timeout = timeout
        if integrity not in {"sha256", "size"}:
            raise ValueError("integrity must be size or sha256")

        self.integrity = integrity

    def _key_dir(self, key):
        if not isinstance(key, str) or not key.strip():
            raise ValueError("Cache key must be nonempty")

        # Namespace strings may contain characters invalid in Windows filenames.
        token = make_id("fetchez:artifact-cache:v1", key, length=64).split(":")[-1]
        return self.root / token

    def get(self, key, *, validator=None) -> ArtifactBundle | None:
        """Return None for a missing entry; raise on corruption or validator failure."""
        directory = self._key_dir(key)
        pointer = directory / "current.json"
        if not pointer.exists():
            return None

        data = _read_json(pointer)
        generation = data.get("generation")
        if (
            data.get("schema") != POINTER_SCHEMA
            or data.get("cache_key") != key
            or not isinstance(generation, str)
            or len(generation) != 32
            or any(c not in "0123456789abcdef" for c in generation)
        ):
            raise ArtifactIntegrityError("Invalid cache pointer")

        root = directory / "generations" / generation
        receipt = ArtifactReceipt.load(root)
        if receipt.cache_key != key or receipt.receipt_id != data.get("receipt_id"):
            raise ArtifactIntegrityError("Cache receipt does not match pointer")

        receipt.verify(root, integrity=self.integrity)
        bundle = ArtifactBundle(root, receipt)
        _validate(bundle, validator)
        return bundle

    @contextmanager
    def build(
        self, key, *, validator=None, refresh=False, repair=False, cancelled=None
    ):
        """Lock, recheck, then yield a hit or an owned staging generation.

        Explicit commit required on a miss. repair permits rebuilding invalid
        receipts; refresh requests a new generation even on a valid hit.
        cancelled is an optional zero-argument boolean callback.
        """
        directory = self._key_dir(key)
        directory.mkdir(parents=True, exist_ok=True)
        with FileLock(str(directory / "build.lock"), timeout=self.timeout):
            if cancelled is not None and cancelled():
                raise ArtifactBuildCancelled("Artifact build cancelled")

            hit = None
            if not refresh:
                try:
                    hit = self.get(key, validator=validator)
                except ArtifactIntegrityError:
                    if not repair:
                        raise

            if hit is not None:
                build = ArtifactBuild(
                    self, key, directory, hit, None, validator, cancelled
                )
                try:
                    yield build
                finally:
                    build._active = False
                return

            with ArtifactWorkspace(directory, prefix=".build-") as work:
                build = ArtifactBuild(
                    self, key, directory, None, work.path, validator, cancelled
                )
                try:
                    yield build
                finally:
                    build._active = False


class ArtifactBuildCancelled(RuntimeError):
    pass


class ArtifactBuild:
    """A single cache build; valid only within its cache.build context."""

    def __init__(self, cache, key, directory, bundle, path, validator, cancelled):
        self._cache = cache
        self._key = key
        self._directory = directory
        self._validator = validator
        self._cancelled = cancelled
        self.bundle = bundle
        self.path = bundle.root if bundle is not None else path
        self.hit = bundle is not None
        self._active = True

    def commit(self, *, primary, companions=(), artifact_id=None, metadata=None):
        if not self._active or self.bundle is not None or self.path is None:
            raise RuntimeError("Build is inactive or already completed")

        if self._cancelled is not None and self._cancelled():
            raise ArtifactBuildCancelled("Artifact build cancelled")

        receipt = ArtifactReceipt.create(
            self.path,
            cache_key=self._key,
            primary=primary,
            companions=companions,
            artifact_id=artifact_id,
            metadata=metadata,
        )
        _validate(ArtifactBundle(self.path, receipt), self._validator)
        # Reject undeclared files, including any created by a validator.
        declared = {f.path for f in receipt.files}
        actual = set()
        for p in self.path.rglob("*"):
            if p.is_symlink() or not (p.is_dir() or stat.S_ISREG(p.stat().st_mode)):
                raise ArtifactIntegrityError(f"Unsupported bundle member: {p}")

            if p.is_file():
                if p.stat().st_nlink > 1:
                    raise ArtifactIntegrityError(f"Hard-linked bundle member: {p}")

                actual.add(p.relative_to(self.path).as_posix())
        if actual != declared:
            raise ArtifactIntegrityError(
                f"Undeclared bundle files: {actual - declared}"
            )

        receipt.verify(self.path)
        receipt.write(self.path)
        generation = uuid.uuid4().hex
        generations = self._directory / "generations"
        generations.mkdir(exist_ok=True)
        destination = generations / generation
        # Move the complete directory on the same filesystem, then commit the
        # pointer. An interruption can leave an orphan but never a partial hit.
        os.replace(self.path, destination)
        if self._cancelled is not None and self._cancelled():
            raise ArtifactBuildCancelled("Artifact build cancelled")

        _write_json(
            self._directory / "current.json",
            dict(
                schema=POINTER_SCHEMA,
                cache_key=self._key,
                generation=generation,
                receipt_id=receipt.receipt_id,
            ),
        )

        self.bundle = ArtifactBundle(destination, receipt)

        return self.bundle


def artifact_owner(component) -> str | None:
    """Resolve the execution owner of an artifact-producing component.

    Prefer the component's recipe instance identity, falling back to
    its registered name for components instantiated outside a recipe.

    Ownership identifies the producing component within an execution,
    not the semantic identity or filesystem ownership of an artifact.
    """
    if component is None:
        return None

    if isinstance(component, str):
        return component or None

    for attribute in ("instance_id", "name"):
        value = getattr(component, attribute, None)

        if value is not None and str(value).strip():
            return str(value)

    return None
