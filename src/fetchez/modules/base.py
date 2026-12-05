#!/usr/bin/env python
# -*- coding: utf-8 -*-

"""
fetchez.modules.base
~~~~~~~~~~~~~~~~~~~~~~

This holds the FetchModule super class

:copyright: (c) 2010-2026 Regents of the University of Colorado
:license: MIT, see LICENSE for more details.
"""

import os
import time
import logging
import urllib.parse
import json
import hashlib
import tempfile
import inspect
from pathlib import Path
from math import floor
from typing import List, Dict, Any, Mapping

from fetchez import spatial
from fetchez.entry import serialize_entry, deserialize_entry
from fetchez import utils
from fetchez.core import DEFAULT_TRIES, Fetch, FetchCancelled

logger = logging.getLogger(__name__)


class FetchModule:
    """Base class for all Fetchez data modules."""

    # --- Registry Metadata (Override these in subclasses) ---
    name = "base_module"
    meta_category = "Generic"
    meta_desc = "Base module class."
    meta_agency = "Unknown"
    meta_tags: List[Any] = []
    meta_aliases: List[Any] = []
    meta_urls: Dict[Any, Any] = {}

    # The kinds of data entries this module can provide.
    meta_provides: List[Any] = []

    cache_discovery = True

    def __init__(
        self,
        src_region=None,
        hook=None,
        outdir=None,
        min_year=None,
        max_year=None,
        weight=1.0,
        uncertainty=0.0,
        params=None,
        use_cache=True,
        overwrite=False,
        refresh=False,
        **kwargs,
    ):
        self.wgs_region = None
        self.context = None
        self.instance_id = None

        self.region = src_region.copy() if src_region is not None else None

        if self.region is None:
            self.region = spatial.Region(
                -180,
                180,
                -90,
                90,
                srs="EPSG:4326",
            )
        elif not self.region.valid_p():
            raise ValueError(f"Invalid source region: {self.region}")

        self.wgs_region = self.region.copy()
        self.wgs_region.srs = self.wgs_region.srs or "EPSG:4326"

        try:
            self.wgs_region.warp(dst_srs="EPSG:4326")
        except Exception as exc:
            raise ValueError(
                f"Unable to normalize fetch region to WGS84: {self.region}"
            ) from exc

        self.outdir = outdir
        self.params = params or {}
        self.status = 0
        self.results = []
        # use_cache controls reuse of discovered entries.
        # overwrite controls replacement of acquired data.
        # Custom acquisition implementations should respect the
        # latter independently of the former.
        # refresh updates the cache from the modules run()
        self.use_cache = use_cache
        self.overwrite = overwrite
        self.refresh = refresh
        # A module sets this when discovery failed without raising (for
        # example an API outage). The results are then not an answer and
        # `_cached_run` will not cache them.
        self._discovery_failed = False

        # Store the normalized invocation configuration used for module identity.
        region_config = None
        if src_region:
            if type(src_region).__name__ == "Region":
                region_config = {
                    "__type__": "Region",
                    "w": src_region.w,
                    "e": src_region.e,
                    "s": src_region.s,
                    "n": src_region.n,
                    "srs": src_region.srs,
                }
            else:
                region_config = list(src_region)

        # Store the parameters used to invoke this module for hashing

        self._init_kwargs = {
            "region": region_config,
            "min_year": min_year,
            "max_year": max_year,
            "weight": weight,
            "uncertainty": uncertainty,
            "params": self.params,
            **self._inspect_locals_from_subs(),
            **kwargs,
        }

        if self.outdir is None:
            self._outdir = str(Path.cwd().resolve() / self.name)
        else:
            self._outdir = str(Path(self.outdir).resolve() / self.name)

        self.stream_kwargs = {
            k: v for k, v in kwargs.items() if k not in ["datatype", "data_type"]
        }

        self.min_year = utils.int_or(min_year)
        self.max_year = utils.int_or(max_year)
        self.weight = utils.float_or(weight, 1.0)
        self.uncertainty = utils.float_or(uncertainty, 0.0)

        # Default Headers (Can be overridden in subclass)
        self.headers = {"User-Agent": "fetchez/0.5.0"}

        self.internal_hooks = []
        self.external_hooks = hook if hook else []

        self.silent = logger.getEffectiveLevel() > logging.INFO

        self._original_run = self.run
        self.run = self._cached_run

    def __getstate__(self):
        state = self.__dict__.copy()
        state["context"] = None
        return state

    @property
    def hooks(self):
        """Combine internal and external hooks in the correct execution order."""

        return self.internal_hooks + self.external_hooks

    def add_hook(self, hook_obj):
        """Add a hook instance at runtime."""

        if hasattr(hook_obj, "run"):
            self.external_hooks.append(hook_obj)
        else:
            logger.warning(
                f"Hook {hook_obj} does not appear to be a valid FetchHook class."
            )

    def clear_hooks(self):
        self.internal_hooks = []
        self.external_hooks = []

    def _inspect_locals_from_subs(self):
        """Capture the effective arguments of the outermost subclass __init__."""

        frame = inspect.currentframe().f_back
        target_frame = None

        try:
            while frame:
                frame_locals = frame.f_locals

                if frame_locals.get("self") is not self:
                    break

                if frame.f_code.co_name == "__init__":
                    target_frame = frame

                frame = frame.f_back

            if target_frame is None:
                return {}

            arg_info = inspect.getargvalues(target_frame)

            result = {}

            for name in arg_info.args:
                if name != "self" and name in arg_info.locals:
                    result[name] = arg_info.locals[name]

            # Include **kwargs flattened into the invocation configuration.
            if arg_info.keywords:
                extra = arg_info.locals.get(arg_info.keywords, {})
                if isinstance(extra, dict):
                    result.update(extra)

            return result

        finally:
            del frame
            del target_frame

    def run(self):
        """Override this method in a subclass to populate `self.results`."""

        raise NotImplementedError("Subclasses must implement the `run` method.")

    # =============================================================================
    # MODULE IDENTITY / CACHE
    # =============================================================================

    # Runtime/configuration fields which should not participate in module identity.
    #
    # These describe execution state or the execution environment rather than
    # the requested module operation.
    _MODULE_ID_IGNORED = frozenset(
        {
            "outdir",
            "hooks",
            "results",
            "status",
            "use_cache",
            "overwrite",
            "refresh",
        }
    )

    _MODULE_ID_DEFAULTS: Dict[str, Any] = {
        "region": None,
        "min_year": None,
        "max_year": None,
        "weight": 1.0,
        "uncertainty": 0.0,
        "params": {},
    }

    @classmethod
    def _constructor_defaults(cls):
        defaults = {}

        for name, parameter in inspect.signature(cls.__init__).parameters.items():
            if name == "self":
                continue

            if parameter.kind in {
                inspect.Parameter.VAR_POSITIONAL,
                inspect.Parameter.VAR_KEYWORD,
            }:
                continue

            if parameter.default is not inspect.Parameter.empty:
                defaults[name] = parameter.default

        return defaults

    @classmethod
    def _canonicalize_module_value(cls, value: Any) -> Any:
        """Convert a value into a deterministic JSON-safe representation."""
        if value is None or isinstance(value, (str, int, float, bool)):
            return value

        if isinstance(value, Path):
            return str(value)

        if type(value).__name__ == "Region":
            return {
                "__type__": "Region",
                "w": value.w,
                "e": value.e,
                "s": value.s,
                "n": value.n,
                "srs": value.srs,
            }

        if isinstance(value, Mapping):
            return {
                str(key): cls._canonicalize_module_value(val)
                for key, val in sorted(value.items(), key=lambda item: str(item[0]))
            }

        if isinstance(value, (list, tuple)):
            return [cls._canonicalize_module_value(item) for item in value]

        if isinstance(value, (set, frozenset)):
            values = [cls._canonicalize_module_value(item) for item in value]
            return sorted(
                values,
                key=lambda item: json.dumps(
                    item, sort_keys=True, separators=(",", ":")
                ),
            )

        # Never allow repr() of arbitrary objects to introduce process-specific
        # memory addresses into identity.
        return {"__type__": (f"{type(value).__module__}.{type(value).__qualname__}")}

    @classmethod
    def canonical_module_config_from_kwargs(
        cls,
        **kwargs: Any,
    ) -> Dict[str, Any]:
        """Return canonical module configuration from constructor arguments."""
        config = dict(kwargs)

        # Historical alias normalization.
        if "data_type" in config and "datatype" in config:
            config.pop("datatype", None)
        elif "datatype" in config:
            config["data_type"] = config.pop("datatype")

        # Execution-only settings.
        for key in cls._MODULE_ID_IGNORED:
            config.pop(key, None)

        # Normalize region alias.

        region = config.pop("src_region", None)
        if region is None:
            region = config.pop("region", None)

        if region is not None:
            if type(region).__name__ == "Region":
                config["region"] = {
                    "__type__": "Region",
                    "w": region.w,
                    "e": region.e,
                    "s": region.s,
                    "n": region.n,
                    "srs": region.srs,
                }
            elif isinstance(region, Mapping) and region.get("__type__") == "Region":
                # Already canonicalized.
                config["region"] = dict(region)
            else:
                config["region"] = list(region)

        defaults = {
            **cls._MODULE_ID_DEFAULTS,
            **cls._constructor_defaults(),
        }

        # Remove values equivalent to canonical defaults.
        for key, default in defaults.items():
            if key in config and config[key] == default:
                config.pop(key)

        config["name"] = cls.name

        return cls._canonicalize_module_value(config)

    def canonical_module_config(self) -> Dict[str, Any]:
        """Return canonical configuration for this module invocation."""
        return self.canonical_module_config_from_kwargs(**self._init_kwargs)

    @classmethod
    def _module_id_from_config(cls, config: Mapping[str, Any]) -> str:
        payload = {
            "module": f"{cls.__module__}.{cls.__qualname__}",
            "config": config,
        }

        state = json.dumps(
            payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=True,
        )

        return hashlib.sha256(state.encode("utf-8")).hexdigest()

    def _update_module_config(self, **kwargs):
        self._init_kwargs.update(kwargs)

    def module_id(self) -> str:
        """Return a deterministic ID for this module invocation."""
        return self._module_id_from_config(self.canonical_module_config())

    @classmethod
    def module_id_from_kwargs(cls, **kwargs):
        return cls._module_id_from_config(
            cls.canonical_module_config_from_kwargs(**kwargs)
        )

    def _generate_cache_key(self) -> str:
        """Return the module identity used by the persistent API cache."""
        return self.module_id()

    def _cached_run(self):
        """Intercepts run() to check the cache before querying remote APIs."""

        self._discovery_failed = False
        if not self.use_cache or not self.cache_discovery:
            return self._original_run()

        cache_dir = Path(self._outdir) / ".fetchez_cache"
        if not cache_dir.exists():
            cache_dir.mkdir(parents=True, exist_ok=True)

        cache_key = self._generate_cache_key()
        cache_file = Path(cache_dir) / f"{self.name}_{cache_key}.json"

        if cache_file.exists() and not self.refresh:
            try:
                file_age_days = floor(
                    (time.time() - cache_file.stat().st_mtime) / 86400
                )
                if file_age_days > 14:
                    logger.info(
                        f"[{self.name}] Reusing cached API response from {file_age_days} days ago."
                    )

                with open(cache_file, "r", encoding="utf-8") as f:
                    cached_results = [
                        deserialize_entry(entry) for entry in json.load(f)
                    ]

                # Empty cache_results are useful, not sure if we should re-generate...
                # if cached_results:
                # Rehydrate relative paths to absolute paths for the current environment
                for entry in cached_results:
                    dst_fn = entry.get("dst_fn")
                    if dst_fn:
                        dst_fn = Path(dst_fn)
                        if not dst_fn.is_absolute():
                            dst_fn = Path(Path(self._outdir) / dst_fn)
                        entry["dst_fn"] = str(dst_fn.resolve())

                self.results = cached_results
                logger.debug(
                    f"[{self.name}] Loaded {len(self.results)} results from cache."
                )
                return self
            # logger.info(f"[{self.name}] Cached results are empty, creating a new one.")
            except Exception as e:
                logger.warning(f"[{self.name}] Cache corrupted, ignoring: {e}")

        # Cache file didn't exist, so we create a new one here.
        if self.refresh:
            logger.debug(
                "[%s] Refreshing discovery snapshot.",
                self.name,
            )
        else:
            logger.debug(
                "[%s] Querying remote API.",
                self.name,
            )
        self._original_run()

        if getattr(self, "_discovery_failed", False):
            logger.debug(f"[{self.name}] Discovery failed; results not cached.")
            return self

        tmp_path = None

        try:
            portable_results = []

            for entry in self.results:
                portable_entry = entry.copy()

                if portable_entry.get("dst_fn"):
                    try:
                        portable_entry["dst_fn"] = Path(
                            portable_entry["dst_fn"]
                        ).relative_to(Path(self._outdir))
                    except ValueError:
                        pass

                portable_results.append(serialize_entry(portable_entry))

            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=cache_dir,
                prefix=f".{cache_file.name}.",
                suffix=".tmp",
                delete=False,
            ) as tmp_file:
                tmp_path = Path(tmp_file.name)

                json.dump(
                    portable_results,
                    tmp_file,
                    indent=2,
                    allow_nan=False,
                )
                tmp_file.flush()
                os.fsync(tmp_file.fileno())

            os.replace(tmp_path, cache_file)
            tmp_path = None

            logger.debug(f"[{self.name}] Saved API results to cache.")

        except Exception as e:
            logger.warning(f"[{self.name}] Failed to save cache: {e}")

            if tmp_path is not None:
                try:
                    tmp_path.unlink()
                except FileNotFoundError:
                    pass
                except OSError as cleanup_error:
                    logger.debug(
                        f"Unable to remove temporary cache file "
                        f"{tmp_path}: {cleanup_error}"
                    )

        return self

    def make_fetch(self, url, **kwargs):
        execution = self.context.execution if self.context else None

        return Fetch(
            url,
            cancel_event=execution.cancel_event if execution else None,
            **kwargs,
        )

    def fetch_entry(
        self,
        entry,
        check_size=True,
        retries=DEFAULT_TRIES,
        verbose=True,
    ):
        """Acquire or materialize a single discovered data entry.

        The default implementation supports ordinary HTTP(S), FTP, and
        local file resources using :class:`fetchez.core.Fetch`.

        Subclasses may override this method to implement custom acquisition
        mechanisms, such as authenticated downloads, remote subsetting,
        server-side processing, or dynamically generated datasets.

        Acquisition is executed after discovery and manifest hooks, and
        before file and stream processing hooks. Entries may originate
        from a persistent discovery cache, so custom acquisition should
        not depend on transient state created during ``run()``.

        Args:
            entry (dict):
                The discovered entry to acquire. Normally contains
                ``url``, ``dst_fn``, ``data_type``, and metadata.
                Additional serializable fields may describe custom
                acquisition operations.
            check_size (bool):
                Whether to perform size or basic output integrity checks.
                Implementations may perform additional format-specific
                validation regardless of this setting.
            retries (int):
                Maximum number of acquisition attempts where retrying
                is supported by the acquisition mechanism.
            verbose (bool):
                Whether to display acquisition progress.

        Returns:
            int:
                Zero on successful acquisition or successful reuse of
                an existing artifact.

        Raises:
            FetchError:
                If the resource cannot be successfully acquired or
                validated.
            FetchCancelled:
                If acquisition is cancelled.

        Notes:
            Custom implementations should:

            - Materialize the requested resource at ``entry["dst_fn"]``,
              unless implementing an explicitly supported nonlocal
              acquisition mechanism.
            - Respect ``self.overwrite`` when deciding whether to reuse
              or replace an existing artifact. ``self.use_cache`` controls
              discovery caching only.
            - Reuse valid existing artifacts without unnecessary network
              requests when overwrite is disabled.
            - Acquire into temporary output and atomically publish the
              completed artifact. Existing valid artifacts must not be
              removed or corrupted by failed or cancelled acquisitions.
            - Use destination-specific locking where concurrent workers
              may acquire the same resource.
            - Check ``self.context.cancelled`` when a context is available,
              particularly during long-running operations and before
              publishing output.
            - Propagate ``FetchCancelled`` without converting cancellation
              into an ordinary acquisition failure.
            - Return zero and set ``entry["status"] = 0`` only after
              successful acquisition or validated reuse.
            - Raise an exception on failure rather than reporting success
              for an incomplete or invalid artifact.
            - Preserve entry identity and discovery metadata, supplementing
              metadata with acquisition information where appropriate.

            This method may be called concurrently for different entries.
            Implementations using clients with shared mutable state must
            provide appropriate synchronization.

            The ``fetchez.utils.atomic_output`` context manager is
            recommended for atomic file publication. The ``make_fetch()``
            helper constructs a Fetch instance associated with the current
            execution cancellation event.
        """
        parsed_url = urllib.parse.urlparse(entry["url"])

        fetch = self.make_fetch(
            entry["url"],
            headers=self.headers,
            auth=getattr(self, "auth", None),
        )

        try:
            with fetch.session:
                if parsed_url.scheme == "ftp":
                    status = fetch.fetch_ftp_file(
                        entry["dst_fn"],
                        overwrite=self.overwrite,
                    )
                else:
                    status = fetch.fetch_file(
                        entry["dst_fn"],
                        overwrite=self.overwrite,
                        check_size=check_size,
                        tries=retries,
                        verbose=verbose,
                    )

            entry["status"] = status
            return status

        except FetchCancelled:
            raise

        except Exception:
            entry["status"] = -1
            raise

    def add_entry_to_results(self, url: str, dst_fn: str, data_type: Any, **kwargs):
        """Add fetch entries to `results`.

        At minimum, `url`, `dst_fn` and `data_type` are required.
        Any additional keyword arguments will be added to the entry dictionary.
        """

        if utils.str_or(dst_fn):
            # Only join with outdir if dst_fn isn't already an absolute path
            if not Path(dst_fn).is_absolute():
                dst_fn = str(Path(self._outdir) / dst_fn)

        entry = {"url": str(url), "dst_fn": str(dst_fn), "data_type": data_type}

        if hasattr(self, "stream_kwargs"):
            entry.update(self.stream_kwargs)

        # Intercept standard spatial metadata fields
        standard_metadata = {
            "name": self.name,  # Module name (e.g., 'tnm', 'copernicus')
            "title": kwargs.pop("title", "Unknown"),
            "source": getattr(self, "meta_agency", "Unknown"),
            "date": kwargs.pop("date", "Unknown"),
            "data_type": data_type,
            "resolution": kwargs.pop(
                "resolution", getattr(self, "meta_resolution", "Unknown")
            ),
            "hdatum": kwargs.pop("hdatum", "Unknown"),
            "vdatum": kwargs.pop("vdatum", "Unknown"),
            "url": str(url),
        }
        entry_metadata = kwargs.pop("metadata", {})
        standard_metadata.update(entry_metadata)
        entry["metadata"] = standard_metadata

        entry.update(kwargs)
        self.results.append(entry)


# =============================================================================
# Core/Test Modules
# =============================================================================
class HttpDataset(FetchModule):
    """Fetch an HTTP/HTTPS file directly from a URL."""

    name = "url_fetcher"
    meta_category = "Generic"
    meta_desc = "Fetch a file directly from a URL."
    meta_resolution = "N/A"
    meta_license = "N/A"

    def __init__(self, url=None, **kwargs):
        super().__init__(**kwargs)
        self.url = url

    def run(self):
        if self.url:
            self.add_entry_to_results(self.url, Path(self.url).name, "https")


# class Scratch(FetchModule):
#     """Scratch module that populates results directly from arguments."""

#     name = "scratch"
#     meta_category = "Reference"
#     meta_desc = "Testing module that injects direct arguments into the pipeline."
#     meta_resolution = "N/A"
#     meta_license = "N/A"

#     def __init__(self, url=None, path=None, datatype=None, **kwargs):
#         super().__init__(**kwargs)
#         self.url = url
#         self.path = path
#         self.datatype = datatype

#     def run(self):
#         if self.url and self.path and self.datatype:
#             self.add_entry_to_results(self.url, self.path, self.datatype)
