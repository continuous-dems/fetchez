#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
fetchez.recipes.schemas.validate_params
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Validate recipe component arguments against the same registry metadata used
by the Fetchez CLI. This is an advisory schema by default because components
may accept additional dynamically forwarded keyword arguments.

:copyright: (c) 2010-2026 Regents of the University of Colorado
:license: MIT, see LICENSE for more details.
"""

from collections.abc import Mapping

from fetchez.registry import HookRegistry, ModuleRegistry

from .base import BaseSchema


class CheckParams(BaseSchema):
    name = "validate-parameters"
    meta_desc = (
        "Check module and hook arguments against registered CLI argument metadata."
    )
    default_strict = False

    def validate(self, config):
        """Report arguments absent from the registry's ``cli_args`` metadata.

        ``PluginRegistry`` builds ``cli_args`` with ``get_class_arguments``.
        Keeping that logic in the registry ensures CLI discovery and schema
        validation use the same parameter vocabulary.

        Missing components are the responsibility of ``validate-components``;
        this schema reports only potential argument problems.
        """
        ModuleRegistry.load_all()
        HookRegistry.load_all()

        module_meta = ModuleRegistry.get_registry()
        hook_meta = HookRegistry.get_registry()

        def check_args(definition, registry, context, *, name_key, framework_args=()):
            if not isinstance(definition, Mapping):
                return

            name = definition.get(name_key)
            metadata = registry.get(name)
            if metadata is None:
                # validate-components handles nonexistent component names.
                return

            args = definition.get("args") or {}
            if not isinstance(args, Mapping):
                self.errors.append(f"[{context}] Expected 'args' to be a mapping")
                return

            supported = metadata.get("cli_args")
            if not isinstance(supported, Mapping):
                # Without argument metadata, no authoritative comparison is possible.
                return

            allowed = set(supported) | set(framework_args)
            for key in args:
                if key not in allowed:
                    self.errors.append(f"[{context}] Possibly invalid parameter: {key}")

        for module in config.get("modules", []):
            if not isinstance(module, Mapping):
                continue
            name = module.get("module")
            check_args(
                module,
                module_meta,
                str(name),
                name_key="module",
                # Fetchez handles module weights as a generic recipe option.
                framework_args=("weight",),
            )
            for hook in module.get("hooks", []):
                if isinstance(hook, Mapping):
                    check_args(
                        hook,
                        hook_meta,
                        f"{name} -> {hook.get('name')}",
                        name_key="name",
                    )

        for hook in config.get("global_hooks", []):
            if isinstance(hook, Mapping):
                check_args(hook, hook_meta, str(hook.get("name")), name_key="name")
