#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
fetchez.recipes.schemas.base
~~~~~~~~~~~~~~

Generic Schema Registry for the Fetchez Recipe Engine.
Allows external domains (like Globato) to register
custom recipe validations.

:copyright: (c) 2010-2026 Regents of the University of Colorado
:license: MIT, see LICENSE for more details.
"""

import logging
from fetchez.utils.misc import str2bool

logger = logging.getLogger(__name__)


class BaseSchema:
    """The generic base class for all recipe schemas."""

    name = "base"
    default_strict = True

    def __init__(self, strict=None, **kwargs):
        self.strict = self.default_strict if strict is None else str2bool(strict)
        self.kwargs = kwargs
        self.errors = []

    def validate(self, config):
        """Subclasses must override this to inject their domain-specific rules.
        Append any error strings to self.errors.
        """

        pass

    def run(self, config):
        """executes the validation and returns the standardized output."""

        self.errors = []  # Reset state on run
        self.validate(config)
        return not self.errors, list(self.errors)
