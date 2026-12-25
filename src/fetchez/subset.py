"""
fetchez.subset
~~~~~~~~~~~~~~

Spatial subsets of rectilinear HDF5 grids and conventional rasters.

Optional h5py is imported by the caller. Coordinates are interpreted as
sample centers; no reprojection or interpolation is performed.
"""

import math
from dataclasses import dataclass

import numpy as np
from rasterio.transform import from_origin

from fetchez.spatial import Region


@dataclass
class GridSubset:
    data: np.ndarray
    transform: object
    crs: str = "EPSG:4326"
    nodata: float | int | None = None
    mask: np.ndarray | None = None
    scale: float = 1.0
    offset: float = 0.0
    units: str | None = None
    description: str | None = None
    area_or_point: str | None = None


def normalize_region(bounds, bounds_crs="EPSG:4326"):
    """Copy a Region or normalize a W/E/S/N sequence."""
    if isinstance(bounds, Region):
        region = bounds.copy()
    else:
        if len(bounds) != 4:
            raise ValueError("Expected W/E/S/N bounds or a Region")

        region = Region.from_list(bounds, srs=bounds_crs)

    if region is None or not region.valid_p():
        raise ValueError("Invalid subset region")

    region.srs = region.get_crs().to_string()
    return region


def _warp_region(region, target):
    # Reject ambiguous wrapped envelopes before a CRS change. Same-CRS
    # unwrapped longitude intervals remain available to the HDF5 backend.
    from fetchez.spatial import horizontal_crs

    source = region.get_crs()
    target = horizontal_crs(target)
    if not source.equals(target, ignore_axis_order=True):
        # transform_bounds reports geographic seam crossings as east < west.
        from pyproj import Transformer

        transformer = Transformer.from_crs(source, target, always_xy=True)
        w, s, e, n = transformer.transform_bounds(
            *region.to_bbox(), densify_pts=21, errcheck=True
        )
        if e <= w or n <= s:
            raise ValueError("Wrapped transformed query is unsupported")

        if source.is_geographic and not region.is_geographic_envelope():
            raise ValueError("Wrapped geographic CRS transformation is unsupported")

        region.warp(dst_srs=target)

    return region


def _axis(dataset):
    raw = np.asarray(dataset[:])
    if raw.ndim != 1 or raw.size < 2 or raw.dtype.kind not in "iuf":
        raise ValueError("Expected a one-dimensional numeric coordinate axis")

    a = raw.astype("float64")
    if not np.isfinite(a).all():
        raise ValueError("Non-finite coordinates")

    reverse = a[0] > a[-1]
    if reverse:
        a = a[::-1]

    step = (a[-1] - a[0]) / (len(a) - 1)
    if step <= 0 or not np.all(np.diff(a) > 0):
        raise ValueError("Coordinates must be strictly monotonic")

    ideal = a[0] + np.arange(len(a)) * step
    # Accept ordinary coordinate rounding, not irregular grids.
    tol = max(step * 1e-5, 1e-10)
    if raw.dtype.kind == "f":
        tol = max(tol, 2 * np.finfo(raw.dtype).eps * max(1, np.max(abs(a))))

    if tol > step * 0.05 or np.max(abs(a - ideal)) > tol:
        raise ValueError("Coordinates are not a sufficiently regular grid")

    return ideal, float(step), reverse


def _native_slice(first, stop, n, reverse):
    return slice(n - stop, n - first) if reverse else slice(first, stop)


def _decode(dataset, raw):
    attrs = dataset.attrs
    if str(attrs.get("_Unsigned", "")).lower() in ("true", "b'true'"):
        raise ValueError("CF _Unsigned packed variables are not supported yet")

    if raw.dtype.kind not in "iuf" or raw.dtype.kind in "iu" and raw.dtype.itemsize > 4:
        raise ValueError("Unsupported raster sample dtype")

    mask = ~np.isfinite(raw)
    for key in ("_FillValue", "missing_value"):
        if key in attrs:
            for value in np.asarray(attrs[key]).ravel():
                mask |= raw == value

    scale = float(np.asarray(attrs.get("scale_factor", 1)).item())
    offset = float(np.asarray(attrs.get("add_offset", 0)).item())
    if not math.isfinite(scale) or not math.isfinite(offset):
        raise ValueError("Invalid packing attributes")

    data = raw.astype("float64")
    data *= scale
    data += offset
    data[mask | ~np.isfinite(data)] = np.nan
    return data


def subset_hdf5(
    dataset,
    bounds,
    *,
    variable,
    x="longitude",
    y="latitude",
    periodic_x=False,
    max_cells=20_000_000,
    check_cancelled=None,
):
    """Read one 2-D (y, x) variable into a north-up geographic raster.

    bounds: Region or (west, east, south, north) in WGS84 degrees.
    Longitude intervals must be increasing; use 179/181, not 179/-179.
    periodic_x: explicitly identify a complete, nonduplicated global axis.
    Output longitudes remain continuous in the requested longitude domain.
    The caller must establish that coordinates are WGS84 degrees.
    """
    check = check_cancelled or (lambda: None)
    check()
    region = _warp_region(normalize_region(bounds), "EPSG:4326")
    west, east, south, north = region
    if not (0 < east - west <= 360 and -90 <= south < north <= 90):
        raise ValueError("Invalid geographic bounds")

    xv, dx, xr = _axis(dataset[x])
    check()
    yv, dy, yr = _axis(dataset[y])
    check()
    var = dataset[variable]
    if var.ndim != 2 or var.shape != (len(yv), len(xv)):
        raise ValueError("Expected variable with dimensions (y, x)")

    # NetCDF4 dimension scales, if present, must agree with requested axes.
    for i, name in enumerate((y, x)):
        scales = list(var.dims[i].values())
        if scales and dataset[name].name not in {s.name for s in scales}:
            raise ValueError("Variable dimension scales do not match coordinates")

    if yv[0] < -90 - 1e-6 or yv[-1] > 90 + 1e-6:
        raise ValueError("Latitude coordinates outside geographic range")

    # Build the source affine from sample centers, then use the shared
    # outward-rounded window calculation in each longitude segment.
    transform = from_origin(xv[0] - dx / 2, yv[-1] + dy / 2, dx, dy)
    _, row, _, height = Region(
        xv[0] - dx / 2,
        xv[-1] + dx / 2,
        south,
        north,
        srs="EPSG:4326",
    ).to_window(transform, width=len(xv), height=len(yv))
    if not height:
        raise ValueError("No latitude overlap")

    j0, j1 = len(yv) - row - height, len(yv) - row

    segments = []
    if periodic_x:
        if not math.isclose(len(xv) * dx, 360, rel_tol=1e-6, abs_tol=1e-6):
            raise ValueError(
                "periodic_x requires a complete global axis without duplicate seam"
            )

        left = xv[0] - dx / 2
        right = left + 360
        k0 = math.floor((west - right) / 360) + 1
        k1 = math.ceil((east - left) / 360) - 1
        shifts = range(k0, k1 + 1)
    else:
        shifts = (0,)

    for k in shifts:
        shift = k * 360
        col, _, count, _ = Region(
            west - shift,
            east - shift,
            south,
            north,
            srs="EPSG:4326",
        ).to_window(transform, width=len(xv), height=len(yv))
        if count:
            segments.append((col, col + count, float(xv[col] + shift)))

    if not segments:
        raise ValueError("No longitude overlap")

    # Full-revolution queries with non-aligned edges can select the same
    # periodic pixel at both ends. Retain it once.
    if periodic_x and sum(i1 - i0 for i0, i1, _ in segments) > len(xv):
        i0, i1, start = segments[-1]
        if i1 - i0 == 1:
            segments.pop()
        else:
            segments[-1] = (i0, i1 - 1, start)

    width = sum(i1 - i0 for i0, i1, _ in segments)
    height = j1 - j0
    if width * height > max_cells:
        raise ValueError("Subset exceeds max_cells; request a smaller region")

    for prev, nxt in zip(segments, segments[1:], strict=False):
        if not math.isclose(
            prev[2] + (prev[1] - prev[0]) * dx, nxt[2], abs_tol=dx * 1e-4, rel_tol=0
        ):
            raise ValueError("Longitude segments are not contiguous")

    result = np.empty((height, width), dtype="float64")
    dest = 0
    ys = _native_slice(j0, j1, len(yv), yr)
    for i0, i1, _ in segments:
        check()
        raw = var[ys, _native_slice(i0, i1, len(xv), xr)]
        # Native ascending latitude must be flipped for a north-up raster.
        if not yr:
            raw = raw[::-1, :]

        if xr:
            raw = raw[:, ::-1]

        result[:, dest : dest + i1 - i0] = _decode(var, raw)
        dest += i1 - i0

    check()
    return GridSubset(
        result,
        from_origin(segments[0][2] - dx / 2, yv[j1 - 1] + dy / 2, dx, dy),
        nodata=float("nan"),
    )


def subset_raster(
    dataset,
    bounds,
    *,
    band=1,
    bounds_crs="EPSG:4326",
    max_cells=20_000_000,
    check_cancelled=None,
):
    """Extract one native band, preserving samples, masks and encoding."""
    import operator
    from rasterio.windows import Window

    check = check_cancelled or (lambda: None)
    check()
    band = operator.index(band)
    if not 1 <= band <= dataset.count:
        raise ValueError("Band outside source band range")

    if dataset.crs is None:
        raise ValueError("Source raster has no CRS")

    t = dataset.transform
    if t.b != 0 or t.d != 0 or t.a <= 0 or t.e >= 0:
        raise ValueError("Expected a north-up, unrotated source raster")

    region = normalize_region(bounds, bounds_crs)
    if region.get_crs().is_geographic and not region.is_geographic_envelope():
        raise ValueError("Wrapped geographic raster queries are not supported")

    region = _warp_region(region, dataset.crs)
    col, row, width, height = region.to_window(
        t, width=dataset.width, height=dataset.height
    )
    if not width or not height:
        raise ValueError("No raster overlap")

    if width * height > max_cells:
        raise ValueError("Subset exceeds max_cells; request a smaller region")

    window = Window(col, row, width, height)
    dtype = np.dtype(dataset.dtypes[band - 1])
    if dtype.kind not in "iuf":
        raise ValueError("Unsupported raster sample dtype")

    raw = dataset.read(band, window=window, masked=True)
    check()
    scale, offset = dataset.scales[band - 1], dataset.offsets[band - 1]
    if not math.isfinite(scale) or not math.isfinite(offset):
        raise ValueError("Invalid raster scale or offset")

    return GridSubset(
        raw.data,
        dataset.window_transform(window),
        dataset.crs.to_wkt(),
        nodata=dataset.nodatavals[band - 1],
        mask=np.ma.getmaskarray(raw),
        scale=scale,
        offset=offset,
        units=dataset.units[band - 1],
        description=dataset.descriptions[band - 1],
        area_or_point=dataset.tags().get("AREA_OR_POINT"),
    )


def write_geotiff(subset, path, *, tags=None):
    """Write a single-file GeoTIFF, including an internal validity mask."""
    import rasterio

    dtype = subset.data.dtype
    predictor = 3 if dtype.kind == "f" else (2 if dtype.itemsize <= 4 else 1)
    with rasterio.Env(GDAL_TIFF_INTERNAL_MASK=True):
        with rasterio.open(
            path,
            "w",
            driver="GTiff",
            width=subset.data.shape[1],
            height=subset.data.shape[0],
            count=1,
            dtype=dtype.name,
            crs=subset.crs,
            transform=subset.transform,
            nodata=subset.nodata,
            compress="deflate",
            predictor=predictor,
            BIGTIFF="IF_SAFER",
        ) as dst:
            dst.write(subset.data, 1)
            if subset.mask is not None:
                dst.write_mask((~subset.mask).astype("uint8") * 255)

            dst.scales = (subset.scale,)
            dst.offsets = (subset.offset,)
            if subset.units is not None:
                dst.set_band_unit(1, subset.units)

            if subset.description is not None:
                dst.set_band_description(1, subset.description)

            if subset.area_or_point is not None:
                dst.update_tags(AREA_OR_POINT=subset.area_or_point)

            if tags:
                dst.update_tags(**tags)
