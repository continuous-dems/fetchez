"""
fetchez.modules.remote_subset
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Acquire native-grid spatial subsets of static HTTP raster resources.
"""

import logging
import math
import operator
import re
import time
from pathlib import Path
from urllib.parse import urlsplit

import filelock

from fetchez import utils
from fetchez.spatial import Region
from fetchez.entry import set_contribution_id
from fetchez.utils.identity import make_id
from fetchez.core import (
    DEFAULT_TRIES,
    FetchCancelled,
    FetchError,
    HttpFile,
    R_HEADERS,
    gdal_vsi_path,
)
from fetchez.modules.base import FetchModule

logger = logging.getLogger(__name__)


def _subset_id(spec):
    return make_id("fetchez:remote_subset", spec, length=64)


class RemoteSubset(FetchModule):
    """Acquire a native-grid subset as a local GeoTIFF.

    No full-download fallback is performed.

    Coordinates must be sample centers in degrees; variable order is (y, x).
    ``periodic_x`` enables seam handling for a complete global longitude axis.
    ``cache_redirects`` is for trusted public URLs only.
    """

    name = "remote_subset"
    meta_category = "Generic"
    meta_desc = "Acquire geographic subsets of static remote scientific grids."
    meta_tags = ["raster", "netcdf", "hdf5", "subset"]
    meta_resolution = "Variable"
    meta_license = "Varies"
    cache_discovery = False

    def __init__(
        self,
        url=None,
        variable=None,
        x="longitude",
        y="latitude",
        periodic_x=False,
        source_name="subset",
        source_version=None,
        datatype="raster",
        cache_redirects=False,
        block_size=16 * 1024,
        cache_size=8 * 1024**2,
        chunk_cache_size=64 * 1024**2,
        max_cells=20_000_000,
        timeout=10,
        read_timeout=60,
        range_tries=3,
        backend="hdf5",
        band=1,
        buffer=None,
        **kwargs,
    ):
        if "access" in kwargs:
            raise ValueError(
                "Remove the access argument; remote_subset only supports remote acquisition"
            )

        if kwargs.get("src_region") is None:
            raise ValueError("remote_subset requires an explicit source region")

        super().__init__(**kwargs)
        if not url or urlsplit(url).scheme not in ("http", "https"):
            raise ValueError("An HTTP(S) source URL is required")

        if backend not in ("hdf5", "raster"):
            raise ValueError("backend must be hdf5 or raster")

        if backend == "hdf5" and not variable:
            raise ValueError("variable is required for hdf5")

        if backend == "raster" and (variable is not None or periodic_x):
            raise ValueError(
                "Raster backend supports band selection, not variable or periodic_x"
            )

        self.backend = backend
        self.band = operator.index(band) if not isinstance(band, str) else int(band)
        if self.band < 1:
            raise ValueError("band must be positive")

        self.buffer = buffer
        block_size, cache_size, chunk_cache_size, max_cells, range_tries = (
            operator.index(value)
            for value in (
                block_size,
                cache_size,
                chunk_cache_size,
                max_cells,
                range_tries,
            )
        )
        if (
            min(block_size, chunk_cache_size, max_cells, range_tries) <= 0
            or cache_size < 0
            or not all(math.isfinite(v) and v > 0 for v in (timeout, read_timeout))
        ):
            raise ValueError("Invalid cache, retry, timeout or size configuration")

        self.url = url
        self.variable = variable
        self.x, self.y = x, y
        self.periodic_x = periodic_x
        self.source_name = re.sub(r"[^A-Za-z0-9_-]+", "_", source_name)[:80] or "subset"
        self.source_version = source_version
        self.datatype = kwargs.get("data_type", datatype)
        self.cache_redirects = cache_redirects
        self.block_size, self.cache_size = block_size, cache_size
        self.chunk_cache_size, self.max_cells = chunk_cache_size, max_cells
        self.timeout, self.read_timeout, self.range_tries = (
            timeout,
            read_timeout,
            range_tries,
        )
        self.headers = dict(R_HEADERS)

    def _subset_region(self):
        region = self.region.copy()
        region.srs = region.get_crs().to_string()
        if self.buffer is not None and self.buffer not in (0, "0"):
            dx, dy = region.increment_pair(self.buffer)
            region.buffer(x_bv=dx, y_bv=dy)

        # HDF5 supports continuous longitude intervals, including a seam.
        # Clip geographic latitude buffering at the poles, but do not silently
        # turn an oversized longitude interval into a different query.
        if region.get_crs().to_epsg() == 4326:
            region.ymin = max(-90.0, region.s)
            region.ymax = min(90.0, region.n)

        if not region.valid_p():
            raise ValueError("Invalid buffered subset region")

        return region

    def run(self):
        region = self._subset_region()
        spec = {
            "schema": 2,
            "url": self.url,
            "source_version": self.source_version,
            "region": region.to_dict(),
            "backend": self.backend,
            "output_format": "geotiff",
        }
        if self.backend == "hdf5":
            spec.update(
                variable=self.variable,
                x=self.x,
                y=self.y,
                periodic_x=self.periodic_x,
                registration="center",
            )
        else:
            spec["band"] = self.band

        key = _subset_id(spec)
        digest = key.rsplit(":", 1)[-1]
        self.results = []
        self.add_entry_to_results(
            self.url,
            f"{self.source_name}_{digest[:24]}.tif",
            self.datatype,
            subset_spec=spec,
            subset_id=key,
            metadata={"subset_id": key, "subset_backend": self.backend},
            **({"src_srs": "EPSG:4326"} if self.backend == "hdf5" else {}),
            title=self.source_name,
        )
        set_contribution_id(self.results[-1], "remote_subset", key)
        return self

    def _check_cancelled(self):
        if self.context is not None and self.context.cancelled:
            raise FetchCancelled("Remote subset cancelled")

    @staticmethod
    def _valid_output(path, key, crs=None):
        import rasterio

        try:
            with rasterio.open(path) as ds:
                return (
                    ds.count == 1
                    and ds.width > 0
                    and ds.height > 0
                    and ds.crs is not None
                    and (crs is None or ds.crs == rasterio.crs.CRS.from_user_input(crs))
                    and ds.tags().get("subset_id") == key
                    and ds.transform.a > 0
                    and ds.transform.e < 0
                )
        except (OSError, rasterio.errors.RasterioError):
            return False

    @staticmethod
    def _output_metadata(path):
        import rasterio
        from shapely.geometry import box

        with rasterio.open(path) as ds:
            crs = ds.crs.to_string()
            geometry = box(*ds.bounds)
            # Split an unwrapped geographic output footprint into conventional
            # longitude domains. The raster itself retains continuous x values.
            if ds.crs.to_epsg() == 4326:
                from shapely.affinity import translate
                from shapely.ops import unary_union

                w, south, e, north = ds.bounds
                pieces = []
                for k in range(math.floor((w + 180) / 360), math.ceil((e + 180) / 360)):
                    piece = geometry.intersection(
                        box(-180 + 360 * k, -90, 180 + 360 * k, 90)
                    )
                    if not piece.is_empty and piece.area > 0:
                        pieces.append(translate(piece, xoff=-360 * k))
                geometry = unary_union(pieces)
            return {
                "src_srs": crs,
                "geometry": geometry,
                "geometry_crs": crs,
                "geometry_source": "remote_subset",
                "geometry_kind": "footprint",
            }

    def fetch_entry(self, entry, check_size=True, retries=DEFAULT_TRIES, verbose=True):
        from fetchez.subset import subset_hdf5, subset_raster, write_geotiff
        import rasterio

        if retries < 1:
            raise ValueError("retries must be positive")

        spec = entry["subset_spec"]
        key = entry["subset_id"]
        if _subset_id(spec) != key or spec["url"] != entry["url"]:
            raise FetchError("Subset specification changed after discovery")

        r = spec["region"]
        region = Region(r["xmin"], r["xmax"], r["ymin"], r["ymax"], srs=r["crs"])
        dst = Path(entry["dst_fn"])
        dst.parent.mkdir(parents=True, exist_ok=True)
        lock = filelock.FileLock(str(dst) + ".lock", timeout=3600)
        self._check_cancelled()
        try:
            # Poll so cancellation is not hidden by a long lock wait.
            deadline = time.monotonic() + 3600
            while True:
                self._check_cancelled()
                try:
                    lock.acquire(timeout=0.25)
                    break
                except filelock.Timeout as exc:
                    if time.monotonic() >= deadline:
                        raise FetchError(
                            "Timed out waiting for subset output lock"
                        ) from exc
            try:
                self._check_cancelled()
                if not self.overwrite and self._valid_output(
                    dst, key, "EPSG:4326" if spec["backend"] == "hdf5" else None
                ):
                    entry.update(self._output_metadata(dst))
                    entry.pop("subset_transport", None)
                    entry["status"] = 0
                    return 0

                def read(ds):
                    return subset_hdf5(
                        ds,
                        region,
                        variable=spec["variable"],
                        x=spec["x"],
                        y=spec["y"],
                        periodic_x=spec["periodic_x"],
                        max_cells=self.max_cells,
                        check_cancelled=self._check_cancelled,
                    )

                if spec["backend"] == "raster":
                    with rasterio.Env(
                        GDAL_HTTP_TIMEOUT=str(self.read_timeout),
                        GDAL_HTTP_CONNECTTIMEOUT=str(self.timeout),
                        GDAL_HTTP_MAX_RETRY=str(
                            max(0, min(retries, self.range_tries) - 1)
                        ),
                        GDAL_HTTP_USERAGENT=R_HEADERS["User-Agent"],
                        CPL_VSIL_CURL_USE_HEAD="NO",
                        GDAL_DISABLE_READDIR_ON_OPEN="EMPTY_DIR",
                    ):
                        with rasterio.open(gdal_vsi_path(spec["url"])) as ds:
                            subset = subset_raster(
                                ds,
                                region,
                                band=spec["band"],
                                max_cells=self.max_cells,
                                check_cancelled=self._check_cancelled,
                            )
                    entry["subset_transport"] = {"backend": "raster"}
                else:
                    import h5py

                    event = (
                        self.context.execution.cancel_event if self.context else None
                    )
                    # Use the owned, ordinary HTTP session, not fetchezSession.
                    with HttpFile(
                        spec["url"],
                        cache_redirects=self.cache_redirects,
                        block_size=self.block_size,
                        cache_size=self.cache_size,
                        timeout=self.timeout,
                        read_timeout=self.read_timeout,
                        tries=min(retries, self.range_tries),
                        cancel_event=event,
                    ) as remote:
                        with h5py.File(
                            remote, "r", rdcc_nbytes=self.chunk_cache_size
                        ) as ds:
                            subset = read(ds)
                        entry["subset_transport"] = dict(remote.stats)
                        logger.info("[%s] HTTP subset: %s", self.name, remote.stats)

                self._check_cancelled()
                with utils.atomic_output(dst) as temporary:
                    write_geotiff(
                        subset,
                        temporary,
                        tags={"subset_id": key, "subset_backend": spec["backend"]},
                    )
                    if not self._valid_output(temporary, key, subset.crs):
                        raise FetchError("Invalid generated subset")
                    metadata = self._output_metadata(temporary)
                    self._check_cancelled()
                entry.update(metadata)
                entry["status"] = 0
                return 0
            finally:
                lock.release()
        except FetchCancelled:
            raise
        except Exception:
            entry["status"] = -1
            raise
