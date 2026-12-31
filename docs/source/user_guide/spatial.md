# 🌐 Spatial regions and increments

Fetchez provides a shared set of spatial utilities in `fetchez.spatial` for defining areas of interest, working with coordinate reference systems (CRSs), and interpreting spatial increments such as grid resolutions, tile sizes, and buffer distances.

These utilities are used by Fetchez modules, hooks, and extensions, but can also be used independently in Python scripts and through the `fetchez regions` command. Using the same spatial interfaces throughout a workflow helps keep region bounds, coordinate units, and grid alignment consistent.

## Defining a region

A `Region` represents an axis-aligned bounding box with an optional associated CRS. Fetchez follows the Generic Mapping Tools (GMT) convention for coordinate ordering:

```text
west/east/south/north
xmin/xmax/ymin/ymax
```

For geographic regions these coordinates are longitude and latitude; for projected regions they are X and Y coordinates in the units of the CRS.

**Coordinate order:** Many GIS libraries, including Shapely and Rasterio, use `(xmin, ymin, xmax, ymax)` instead. Use `Region.to_bbox()` when passing bounds to those interfaces rather than converting a `Region` directly to a tuple.

### Region input formats

The standard `-R` / `--region` option accepts several representations of an area of interest.

| Input | Example | Description |
| --- | --- | --- |
| Geographic bounds | `-120/-119/34/35` | Bounds normally interpreted as WGS 84 (EPSG:4326). |
| Bounds with CRS | `480000/490000/3600000/3610000@EPSG:32611` | Coordinates in an explicitly specified CRS. |
| Place name | `loc:"San Diego, CA"` | Resolve a location using Nominatim. |
| Vector file | `tiles.geojson` | Read bounding boxes from vector features. |

```bash
fetchez regions info -R -120/-119/34/35
fetchez regions info -R 480000/490000/3600000/3610000@EPSG:32611
fetchez regions echo -R loc:"San Diego, CA" -F crs
fetchez regions info -R tiles.geojson
```

The `@CRS` suffix describes the coordinates supplied; it does not transform them. A place-name lookup normally creates a 0.25-degree square centered on the returned location, not the administrative boundary of the place. For reproducible workflows, resolve the location once and retain the resulting explicit bounds and CRS.

Vector inputs supported by the region parser include Shapefile, GeoPackage, KML, File Geodatabase, and GeoJSON, subject to the available vector drivers. Each feature is represented by its bounding box, not its original polygon. This makes vector tilesets useful for batch processing, but a region is not a polygon clipping mask.

## Working with regions on the command line

The `fetchez regions` commands allow spatial preparation independently of downloading or processing datasets.

```bash
fetchez regions --help
fetchez regions split --help
```

| Command | Purpose |
| --- | --- |
| `info` | Inspect bounds, CRS, units, dimensions, center, and validity. |
| `echo` | Parse and format regions. |
| `buffer` | Expand regions by a percentage or explicit increments. |
| `split` | Subdivide regions into tiles. |
| `snap` | Align bounds to a coordinate grid. |
| `transform` | Transform regions to a new horizontal CRS. |
| `intersect` | Return the common positive-area bounding region. |
| `merge` | Return the bounding region enclosing all inputs. |
| `grid` | Inspect raster dimensions, geotransform, effective extent, and estimated array size. |

### Inspecting and formatting

```bash
fetchez regions info -R -120/-119/34/35 --as-json
fetchez regions echo -R -120/-119/34/35 -F bbox
fetchez regions echo -R -120/-119/34/35 -F wkt
```

Most commands support `-F` / `--format`:

| Format | Representation |
| --- | --- |
| `gmt` | GMT-style `-Rwest/east/south/north` (default). |
| `crs` | Slash-separated bounds with a CRS suffix when present. |
| `bbox` | Comma-separated west, south, east, north. |
| `bbox_wesn`, `region` | Comma-separated west, east, south, north. |
| `wkt` | WKT bounding polygon. |
| `geojson` | GeoJSON polygon geometry in the current coordinate system. |
| `arcgis` | ArcGIS REST envelope as JSON, with a WKID when available. |
| `json` | Structured bounds and horizontal CRS; CLI emits an array of records. |
| `csv` | West, east, south, north, and EPSG identifier (if resolvable). |
| `fn` | Geographic-style tile name fragment. |

Prefer `-F crs` for passing projected regions to other commands, since formats such as `gmt` and `bbox` do not retain the CRS.

Multiple `-R` options can be supplied. Use `-R -` to read one region input per nonempty line from standard input:

```bash
fetchez regions split -R -120/-119/34/35 --size 0.25d -F crs \
  | fetchez regions buffer -R - --pct 5 -F crs
```

### Transforming regions

```bash
fetchez regions transform -R -117.3/-117.1/32.6/32.8 \
  --t-srs EPSG:32611 -F crs

fetchez regions transform -R 480000/490000/3600000/3610000 \
  --s-srs EPSG:32611 --t-srs EPSG:4326 -F crs
```

`--s-srs` supplies a source CRS for inputs that lack one; it does not override an explicit CRS or vector CRS. `--t-srs` transforms regions before the requested operation. The transformation samples the region perimeter before calculating its new rectangular envelope, rather than relying only on corners.

### Buffering regions

```bash
fetchez regions buffer -R -120/-119/34/35 --pct 10
fetchez regions buffer -R -120/-119/34/35 \
  --x-buffer-value 500e --y-buffer-value 500e -F crs
```

With percentage buffering, the same distance is added to each side, calculated from the average of the region width and height multiplied by the percentage. Explicit buffer values instead specify the distance added on each side of the corresponding axis. A single supplied axis value is reused for the other axis and converted separately. Explicit numeric zero (or a numeric string such as `"0"`) leaves that axis unchanged; zero on both axes requests no expansion. Invalid explicit distances raise an error rather than silently becoming zero. Suffixed zero values such as `0e` are not currently supported.

### Snapping and generating tiles

```bash
fetchez regions snap -R -120.13/-119.12/34.08/35.02 --step 0.25d
fetchez regions snap -R -120.13/-119.12/34.08/35.02 \
  --step 0.25d --to-nearest

fetchez regions split -R -120/-119/34/35 --size 0.25d \
  --snap --prefix crm --with-name
fetchez regions split -R -120/-119/34/35 --size 0.25d \
  --prefix crm -O crm_tiles.geojson
```

Snapping aligns bounds to multiples of the requested step relative to zero. By default, minima round down and maxima round up, preserving coverage. Nearest snapping may shrink the original extent. Splitting without snapping clips edge tiles to the original bounds; `--snap` expands to the tile grid first, while `--snap-to-nearest` uses nearest alignment.

The CLI uses one scalar coordinate increment for both tile axes, so square tiles in coordinate units are not necessarily square in ground distance.

`--prefix` and `--with-name` are useful for named outputs. `-O` / `--out` writes a GeoJSON FeatureCollection instead of printing formatted bounds. The feature geometries are WGS 84 bounding envelopes; properties retain the original bounds, CRS, and region string. For projected tiles, use those original properties when exact native grid bounds are required: reading the GeoJSON back as regions uses its feature geometries and does not reconstruct the native projected rectangles.

### Inspecting a raster grid

Use `regions grid` to inspect a regular raster grid without creating an array or file.

```bash
fetchez regions grid -R -119/-118/33/34 -I 1s
fetchez regions grid -R 500000/500500/3650000/3650500@EPSG:32611 \
  -I 1s/10e --dtype float64 --bands 2 --format json
```

`-I` accepts one increment for both axes or an X/Y pair. Angular increments are converted to the region CRS at its geographic center.

The default sample type is `float32` and the default band count is one. `--dtype` and `--bands` change the uncompressed array-size estimate. Supported sample types are `uint8`, `int8`, `uint16`, `int16`, `uint32`, `int32`, `uint64`, `int64`, `float32`, and `float64`. This estimate excludes compression, metadata, masks, and file-format overhead.

For each axis, `Region.geo_transform()` divides the span by the increment and rounds to the nearest integer, with half cells rounded up. The west and north edges stay fixed. The resulting grid can extend beyond the requested east and south edges or fall short of them. For example, a region spanning 0 to 1.1 on both axes at increment 1 produces one cell with west 0, north 1.1, east 1, and south 0.1.

Use `-F json` for a JSON array of records, including batches read with repeated `-R` options or `-R -` from standard input.

### Intersecting and merging

```bash
fetchez regions intersect -R -120/-119/34/35 -R -119.5/-118.5/34.5/35.5
fetchez regions merge -R -120/-119/34/35 -R -119.5/-118.5/34.5/35.5
```

Inputs must share equivalent horizontal CRSs, or be transformed to a common CRS with `--t-srs`. Intersection requires positive-area overlap; touching edges alone do not count. The CLI exits with status 1 when there is no overlapping region. Merge returns the enclosing bounding box, not a polygon union.

## Spatial increments

An increment is a positive distance or spacing expressed in coordinate units or with an explicit unit suffix. Fetchez uses GMT-style increment strings to provide consistent resolution and distance syntax across modules, hooks, and extensions that use its increment parsers.

### Composing region commands

Region commands can be chained together using standard Unix pipes. Specifying `-R -` tells Fetchez to read region definitions from standard input, allowing the output of one spatial operation to become the input of another.

This is particularly useful for constructing processing extents, generating tiles, and preparing buffered regions for raster processing without intermediate files or custom scripts.

#### Preparing a buffered DEM tile

For example, the following pipeline resolves a place name, snaps its surrounding region to the nearest quarter-degree tile boundaries, and adds a six-cell buffer at a resolution of one-ninth arc-second:

```bash
fetchez regionss snap -R "seattle" --step 0.25d --to-nearest \
  | fetchez regionss buffer -R - \
      --y-buffer-value 6 \
      --x-increment "(1/9)s"
```

Example output:

```text
-R-122.50018518518519/-122.24981481481481/47.49981481481481/47.75018518518519
```

This workflow follows the tile and buffer conventions used when generating one-ninth arc-second CUDEM coastal elevation models.

The pipeline performs three operations:

1. Resolves the place name to a geographic region.
2. Snaps the region to the nearest quarter-degree grid boundaries.
3. Expands the resulting region by six resolution increments on each side.

When an increment is supplied to the buffer command, the buffer value acts as a multiplier of that increment. If only one axis value or increment is supplied, it is reused for the other axis.

The resulting buffer distance on each side is:

```text
6 × (1 / 9) × (1 / 3600) = 0.000185185185... degrees
```

The unbuffered quarter-degree tile contains 8,100 × 8,100 cells at this resolution. Adding six cells to each side produces a processing grid of 8,112 × 8,112 cells.

The resulting region can be passed directly to another fetchez regions command or used as the processing extent of a subsequent workflow. For reproducible processing, retain the resolved bounds rather than repeatedly geocoding the place name.

When chaining operations involving projected regions, use `-F crs` to preserve the CRS between commands.

### Supported units

Suffixes are case-sensitive.

| Suffix | Unit | Example |
| --- | --- | --- |
| none | Target CRS coordinate units | `0.25`, `10` |
| `d` | Degrees | `0.25d` |
| `m` | Arc-minutes | `0.5m` |
| `s`, `c` | Arc-seconds | `1s` |
| `e` | Meters | `10e` |
| `f` | International feet | `10f` |
| `k` | Kilometers | `2k` |
| `M` | Statute miles | `1M` |
| `n` | Nautical miles | `1n` |
| `u` | US survey feet | `10u` |
| `t` | Legacy meter suffix | `10t` |

**Important:** `m` means arc-minutes, not meters. Use `e` for meters. Unsuffixed numbers are interpreted in the target CRS units: `10` is ten meters in a meter-based projected CRS but ten degrees in EPSG:4326.

### Fractions, pairs, and lists

Parentheses distinguish fractions from slash-separated increment sequences.

| Expression | Meaning |
| --- | --- |
| `1s` | One arc-second. |
| `(1/3)s` | One-third arc-second. |
| `(1/9)s` | One-ninth arc-second. |
| `1s/3s` | Two increments, interpreted according to the receiving component. |
| `1s/3s/9s` | A sequence of three increments. |
| `(1/9)s/(1/3)s/1s` | A sequence containing fractional increments. |

Quote expressions containing parentheses in shell commands and preferably quote increment strings in YAML recipes. A slash-separated pair or list is only accepted by components that explicitly support it; not every resolution option accepts multiple values.

### Python increment parsers

```python
from fetchez.spatial import (
    parse_increment,
    parse_increment_pair,
    parse_increment_list,
)

res = parse_increment("1s")             # 1 / 3600 degrees
fine = parse_increment("(1/9)s")        # 1 / 32400 degrees
res_m = parse_increment("10e", crs=32611)  # 10.0 meters

xres, yres = parse_increment_pair("1s/3s")
xres, yres = parse_increment_pair("1s")  # same input for both axes
levels = parse_increment_list("1s/3s/9s")
```

| Function | Returns |
| --- | --- |
| `parse_increment(value, crs="EPSG:4326", *, at=None, axis="x")` | One positive increment, or `None` for an invalid increment value. |
| `parse_increment_pair(value, crs="EPSG:4326", *, at=None)` | `(x_increment, y_increment)`; a single input is parsed separately for each axis. |
| `parse_increment_list(value, crs="EPSG:4326", *, at=None, axis="x")` | List of increments; `axis` may also be a sequence matching the inputs. |

Pairs and lists accept slash-separated strings, numeric scalars (including `fractions.Fraction`), and Python sequences such as lists, tuples, and ranges. They do not modify the supplied sequence. They raise `ValueError` for malformed lists or invalid values. Scalar parsing can also raise for invalid CRS, reference location, axis, or conversion. Zero, negative, nonfinite increments and unparenthesized fractional expressions are not valid scalar increments. `parse_increments` is a compatibility alias for `parse_increment`, not the list parser.

### CRS-aware conversion

All parsers return positive increments in the horizontal coordinate units of the requested CRS. Conversion depends on the source unit and target CRS:

| Input units | Target CRS | Conversion |
| --- | --- | --- |
| Angular | Geographic | Convert angular units to the CRS angular units. |
| Linear | Projected | Convert linear units to the CRS linear units. |
| Angular | Projected | Estimate axis displacement by projecting a geographic offset at a reference location. |
| Linear | Geographic | Estimate angular displacement using a geodesic at a reference location. |

For conversions between angular and linear units, supply a representative location as `at=(longitude, latitude)` in WGS 84 degrees. A two-element coordinate sequence or a place reference such as `at="loc:San Diego, CA"` (also `place:`) is accepted. Angular-to-projected conversion requires this location; linear-to-geographic conversion defaults to `(0, 0)` when omitted. Reference coordinates must be finite, with latitude between -90 and 90 degrees. An unresolved place reference raises `ValueError`. Prefer explicit coordinates for reproducible workflows.

```python
# Approximately 100 meters along each axis near San Diego.
dx, dy = parse_increment_pair(
    "100e", crs=4326, at=(-117.2, 32.7)
)

# Approximate projected coordinate spacing of one arc-second.
dx, dy = parse_increment_pair(
    "1s", crs=32611, at=(-117.2, 32.7)
)
```

The X and Y results may differ even for a single input distance. These conversions are local estimates, not a guarantee of constant ground spacing across a region. Linear-to-projected conversion is a coordinate-unit conversion, not a correction for projection scale distortion.

### Region-aware increments

When a `Region` is already available, prefer its increment methods over the standalone parsers. They resolve the region's horizontal CRS and use its center transformed to WGS 84 longitude/latitude as the reference location automatically.

```python
from fetchez.spatial import Region

region = Region(480000, 490000, 3600000, 3610000, srs=32611)

reference = region.geographic_center()    # WGS 84 longitude, latitude
distance = region.increment("500e")       # 500.0 in native meter units
dx, dy = region.increment_pair("1s")      # projected X/Y spacing
levels = region.increment_list("1s/3s/9s", axis="x")
dx, dy = region.increment_list("1s/1s", axis=("x", "y"))
```

| Method | Returns |
| --- | --- |
| `increment(value, *, axis="x")` | One positive float in native horizontal coordinate units. |
| `increment_pair(value)` | Two positive floats for X and Y; a single input is converted separately for each axis. |
| `increment_list(value, *, axis="x")` | A list of positive floats; an axis sequence may specify the axis for each item. |

Unlike standalone `parse_increment()`, the Region scalar method raises `ValueError` for an invalid increment rather than returning `None`. Pair and list methods also raise for invalid specifications. Invalid regions are rejected, while regions with zero width or height may still be used if their center is valid. CRS resolution or coordinate transformation failures can also raise errors.

These methods do not modify the region or its CRS. For standalone parsing, remember that `at` must contain geographic longitude/latitude, never native projected X/Y coordinates.

## The Region Python API

### Creating and inspecting regions

```python
from fetchez.spatial import Region, parse_region

region = Region(-120, -119, 34, 35, srs="EPSG:4326")
region = Region.from_string("-120/-119/34/35@EPSG:4326")
region = Region.from_list([-120, -119, 34, 35], srs=4326)

west, east, south, north = region
print(region.width, region.height)  # 1.0, 1.0 (degrees)
print(region.center())              # (-119.5, 34.5), native coordinates
print(region.geographic_center())   # (-119.5, 34.5), WGS 84
print(region.get_crs())              # horizontal pyproj.CRS
print(region.valid_p())             # True
```

`Region` exposes `xmin`, `xmax`, `ymin`, `ymax`, and the shorthand properties `w`, `e`, `s`, `n`. Width, height, and `center()` are expressed in native coordinates, not meters or necessarily longitude/latitude. `geographic_center()` returns the native center transformed to WGS 84 longitude/latitude, not the center of a transformed bounding envelope. For an invalid region, `center()` returns `(None, None)` and `geographic_center()` raises `ValueError`.

Use `parse_region()` for user-supplied input that may contain multiple regions. It returns a list rather than a single object, and unresolvable inputs may produce missing or invalid items that should be checked before use.

```python
regions = parse_region(["-120/-119/34/35", "-119/-118/34/35"])
for region in regions:
    if region is not None and region.valid_p():
        print(region.to_bbox())
```

Other constructors and parsers:

| Interface | Purpose |
| --- | --- |
| `Region.from_place(query, centered=True)` | Geocode a location; with `centered=False`, use surrounding quarter-degree grid bounds. |
| `Region.from_vector(path)` | Get the vector dataset/layer bounding box. |
| `region_from_vector(path, single_region=False)` | Get one bounding region per feature, or one overall region. |
| `Region.from_wkb(geometry, meta=None)` | Construct from a decoded geometry's bounds and optional CRS metadata. |
| `Region.from_geo_transform((gt, nx, ny), srs=...)` | Construct from a conventional north-up GDAL geotransform and raster dimensions. |
| `yield_parsed_regions(value)` | Iterate over `(region, feature_name)` pairs; generated names are provided for batch inputs. |

### CRS and validity

The `srs` attribute stores the supplied CRS, which may be absent (`None`). `get_crs()` resolves the horizontal CRS using WGS 84 as its default, without modifying the region. Pass `default=None` to require an explicitly associated CRS.

`horizontal_crs(value)` resolves a PyProj-compatible CRS to its geographic or projected two-dimensional component. This is useful when working with compound elevation reference systems; region operations transform horizontal coordinates, not elevation values or vertical datums.

`valid_p()` (also `is_valid()`) checks that bounds are finite and correctly ordered with positive extent. `valid_p(check_xy=False)` additionally allows zero-width or zero-height bounds. `is_geographic_envelope()` checks coordinate limits for a nonwrapping longitude/latitude envelope; it does not itself inspect or transform the CRS.

Use `region.equals(other)` when both coordinates and horizontal CRS matter. For backward compatibility, `region == other` compares coordinates only.

### Transforming and exporting geometries

```python
from fetchez.spatial import Region, normalize_geometry

region = Region(-117.3, -117.1, 32.6, 32.8, srs=4326)
projected = region.copy().warp("EPSG:32611")

print(projected.to_string(include_crs=True))
```

`warp()` mutates the region and updates its CRS. It uses 20 samples per edge to estimate the transformed bounding envelope. When the source CRS is absent, supply `default="EPSG:4326"` (or the appropriate source CRS); otherwise `warp()` logs a warning and leaves the region unchanged.

A transformed bounding envelope is not the same as a transformed perimeter polygon. For coverage checks that need the footprint rather than its enclosing rectangle, densify the source polygon before reprojection:

```python
footprint = normalize_geometry(
    projected.to_shapely(density=65),
    src_crs=projected.get_crs(),
    dst_crs="EPSG:4326",
)
```

`to_shapely(density=...)` samples each source edge before constructing the polygon. `normalize_geometry()` transforms the resulting vertices; it does not automatically densify arbitrary input geometries. Both approaches are sampled approximations. They do not provide general antimeridian splitting or a guaranteed error-bounded envelope for arbitrary projections.

For routine CRS transformations prefer `warp()` over the older `transform()` and `transform_densify()` methods, which accept an existing transformer and do not update the stored CRS.

### Manipulating regions

```python
region = Region(-120, -119, 34, 35, srs=4326)
buffered = region.copy().buffer(pct=10)
buffered_m = region.copy().buffer(x_bv="500e", y_bv="500e")
buffered_y = region.copy().buffer(x_bv=0, y_bv="500e")
aligned = region.copy().align(step=region.increment("0.25d"))
tiles = region.chunk(chunk_size=region.increment("0.25d"), snap=True)

other = Region(-119.5, -118.5, 34.5, 35.5, srs=4326)
overlap = region.intersection(other)
combined = region.merge(other)
```

`buffer()`, `align()`, and `warp()` modify the object in place and return it. Use `copy()` to preserve the original region. `chunk()`, `intersection()`, and `merge()` return new regions (or `None` for no intersection) without modifying the input.

`align()` and `chunk()` accept numeric values in native CRS units. Convert increment strings with `Region.increment()` first. Buffering accepts explicit increment strings and automatically uses the region's geographic center for CRS-aware conversion. Numeric zero is allowed for buffer distances, but not for grid increments. Percentage buffering uses coordinate distances, not geodesic polygon buffers. The optional `x_inc` and `y_inc` buffer arguments retain historical multiplication behavior; for ordinary distance buffering, omit them.

### Grid geometry and raster windows

A region and a resolution can define a regular north-up raster grid without opening a raster file:

```python
from fetchez.spatial import Region

region = Region(-120, -119, 34, 35, srs=4326)
dx, dy = region.increment_pair("1s")
nx, ny, gt = region.geo_transform(dx, dy, node="grid")
# nx = 3600, ny = 3600
# gt = (west, dx, 0, north, 0, -dy)
```

`geo_transform()` returns the column count, row count, and six-element GDAL geotransform. For predictable grid bounds, align the extent to the intended resolution first when needed. The default `node="grid"` uses grid-node rounding to avoid losing rows or columns to floating-point truncation. Do not substitute `node="pixel"` when constructing Globato processing grids; it uses a different rounding convention.

When dimensions are known rather than resolution, `region.to_geo_transform(nx, ny)` (or `geo_transform_from_count(nx, ny)`) derives the geotransform directly from the extent and positive dimensions.

For reading a subset of an existing raster, prefer `to_window()` rather than constructing a new grid:

```python
import rasterio
from rasterio.windows import Window

with rasterio.open("input.tif") as src:
    native_region = region.copy().warp(src.crs)
    col, row, width, height = native_region.to_window(
        src.transform, width=src.width, height=src.height
    )
    if width > 0 and height > 0:
        window = Window(col, row, width, height)
        data = src.read(window=window)
        transform = src.window_transform(window)
```

This example requires Rasterio and a raster with a known CRS. `to_window()` accepts a Rasterio `Affine` or GDAL geotransform and returns `(col_off, row_off, width, height)`. It uses an inverse affine transformation and outward rounding to calculate an enclosing integer window, snapping near-integer pixel boundaries and optionally clipping to raster dimensions. For rotated grids the result is an enclosing pixel window, not an exact polygon mask. No resampling or half-pixel shift is performed. The region and raster transform must already use the same CRS.

### Exporting regions

| Method | Result |
| --- | --- |
| `to_list()` | `[west, east, south, north]` |
| `to_bbox()` | `(west, south, east, north)` |
| `to_string(include_crs=True)` | Slash-separated bounds and CRS suffix if associated. |
| `to_dict()` | Named bounds and resolved horizontal CRS. |
| `to_shapely(density=None)` | Shapely rectangle or densified polygon. |
| `to_wkt()` | WKT polygon string. |
| `to_geojson_geometry()` | GeoJSON-compatible geometry dictionary. |
| `to_arcgis_envelope()` | ArcGIS REST envelope dictionary. |
| `format(style)` | Formatted representation, including GMT and filename formats. |

Geometry exports use the current coordinates. Transform to WGS 84 explicitly when producing geographic GeoJSON for interchange.

## Resource footprints and geometry normalization

Unlike a rectangular `Region`, an entry footprint may contain a polygon, multipolygon, line, or another geometry. Fetchez provides `normalize_geometry()` to convert supported representations to Shapely: Region objects, Shapely geometries, GeoJSON geometries and features, Esri REST geometries, WKT strings, WKB bytes, and objects exposing `__geo_interface__`.

```python
from fetchez.spatial import Region, entry_geometry, normalize_geometry

region = Region(-120, -119, 34, 35, srs=4326)
geometry = normalize_geometry(
    "POLYGON ((-120 34, -119 34, -119 35, -120 35, -120 34))",
    src_crs=4326,
    dst_crs=32611,
)

# Resolve an entry footprint using its geometry and geometry_crs fields.
entry = {"geometry": region.to_geojson_geometry(), "geometry_crs": 4326}
footprint = entry_geometry(entry, dst_crs=4326)
```

Supply the source CRS when reprojection is requested and it cannot be discovered from the representation. Conflicting explicit and embedded CRSs are rejected. Empty or absent geometries can return `None`; invalid geometries can raise errors. Bare four-number bounds are deliberately not accepted by `normalize_geometry()` because their coordinate ordering is ambiguous. Construct a `Region` first.

`entry_geometry()` follows the Fetchez convention that missing `geometry_crs` means EPSG:4326 and checks geographic coordinate limits for WGS 84 output.

## Recommendations for workflow and extension authors

- Use `Region` as the common representation of rectangular processing extents rather than introducing another bounding-box class.
- Retain CRS metadata when passing regions between components, and use explicit source and target CRSs for transformations.
- Use `Region.increment()`, `increment_pair()`, and `increment_list()` when a region is available, or the standalone increment parsers otherwise, rather than implementing independent resolution or unit conversion logic.
- Distinguish a rectangular envelope from a polygon footprint, and a grid definition from a raster window.
- Keep grid dimensions, resolution, registration, and alignment consistent between producers and consumers.
- Use explicit bounds and CRS in reproducible recipes rather than relying on repeated geocoding.
- If a general-purpose spatial operation is missing or difficult to use, consider improving `fetchez.spatial` so other extensions can benefit. Keep domain-specific algorithms in their respective extensions.

`fetchez.spatial` is intended to provide shared spatial primitives, not to replace general-purpose geometry libraries, raster processing libraries, or vertical reference transformation tools.
