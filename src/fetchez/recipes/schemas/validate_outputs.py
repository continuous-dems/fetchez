#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
fetchez.recipes.schemas.validate_outputs
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Checks hook outputs.

:copyright: (c) 2010-2026 Regents of the University of Colorado
:license: MIT, see LICENSE for more details.
"""

from pathlib import Path

from fetchez.registry import ModuleRegistry
from fetchez.registry import HookRegistry

from .base import BaseSchema


class CheckOutputs(BaseSchema):
    name = "validate-outputs"
    meta_desc = "validate the recipe outputs."
    default_strict = False

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

    def validate(self, config):
        """Validates the recipe for output collisions.

        Returns:
          bool: True if valid, False if errors exist.
          list: List of error messages.
        """

        ModuleRegistry.load_all()
        HookRegistry.load_all()

        claimed_outputs = set()

        def check_output_collision(hook_dict, context_name):
            """Helper to check if a hook is clobbering an existing file."""

            out_file = hook_dict.get("args", {}).get("output")
            if out_file:
                if Path(out_file) in claimed_outputs:
                    self.errors.append(
                        f"[{context_name}] Output Collision: Multiple hooks are attempting to write to '{out_file}'."
                    )
                claimed_outputs.add(Path(out_file))

        # Validate Modules
        for mod in config.get("modules", []):
            mod_name = mod.get("module")
            for hook in mod.get("hooks", []):
                check_output_collision(hook, f"Module: {mod_name}")

        for hook in config.get("global_hooks", []):
            check_output_collision(hook, "Global Hooks")
