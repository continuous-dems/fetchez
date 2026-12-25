# Generic remote raster subsetting (`remote_subset`)

The `remote_subset` module acquires a spatial window from a static remote
raster or scientific dataset and writes it as a local GeoTIFF. It is useful
when the source is a large HTTP(S) file rather than a spatial query service.

Unlike `url_fetcher`, it is intended to read only the portions of a file
needed for a requested region. Unlike [THREDDS](thredds.md) NCSS or WCS,
the spatial selection is performed by the client, not by a server-side
subsetting service.

## Choose a backend

| `backend` | Source | Output |
| --- | --- | --- |
| `hdf5` (default) | HDF5 / NetCDF4 with regular 1-D longitude and latitude coordinate arrays | One decoded Float64 variable, WGS 84, NaN nodata |
| `raster` | GDAL-readable remote raster, such as GeoTIFF or COG | One band with its native dtype, CRS, resolution and encoding |

Both backends preserve the native grid without resampling. The HDF5 backend
uses Fetchez's `HttpFile` for HTTP byte-range access; the raster backend uses
Rasterio and GDAL's virtual filesystem.

Rasterio and NumPy are required for subsetting and GeoTIFF output. For
HDF5/NetCDF4 sources, also install the optional dependency: `pip install h5py`.

## YAML: DTU25 mean sea surface

Save this bundle as `dtu_subset.yaml` in `~/.fetchez/modules/bundles/`:

```yaml
name: dtu-subset
modules:
  - module: remote_subset
    args:
      url: https://api.figshare.com/v2/file/download/55747802
      source_name: dtu25_mss
      backend: hdf5
      variable: mss
      x: longitude
      y: latitude
      periodic_x: true
      datatype: mss25
      buffer: 0.1d
      cache_redirects: true
      cache_size: 8388608
      chunk_cache_size: 67108864
```

```sh
fetchez --verbose build -R 178.25/178.65/-18.30/-17.95 dtu-subset
```

This extracts a regional mean sea surface grid near Fiji from a global
NetCDF4 file without explicitly downloading the complete source. The URL
redirects to a short-lived signed download endpoint; `cache_redirects: true`
allows `HttpFile` to reuse that endpoint and renew it if rejected.

To acquire the uncertainty variable instead, change `variable` to `sigma`,
choose a corresponding `source_name`, and set a `datatype` appropriate for
the downstream workflow.

## YAML: USGS 3DEP elevation

```yaml
name: usgs-raster-subset
modules:
  - module: remote_subset
    args:
      url: https://prd-tnm.s3.amazonaws.com/StagedProducts/Elevation/13/TIFF/current/n37w113/USGS_13_n37w113.tif
      source_name: usgs_13
      backend: raster
      band: 1
      datatype: raster
```

```sh
fetchez build -R -112.2/-112.1/36.1/36.2 usgs-raster-subset
```

The output retains the source's NAD83 (EPSG:4269) grid and approximately
1/3 arc-second spacing. This configuration selects a window from one known
tile; it does not discover neighbouring tiles.

## YAML: projected terrain raster

```yaml
name: terrain-subset
modules:
  - module: remote_subset
    args:
      url: https://elevation-tiles-prod.s3.amazonaws.com/geotiff/12/3627/1615.tif
      source_name: terrain
      backend: raster
      band: 1
      datatype: raster
```

```sh
fetchez build -R 138.80/138.84/35.48/35.51 terrain-subset
```

The geographic query is transformed to the source CRS (EPSG:3857). The
output retains the original projected pixel spacing, rather than being
reprojected to WGS 84. Named regions, e.g. `-R 'mt. fuji'`, also work
through the usual Fetchez region resolution.

These source configurations have been exercised in live development tests;
remote file availability and access rules can change.

## Regions and buffers

An explicit region is required. Use `-R` in the CLI, `region` in a recipe,
or `src_region` when constructing the module directly in Python.

The module uses the shared Fetchez `Region` and increment utilities.
Buffering expands the requested region on each side before selecting the
native source window. The default is no buffer.

| `buffer` | Meaning |
| --- | --- |
| `0.1d` | 0.1 degrees |
| `30s` | 30 arc-seconds |
| `"(1/3)s"` | One-third arc-second |
| `500e` | 500 meters |
| `2k` | 2 kilometers |
| `"100e/200e"` | Independent X/Y distances |
| `0` or `null` | No buffer |

Unsuffixed distances use the query CRS's coordinate units. Unit conversions
use the region's geographic center; a linear buffer converted into degrees
is an approximation, not a geodesic polygon buffer.

The query is transformed into the source CRS as needed. Pixel windows are
rounded outward and clipped to the source extent. The result can extend
slightly beyond the requested bounds or cover only part of the request if
the source coverage is smaller. A region with no overlap fails acquisition.

For HDF5 global grids, `periodic_x: true` permits continuous longitude
intervals across the source seam, including negative-longitude requests
against a 0–360 degree axis. Use increasing longitude bounds, for example
`179/181/-19/-17`, not `179/-179/-19/-17`. The source axis must cover a full
360-degree period without a duplicated seam sample. Wrapped CRS
transformations and wrapped geographic queries in the raster backend are
not supported.

## Main options

| Option | Purpose |
| --- | --- |
| `url` | Required HTTP(S) URL of the source file. |
| `backend` | `hdf5` (default) or `raster`. |
| `variable` | Required HDF5 variable path; not used for the raster backend. |
| `x`, `y` | HDF5 coordinate dataset paths; default `longitude`, `latitude`. |
| `periodic_x` | Enable global longitude seam handling for HDF5 (default `false`). |
| `band` | One-based raster band number (default 1). |
| `buffer` | Optional spatial distance or X/Y pair; see above. |
| `source_name` | Readable output filename prefix (default `subset`). |
| `source_version` | Optional caller-supplied version identifier for cache identity. |
| `datatype` / `data_type` | Fetchez entry classification (default `raster`), not the pixel dtype. |
| `max_cells` | Maximum output cell count (default 20,000,000). |
| `timeout`, `read_timeout` | Connection and read timeouts in seconds (defaults 10 and 60). |
| `range_tries` | Maximum transport attempts for a range (default 3), subject to the pipeline retry limit. |
| `block_size` | HttpFile block size in bytes (default 16 KiB). |
| `cache_size` | HttpFile byte-cache budget (default 8 MiB; 0 disables it). |
| `chunk_cache_size` | HDF5 raw-data chunk cache budget (default 64 MiB). |
| `cache_redirects` | Reuse resolved HTTP endpoints for HDF5 (default `false`); enable only for trusted public URLs. |

The four cache/redirect options at the end of the table apply only to the
HDF5 backend. The raster backend uses GDAL's own HTTP transport and cache.

Inspect the installed module options with:

```sh
fetchez build remote_subset --help
```

## Output, caching and inventories

Discovery constructs a normal Fetchez entry without opening the remote
dataset. Acquisition reads the requested window and atomically publishes
one GeoTIFF. The output filename contains a readable prefix and a digest
derived from the source URL, effective region, backend and relevant
variable or band selection, and optional source version.

The full `subset_id` is stored in the entry and GeoTIFF tags. A contribution
identity distinguishes subsets of the same source for downstream consumers.
Transport tuning does not change the subset identity.

An existing output with a matching identity and valid raster structure is
reused unless overwrite is requested. This is not a full pixel-integrity
check or a remote freshness check. Use the standard overwrite control or
change `source_version` when the contents at a stable URL change.
`use_cache` and `refresh` concern discovery and do not force reacquisition.

The requested region is stored in `subset_spec.region`. Actual raster
footprint geometry and source CRS are attached to the entry after successful
acquisition or cache reuse. A discovery-only inventory cannot report verified
source coverage for this module because no remote dataset has been inspected.

HDF5 transport statistics are available in `subset_transport` on freshly
acquired entries and in verbose logs. These count validated range payloads,
not all network traffic. The raster backend does not report HttpFile
statistics.

## Python usage

```python
from fetchez.modules.remote_subset import RemoteSubset
from fetchez.spatial import Region

module = RemoteSubset(
    url="https://api.figshare.com/v2/file/download/55747802",
    source_name="dtu25_mss",
    variable="mss",
    periodic_x=True,
    cache_redirects=True,
    src_region=Region(178.25, 178.65, -18.30, -17.95, srs="EPSG:4326"),
)

module.run()
for entry in module.results:
    module.fetch_entry(entry)
    print(entry["dst_fn"])
```

This illustrates discovery and acquisition directly. Use the ordinary
build/recipe pipeline to execute associated hooks.

The functions `subset_hdf5()`, `subset_raster()` and `write_geotiff()` in
`fetchez.subset` can also be used with already opened local datasets or
compatible remote dataset handles. They do not implement download policy.

## Limitations and troubleshooting

- **Remote access fails:** the source must support the access mechanism
  required by the selected backend. There is no automatic full-download
  fallback. Use `url_fetcher` for complete files, or a provider module or
  spatial query service when available.
- **Unexpected transfer volume:** HTTP ranges do not guarantee small
  transfers. TIFF blocks, HDF5 chunks, coordinate arrays and metadata
  determine the bytes needed. GDAL may read an entire small resource.
- **HDF5 coordinates:** the caller must establish that coordinates represent
  WGS 84 sample centers in degrees. The variable must be a regular 2-D
  `(y, x)` array. The backend handles increasing and decreasing axes,
  `_FillValue`, `missing_value`, `scale_factor` and `add_offset`, but is
  not a general CF interpreter. Classic NetCDF3, curvilinear grids,
  multidimensional selectors and CF `_Unsigned` packing are not supported.
- **Raster encoding:** the raster backend requires a CRS and a north-up,
  unrotated raster. It preserves stored samples, dtype, nodata, validity
  mask, scale, offset, band units and description, and `AREA_OR_POINT`
  where present. Downstream readers must interpret scale and offset as
  appropriate. Multiband output and color-table preservation are not provided.
- **Large windows:** `max_cells` limits the number of output cells, not
  total downloaded bytes or peak memory. Request a smaller region if the
  limit is exceeded.

`remote_subset` is intentionally a selective acquisition module, not a
general-purpose raster processing service. Reprojection, resampling and
other processing remain the responsibility of downstream hooks or callers.
