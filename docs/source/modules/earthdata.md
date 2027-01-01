# Earthdata (CMR and Harmony)

The `earthdata` module provides a generic interface to NASA Earthdata through the Common Metadata Repository (CMR) and Harmony. It can discover and download satellite and other Earth science products, or request server-side spatial and temporal subsets of supported collections.

Unlike modules dedicated to a single dataset, `earthdata` is configured using a collection's short name, provider, version and optional temporal and filename filters. Fetchez also provides shortcuts for commonly used Earthdata products.

## Discovery and acquisition

Earthdata supports two modes:

| Mode               | Option                   | Description                                                                               |
|--------------------|--------------------------|-------------------------------------------------------------------------------------------|
| CMR granule search | `subset=False` (default) | Discover matching granules and download the original files.                               |
| Harmony subsetting | `subset=True`            | Submit an asynchronous subset job, wait for processing and download the resulting files. |

Use CMR when you need original granules, or when a collection does not support Harmony. Use Harmony when you only need a small portion of a larger dataset and the collection supports server-side subsetting.

Both modes produce ordinary Fetchez entries, which can be used with the existing acquisition, hook and recipe infrastructure. Subsetting is performed by Harmony, not by a local Fetchez reader.

## Authentication

Many Earthdata products require a free [Earthdata Login](https://urs.earthdata.nasa.gov/) account. Although CMR metadata is generally public, downloading the files and submitting Harmony requests may require authentication.

Fetchez looks for credentials in the following environment variables:

- `EARTHDATA_USERNAME`
- `EARTHDATA_PASSWORD`

Alternatively, configure a `~/.netrc` file containing an entry for the Earthdata Login host:

```text
machine urs.earthdata.nasa.gov
    login YOUR_USERNAME
    password YOUR_PASSWORD
```

On Unix-like systems, restrict access to this file:

```bash
chmod 600 ~/.netrc
```

Environment variables take precedence when both are set. If credentials are unavailable or rejected, the current credential initialization may prompt interactively. Configure credentials ahead of time when running unattended workflows.

Some services also require you to authorize their applications in your Earthdata Login profile. If Harmony returns a login or application approval page instead of job metadata, sign in to Earthdata Login and review your authorized applications.

```{note}
Keep credentials out of recipes, command-line module arguments and version-controlled files. Earthdata's authentication handler only injects its Basic Authorization header into HTTPS requests to `earthdata.nasa.gov` or its subdomains.
```

## Module options

| Option            | Default | Description                                                                                                                               |
|-------------------|---------|-------------------------------------------------------------------------------------------------------------------------------------------|
| `short_name`      | `ATL03` | CMR collection short name. Wildcards are supported for CMR searches. For generic Harmony requests, use a supported collection identifier. |
| `provider`        | `""`    | CMR provider, such as `NSIDC_CPRD`.                                                                                                       |
| `version`         | `""`    | Collection version, such as `"007"`. Keep leading zeros.                                                                                  |
| `time_start`      | `""`    | Start of the temporal search interval.                                                                                                    |
| `time_end`        | `""`    | End of the temporal search interval.                                                                                                      |
| `filename_filter` | `None`  | CMR producer granule ID pattern. The module adds leading and trailing wildcards if absent.                                                |
| `subset`          | `False` | Request a Harmony subset rather than original granules.                                                                                   |
| `subset_job_id`   | `None`  | Existing Harmony job ID to poll instead of submitting a new job.                                                                          |
| `harmony_ping`    | `None`  | Perform a job status or control operation for an existing job.                                                                            |
| `strict_search`   | `True`  | Raise an exception when CMR discovery fails instead of treating the failure as an empty result for the current execution.                 |

The usual Fetchez region, output directory, discovery cache and acquisition overwrite options also apply. Regions are normalized to WGS84 for Earthdata requests.

Use explicit UTC dates or timestamps (for example, `2025-01-01T00:00:00Z`) and quote versions and dates in YAML.

The CMR-specific options `provider` and `filename_filter` are not Harmony job filters.

## Examples

### Download original ICESat-2 granules

Use the generic module with a collection short name and a spatial and temporal extent:

```python
import fetchez

files = fetchez.get(
    "earthdata",
    region="-118.75/-118.5/33.75/34.0",
    short_name="ATL03",
    provider="NSIDC_CPRD",
    version="007",
    time_start="2025-12-23T00:00:00Z",
    time_end="2026-12-23T00:00:00Z",
    outdir="./data",
)
```

This discovers matching ATL03 photon-height granules through CMR and acquires the original files. Full granules can be large; use the Harmony example below if only a regional subset is needed.

### Find an auxiliary granule by filename

The `filename_filter` option is particularly useful for matching related ICESat-2 products, such as finding an ATL08 granule corresponding to an ATL03 granule.

```python
files = fetchez.get(
    "icesat2",
    short_name="ATL08",
    version="007",
    filename_filter="20241107234251_08052501_007",
    outdir="./data",
)
```

This searches by producer granule ID without requiring a specific region. The pattern is matched within the granule ID, rather than against a local filename.

A successful search may return no matching files. This is distinct from a failed CMR request.

### Request an ICESat-2 subset with Harmony

The `icesat2` shortcut maps supported ATL03 and ATL08 versions to the corresponding Harmony collection identifiers.

```python
files = fetchez.get(
    "icesat2",
    region="-118.75/-118.5/33.75/34.0",
    short_name="ATL03",
    version="007",
    subset=True,
    time_start="2025-12-23T00:00:00Z",
    time_end="2026-12-23T00:00:00Z",
    use_cache=False,
    outdir="./data",
)
```

The module submits a Harmony job, polls its status and discovers the output files when processing completes. Fetchez then acquires the discovered files normally.

Harmony processing can take several minutes or longer, depending on the number and size of input granules and service load. Large jobs may enter a preview state; Fetchez requests that Harmony skip the preview and resumes paused jobs as needed.

For other Harmony-supported collections, use `earthdata` with `subset=True` and the appropriate collection concept ID as `short_name`.

### Use Earthdata in a recipe

The following module declaration can be included in the `modules` section of a Fetchez recipe or as a moudle Bundle. Set the workflow's region and output directory as usual.

```yaml
modules:
  - module: icesat2
    args:
      short_name: ATL03
      version: "007"
      subset: true
      time_start: "2025-12-23T00:00:00Z"
      time_end: "2026-12-23T00:00:00Z"
      use_cache: false
```

Add hooks or combine the module with other data sources just as you would for other Fetchez modules. ICESat-2 photon classification, elevation processing and vertical datum transformations require appropriate readers and processing components; they are not performed by the Earthdata acquisition module itself.

Use `fetchez modules info earthdata` or `fetchez modules info icesat2` to inspect registered module information.

## Dataset shortcuts

| Module      | Default product        | Description                                                                                           |
|-------------|------------------------|-------------------------------------------------------------------------------------------------------|
| `earthdata` | ATL03                  | Generic CMR and Harmony interface.                                                                    |
| `icesat2`   | ATL03, version `007`   | ICESat-2 granules; includes Harmony collection mappings for ATL03 and ATL08 versions `006` and `007`. |
| `swot`      | `SWOT_L2_HR_Raster_2*` | SWOT products selected using the `product` argument.                                                  |
| `mur_sst`   | `MUR-JPL-L4-GLOB-v4.1` | MUR global sea surface temperature products.                                                          |

For example, to discover SWOT raster products, use the `swot` module and set `product="L2_HR_Raster_2"` if needed. Other Earthdata collections can be accessed directly through `earthdata` without adding a dedicated module.

Harmony support depends on the collection and service configuration. Do not assume every CMR collection or every product version is available through Harmony. Verify the collection identifier when requesting a version not covered by the ICESat-2 shortcut.

## Working with existing Harmony jobs

For long-running or application-managed workflows, an existing job can be supplied using `subset_job_id` with `subset=True`. This avoids submitting a new job when the module performs discovery.

The module also exposes `harmony_ping_for_status(job_id, ping_request="status")` for Python applications that manage jobs themselves. Supported operations are `status`, `pause`, `resume`, `cancel` and `skip-preview`.

```python
from fetchez.modules.earthdata import IceSat2

module = IceSat2(
    subset=True,
    subset_job_id="YOUR_JOB_ID",
    use_cache=False,
)

status = module.harmony_ping_for_status("YOUR_JOB_ID")
print(status)
```

The `harmony_ping` module option can be used together with `subset_job_id` for a control or status-only operation, rather than normal discovery. Use `use_cache=False` for these operations.

Stopping local Fetchez polling does not automatically cancel a remote Harmony job. Use an explicit cancel operation if you intend to cancel server-side processing.

## Error handling

A failed search is not evidence that a dataset or granule does not exist. By default, CMR discovery raises `EarthdataSearchError` if the request fails or the response cannot be interpreted as a valid granule search result.

```python
from fetchez.modules.earthdata import EarthdataSearchError

try:
    files = fetchez.get(
        "icesat2",
        short_name="ATL08",
        version="007",
        filename_filter="20241107234251_08052501_007",
    )
except EarthdataSearchError as exc:
    print(f"CMR lookup failed: {exc}")
    raise
```

Set `strict_search=False` only when the workflow can safely proceed without results from a failed CMR search. Fetchez logs a warning and marks discovery as failed, rather than caching the empty result as a successful search.

This module-level option is distinct from `ignore_failures=True`, which controls failure tolerance at the Fetchez execution level.

Harmony submission errors and polling request failures propagate through the acquisition exception contract (`FetchError`, including structured `FetchHTTPError` where applicable). Polling tolerates a bounded number of consecutive exhausted request failures, but continues for valid running jobs. Local cancellation propagates to the caller.

Unsuccessful terminal jobs, including jobs reported as `failed`, `canceled`, or `complete_with_errors`, do not produce a successful discovery snapshot. An HTTP 400 response is not automatically interpreted as an empty search.

## Discovery caching

Fetchez can cache discovered entries independently of downloaded files. A successful empty CMR search may be cached; failed discovery must not be treated as a valid empty snapshot.

Harmony results are associated with a remote job and their download links may expire. For applications managing Harmony jobs themselves, or whenever fresh result links are required, use `use_cache=False`. Use `refresh=True` when you want to refresh a discovery snapshot rather than reuse it.

These options control discovery, not replacement of already acquired files. Use the normal `overwrite` option when existing local files need to be replaced.

## Current limitations

- CMR discovery currently requests a single page of up to 2,000 granules. Divide larger searches into smaller regions or time intervals to avoid incomplete discovery.
- Use one filename filter per search; multiple comma-separated patterns are not currently combined into a single effective search.
- Harmony subsetting is collection-specific. The module does not provide arbitrary server-side variable selection or a general Harmony request builder.
- Harmony result links are selected by supported file extensions (`.h5`, `.nc`, `.tif` and `.tiff`). Query parameters are retained for acquisition but omitted from local filenames.
- Granule availability, publication delays, service outages and remote processing times are controlled by the provider. A successful search reflects availability at the time it was made.

## Further reading

- [NASA Earthdata Search](https://search.earthdata.nasa.gov/)
- [Earthdata Login](https://urs.earthdata.nasa.gov/)
- [Common Metadata Repository](https://cmr.earthdata.nasa.gov/)
- [Harmony](https://harmony.earthdata.nasa.gov/)
