#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
fetchez.hooks.focus
~~~~~~~~~~~~~~~~~~~

Pipeline control hooks for artifact focus.

:copyright: (c) 2010-2026 Regents of the University of Colorado
:license: MIT, see LICENSE for more details.
"""

import logging
from fetchez.hooks import FetchHook
from fetchez.utils import str2bool
from fetchez.utils.artifacts import artifact_owner, paths

logger = logging.getLogger(__name__)


class FocusSink(FetchHook):
    """Shrinks the pipeline entries down to the output of a specific Sink/Hook.
    Subsequent Post-Hooks will only act on these generated artifacts.

    The target hook must adhere to the 'Artifact Protocol' by registering
    its outputs in `entry['artifacts'][hook_name] = output_path`.

    That output_path then becomes the entry['dst_fn']

    If the target cannot be resolved, try the optional fallback artifact.
    If neither resolves, preserve the original entries unless required is true.
    Resolution uses registered paths and ownership, not filesystem checks.

    Usage:
      --hook focus-sink:target=blended_checkpoint
      --hook focus-sink:target=river_stack,fallback=multi_stack,required=true
    """

    name = "focus-sink"
    meta_desc = "Focus the pipeline to an 'artifact'"
    meta_stage = "collection"  # post
    meta_category = "pipeline"
    meta_aliases = ["focus_sink"]
    meta_effects = ["modifies-entries", "modifies-artifact", "filters-entries"]

    def __init__(self, target=None, fallback=None, required=False, **kwargs):
        super().__init__(**kwargs)
        self.target = target
        self.fallback = fallback
        self.required = str2bool(required)
        if self.required is None:
            raise ValueError(
                f"The required argument must indicate True or False, got {required}"
            )

    def run(self, entries):
        if not self.target:
            if self.required:
                raise ValueError("focus-sink: no target specified.")

            logger.warning("No target specified. Ignoring.")
            return entries

        focused = self._resolve_target(entries, self.target)
        if focused:
            return focused

        if self.fallback and self.fallback != self.target:
            focused = self._resolve_target(entries, self.fallback)
            if focused:
                logger.info(
                    "Artifact target %r unavailable; using fallback %r.",
                    self.target,
                    self.fallback,
                )
                return focused

        message = (
            f"focus-sink: no artifacts found with resolvable ownership "
            f"for target {self.target!r}"
        )
        if self.fallback:
            message += f" or fallback {self.fallback!r}"

        if self.required:
            raise RuntimeError(message)

        logger.warning("%s; passing original entries onward.", message)
        return entries

    def _resolve_target(self, entries, target):
        """Return focused entries for one artifact name, or an empty list."""
        new_entries = []
        seen_paths = set()
        owners = {}
        for mod, _entry in entries:
            owner = artifact_owner(mod)
            if owner is not None:
                owners.setdefault(owner, mod)

        # A recipe plan can resolve producers even after their source entries
        # have been removed from the active collection.
        plan = getattr(getattr(self, "context", None), "plan", None)
        plan_modules = getattr(plan, "modules_by_id", None)
        if isinstance(plan_modules, dict):
            for owner, module in plan_modules.items():
                owners.setdefault(owner, module)

        def append(mod, path, artifacts=None, artifact=None):
            path = str(path)

            if path in seen_paths:
                return

            seen_paths.add(path)

            focused = {
                "url": f"file://{path}",
                "dst_fn": path,
                "status": 0,
                "data_type": f"{target}_artifact",
                "artifacts": (artifacts if artifacts is not None else {target: path}),
            }

            if artifact is not None:
                focused["artifact_name"] = artifact.name
                focused["artifact_owner"] = artifact.owner

            new_entries.append((mod, focused))

        # Retain entry-level ownership and metadata for legacy producers.
        for mod, entry in entries:
            artifacts = entry.get("artifacts") or {}
            for path in paths(artifacts.get(target)):
                append(mod, path, artifacts)

        # Catalog artifacts survive filtering or replacement of entry lists.
        catalog = getattr(getattr(self, "context", None), "artifacts", None)

        if catalog is not None:
            for artifact in catalog.find(target):
                if str(artifact.path) in seen_paths:
                    continue

                # Prefer an explicitly identified source module.
                mod = owners.get(artifact.owner) if artifact.owner is not None else None

                # Otherwise use the designated runtime owner.
                if mod is None:
                    mod = getattr(self.context, "scratch", None)

                    if mod is None:
                        logger.warning(
                            "Cannot focus artifact %r: no runtime "
                            "Scratch owner is available.",
                            artifact.name,
                        )
                        continue

                    if artifact.owner is not None:
                        logger.warning(
                            "Artifact %r declares unknown producer %r; "
                            "using Scratch for runtime ownership.",
                            artifact.name,
                            artifact.owner,
                        )

                append(mod, artifact.path, artifact=artifact)

        if new_entries:
            logger.debug(
                "Shrunk pipeline to %d %r artifacts.", len(new_entries), target
            )
        return new_entries


class StashEntries(FetchHook):
    name = "stash-entries"
    meta_desc = "Save the current pipeline state for branching"
    meta_stage = "collection"
    meta_stages = ("manifest", "collection", "finalize")
    meta_category = "pipeline"
    meta_aliases = ["stash_entries"]
    meta_effects = ["consumes-entries", "modifies-entries"]

    def __init__(self, key="default", **kwargs):
        super().__init__(**kwargs)
        self.key = key

    def run(self, entries):
        self.context.stashes.save(self.key, entries)
        logger.debug(f"Stashed {len(entries)} entries under key '{self.key}'.")
        return entries


class RestoreEntries(FetchHook):
    name = "restore-entries"
    meta_desc = "Restore a previously saved pipeline stash"
    meta_stage = "collection"
    meta_stages = ("manifest", "collection", "finalize")
    meta_category = "pipeline"
    meta_aliases = ["restore_entries"]
    meta_effects = ["modifies-entries", "creates-entries"]

    def __init__(self, key="default", merge=False, **kwargs):
        super().__init__(**kwargs)
        self.key = key
        self.merge = str(merge).lower() in ("true", "1", "t", "yes")

    def run(self, entries):
        if not self.context.stashes.has(self.key):
            logger.warning(
                "Entry stash %r not found. Ignoring.",
                self.key,
            )
            return entries

        restored = self.context.stashes.get(self.key)

        if self.merge:
            logger.debug(
                f"Merged {len(restored)} stashed entries from '{self.key}' into pipeline."
            )
            return entries + restored

        logger.debug(f"Restored pipeline to {len(restored)} entries from '{self.key}'.")
        return restored
