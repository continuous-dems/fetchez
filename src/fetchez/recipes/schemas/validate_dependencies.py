#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
fetchez.recipes.schemas.validate_dependencies
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Schema to validate module and hook dependencies.
Checks for missing dependencies from specific Modules and Hooks.

:copyright: (c) 2010-2026 Regents of the University of Colorado
:license: MIT, see LICENSE for more details.
"""

from fetchez.registry import ModuleRegistry
from fetchez.registry import HookRegistry

from .base import BaseSchema


class CheckDependencies(BaseSchema):
    name = "validate-dependencies"
    meta_desc = "validate the recipe for module and hook dependencies."
    default_strict = True

    def __init__(self, **kwargs):
        super().__init__(**kwargs)

    def validate(self, config):
        """Validates the recipe for module and hook dependencies.

        Returns:
          bool: True if valid, False if errors exist.
          list: List of error messages.
        """

        ModuleRegistry.load_all()
        HookRegistry.load_all()

        # Validate Modules
        for mod in config.get("modules", []):
            mod_name = mod.get("module")

            for hook in mod.get("hooks", []):
                h_name = hook.get("name")
                HookCls = HookRegistry.get_class(h_name)

                # Dependency Check
                if hasattr(HookCls, "_validate_deps"):
                    passed, msg = HookCls()._validate_deps()
                    if not passed:
                        self.errors.append(
                            f"[{mod_name} -> {h_name}] Missing Dependency: {msg}"
                        )

        # Validate Global Hooks
        # global_hook_counts = {}
        for hook in config.get("global_hooks", []):
            h_name = hook.get("name")
            HookCls = HookRegistry.get_class(h_name)

            # Dependency Check
            if hasattr(HookCls, "_validate_deps"):
                passed, msg = HookCls()._validate_deps()
                if not passed:
                    self.errors.append(
                        f"[Global -> {h_name}] Missing Dependency: {msg}"
                    )
