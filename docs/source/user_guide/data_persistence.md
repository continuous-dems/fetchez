# 🔱 Data Availability & Persistence

Fetchez is a data acquisition framework — we provide the tools to locate and download data from authoritative public repositories, but we do not host the data ourselves.

## What This Means for Users

**Source data can change without warning.** Government agencies reorganize websites, migrate APIs (e.g., WCS 1.0 to 2.0), or decommission servers without notice. A module that fetches perfectly today may encounter a 404 tomorrow.

**Datasets are frequently updated or removed.** Source datasets are actively maintained, reprocessed, or retired by their custodians. The "best available" data for a region can change overnight.

**Remote servers are outside our control.** Providers like NOAA NCEI, USGS, or Copernicus may experience downtime, throttling, or rate limits that we cannot predict or prevent.

## How Fetchez Handles Instability

We strive to keep our modules robust and our index fresh. Fetchez includes:

* **Retry logic** — Failed downloads attempt again automatically
* **Resumable transfers** — Supported HTTP downloads can continue from where they stopped
* **Caching** — Discovery snapshots and acquired files are retained locally to avoid unnecessary remote requests
* **Validation hooks** — Checksum and schema validation catch corrupted or incomplete downloads

Despite these protections, you should design your workflows to tolerate occasional failures.

## Discovery Snapshots and Acquired Data

Fetchez maintains two independent forms of persistence. Together, they support efficient acquisition and reproducible project inputs.

* **Discovery snapshots** record the serialized entries produced by a module's `run()` method, including source URLs, destination paths, metadata and acquisition specifications. They represent a particular discovery operation, not a continuously synchronized remote catalog.
* **Acquired data** consists of the downloaded or materialized source files consumed by subsequent hooks. These files can be reused independently of discovery snapshots.

Discovery snapshots are stored in a hidden `.fetchez_cache` directory beneath each module's output directory. With `--shared-cache`, multiple tiles or workflows can share the same acquired files and discovery snapshots:

```text
shared_cache/
  tnm/
    .fetchez_cache/
      tnm_<module_id>.json
    source.tif
  multibeam/
    .fetchez_cache/
      multibeam_<module_id>.json
    survey.mb57
```

Snapshots are keyed by module invocation identity, not by execution policy. Their age is advisory: Fetchez reports older snapshots but does not automatically expire them. Retain snapshots for historical projects, and refresh them intentionally when you want to discover current resources or incorporate changed module metadata.

## Execution Policies

| Setting | Default | Purpose |
| --- | --- | --- |
| `use_cache` | `true` | Read and write persistent discovery snapshots. |
| `refresh` / `--refresh` | `false` | Bypass an existing snapshot and replace it after successful discovery. |
| `overwrite` / `--overwrite` | `false` | Reacquire existing source artifacts where supported. |
| `resume` / `--no-resume` | `true` | Skip completed recipe batches; disable to rerun them. |

`--refresh` does not imply `--overwrite` or `--no-resume`. A successful empty discovery is a valid snapshot; discovery failures that raise or set `_discovery_failed` preserve an existing snapshot. A cache write failure is logged and leaves the previous snapshot intact. With `use_cache: false`, discovery neither reads nor writes snapshots, even when refresh is requested.

Module authors can set `cache_discovery = False` on the module class when discovery is entirely local or simply constructs acquisition requests. This disables persistent discovery caching regardless of user settings, but does not disable reuse of acquired files. Modules should make this decision based on their discovery behavior and reproducibility requirements.

For a module in a YAML recipe:

```yaml
modules:
  - module: tnm
    args:
      use_cache: true
      refresh: false
      overwrite: false
execution:
  resume: true
```

Runtime recipe refresh applies to configured module definitions; already constructed Python module instances retain their own configuration.

To rerun completed batches while retaining previously discovered and acquired inputs:

```bash
fetchez run --shared-cache shared_cache/ --no-resume project.yaml
```

To update discovery while retaining existing acquired data:

```bash
fetchez run --shared-cache shared_cache/ --refresh --no-resume project.yaml
```

Add `--overwrite` if existing source artifacts also need to be replaced. A remote resource whose URL has not changed may have changed content; refreshing discovery alone will not necessarily detect this.

## Managing Discovery Snapshots

The `cache` CLI searches recursively under `-D/--dir` (the current directory by default). All commands accept repeatable `--module` filters and `--older-than DAYS` (based on snapshot modification time). Filters combine to select matching snapshots.

```bash
fetchez cache info -D shared_cache/
fetchez cache info -D shared_cache/ --module tnm --verbose
fetchez cache clear -D shared_cache/ --older-than 30 --dry-run
fetchez cache clear -D shared_cache/ --module arcgis_features
fetchez cache verify -D shared_cache/
```

`info` reports discovery JSON counts, sizes and ages by module. `clear` removes only selected discovery JSON files, leaving acquired data, lock files and partial transfers untouched. Use `--dry-run` to preview changes and avoid clearing snapshots while jobs are running.

`verify` is read-only and makes no remote requests. It deserializes selected snapshots, resolves relative destinations against the module directory, deduplicates paths, and checks that recorded local files exist and have nonzero size. It reports malformed snapshots, missing or empty files, and unsupported destinations; failures produce a nonzero exit status. A valid empty snapshot is not a failure, but no matching snapshots is not a successful verification.

Verification checks recorded destinations only. It does not validate checksums, file formats, remote resources, or all inputs required by hooks, nested workflows and modules without discovery snapshots. Discovery-only workflows can legitimately reference files that have not yet been acquired.

## Archiving and Reproducing Projects

Preserve the complete shared cache, including hidden `.fetchez_cache` directories, together with recipes, region definitions, local inputs, processing dependencies, and software versions. Relative destination paths within module output directories are restored against the current location, making shared caches portable. Absolute paths to external inputs may require additional preservation or configuration.

Before archiving, run `cache verify` to identify missing recorded artifacts. Restore the project and rerun with discovery caching enabled, refresh and overwrite disabled, and batch resumption disabled if outputs need to be regenerated. Preserve deterministic module configurations and the versions of external plugins and processing libraries as well.

A preserved snapshot is authoritative for the recorded discovery state of that project, not for the current state of its providers. Fetchez can still contact remote services if a snapshot or acquired artifact is missing; verification is not an offline execution guarantee. Reproducing source inputs also does not guarantee bit-for-bit identical processing outputs when software or auxiliary data changes.

## Reporting Issues

If you encounter a broken fetch or a changed endpoint, please [open an issue](https://github.com/continuous-dems/fetchez/issues). This helps the whole community keep up with the changes.

Include:

* The module name you're using
* The error message you received
* The region or dataset you were trying to access
* Whether this worked previously (and when)

We monitor issues closely and prioritize fixes for critical data sources.
