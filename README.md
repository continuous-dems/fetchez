<p align="center">
  <a href="https://fetchez.readthedocs.io/">
    <img src="https://raw.githubusercontent.com/continuous-dems/fetchez/refs/heads/main/docs/source/_static/fetchez-logo.svg" height="80" alt="Fetchez logo">
  </a>
</p>

<h1 align="center">Fetchez</h1>

<p align="center"><strong>Compose. Fetch. Deliver.</strong></p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-green.svg" alt="MIT License"></a>
  <a href="https://www.python.org/"><img src="https://img.shields.io/badge/python-3.12+-yellow.svg" alt="Python 3.12+"></a>
  <a href="https://badge.fury.io/py/fetchez"><img src="https://badge.fury.io/py/fetchez.svg" alt="PyPI version"></a>
  <a href="https://anaconda.org/conda-forge/fetchez"><img src="https://img.shields.io/conda/vn/conda-forge/fetchez.svg" alt="Conda version"></a>
  <a href="https://cudem.zulip.org"><img src="https://img.shields.io/badge/zulip-join_chat-brightgreen.svg" alt="Join project chat"></a>
  <a href="https://doi.org/10.5281/zenodo.22130386"><img src="https://zenodo.org/badge/DOI/10.5281/zenodo.22130386.svg" alt="DOI"></a>
</p>

---

**Fetchez** is an open-source, extensible Python framework for discovering, retrieving, caching and processing geospatial data.

With Fetchez, compose reusable geospatial data workflows from a common foundation. Access data from established scientific repositories. Configure remote data sources or work with existing local files. Connect the sources to processing components and existing pipelines. Save workflows as recipes to share with friends and colleagues. Compose simple fetches or complex workflows using the same buildings blocks from the **command line**, **Python**, or **YAML**.

Fetchez is part of the [Continuous DEMs Project](https://continuous-dems.readthedocs.io/), an ecosystem of tools for modern, continuous digital elevation model generation. Originally developed for the [CUDEM](https://github.com/ciresdem/cudem) project, Fetchez now serves as a general-purpose geospatial ETL and workflow foundation for projects including [Globato](https://github.com/continuous-dems/globato) and [Transformez](https://github.com/continuous-dems/transformez).

---

## Installation

Basic installation:

```bash
pip install fetchez
```

With optional provider and processing dependencies:

```bash
pip install 'fetchez[full]'
```

For users who prefer conda or need better dependency resolution for scientific packages:

```bash
conda install -c conda-forge fetchez
```

> ⚠️ Conda is especially useful if you plan to work with GDAL, PROJ or other geospatial libraries that are commonly used with Fetchez modules.

## Quickstart

Some examples to get started with:

### Fetch data from a single module.

Fetch all NOS Hydrographic data published on or after 2020 available in the region:

```python
import fetchez

files = fetchez.get(
    "nos_hydro",
    region=[-120, -118, 33, 34],
    min_year=2020,
)
```

### Fetch only what you need.

Fetch a subset of the DTU25 raster, using the `dtu-subset` source bundle in the Fiji region:

```python
files = fetchez.get(
    bundle="dtu-subset",
    region=[177, 178, -18, -17],
)
```

### Compose a processing workflow:

Use the `fetchez build` CLI command to fetch all NOS Chart data, extract the fetched archives and focus only on the `.000` files:

```bash
fetchez build \
  -R -120/-118/33/34 \
  charts \
  extract \
  filename_filter --match .000
```

### Save and reuse a workflows

The same command as above, but export the recipe to a `YAML` file, then use `fetchez run` to run the declarative workflow:

```bash
fetchez build \
  -R -120/-118/33/34 \
  --export charts.yaml \
  charts \
  extract \
  filename_filter --match .000

fetchez run charts.yaml
```

## Bring Your Own Data Source

Fetchez prioritizes **configuration over code**. You can make new datasets accessible through YAML configuration rather than writing Python modules for every provider.

| Generic Module        | Best For                                                                                            |
|-----------------------|-----------------------------------------------------------------------------------------------------|
| **`local_fs`**        | Local files, file lists, and directories                                                            |
| **`http_index`**      | HTTP directory listings and web pages with downloadable assets, with optional FRED spatial indexing |
| **`rest_api`**        | REST/JSON APIs, search responses, pagination, and discovered asset URLs                             |
| **`stac`**            | Spatial and temporal asset catalogs (imagery, elevation, lidar, cloud datasets)                     |
| **`thredds`**         | Scientific THREDDS catalogs and services (HTTPServer, NCSS, WCS, OPeNDAP)                           |
| **`remote_subset`**   | Spatial subsets of compatible remote scientific datasets and rasters                                |
| **`arcgis_features`** | ArcGIS feature services                                                                             |

For example, accessing files from a ScienceBase record can be as simple as configuring `rest_api`:

```yaml
module: rest_api
args:
  url: https://www.sciencebase.gov/catalog/item/5a710077e4b0a9a2e9dafd52
  mode: discover
  parameters:
    format: json
  results_path: files
  url_field: url
  filename_field: name
```

As another example, use the `stac` module to query the Earth Search STAC catalog for Copernicus DEM assets. In this cli example, the `list-only` flag lets you inspect matching entries without downloading them. No Copernicus-specific Python module is needed as the generic `stac` handler works with any STAC catalog.

```bash
fetchez build \
  -R 'loc:san diego, ca' \
  list-only stac \
  --url https://earth-search.aws.element84.com/v1 \
  --collections cop-dem-glo-30 \
  --assets data \
  --limit 100
```

These are generic interfaces—not every service follows the same conventions. Some sources require authentication or provider-specific settings; OPeNDAP endpoints need compatible readers rather than conventional downloads.

**Choosing the right approach:**

- Use a **built-in provider module** when it already captures provider-specific behavior
- Use a **generic module** to configure a new service via YAML
- Write a **custom module or hook** when the source needs specialized discovery or processing logic

## Composable Workflows

Fetchez composes workflows from several component types. Understanding these helps you build effective configurations:

| Component   | Purpose                                                                            |
|-------------|------------------------------------------------------------------------------------|
| **Sources** | Discover and retrieve data from catalogs, APIs, filesystems, or web indices        |
| **Hooks**   | Process entries as they pass through the pipeline (transform, filter, audit, etc.) |
| **Recipes** | YAML files that compose sources, hooks, and options into repeatable workflows      |
| **Bundles** | Pre-packaged collections of sources, hooks, and configurations for sharing         |
| **Readers** | Connect acquired data with downstream processing applications                      |

In `fetchez build`, components are composed left to right: hooks before the first source apply globally, while hooks after a source apply only to that source.

Explore registered components:

```bash
fetchez modules list          # Available data sources
fetchez modules bundles list  # Pre-configured bundles
fetchez hooks list            # Available hooks
fetchez hooks presets list    # Hook presets
```

Fetchez works equally well from Python, alongside the CLI and declarative workflows. For example, this convenience API retrieves NOAA Electronic Nautical Chart files and applies hooks:

```python
import fetchez

files = fetchez.get(
    "charts",
    region=[-120, -118, 33, 34],
    hooks=["unzip", "filename_filter:match=.000", "audit"],
)
```

For custom applications, the module, reader, hook, and recipe interfaces provide more direct control. Python and YAML workflows build on the same extensible component system.

## Extensibility

Fetchez provides registries and execution lifecycles for:

- **Modules and bundles** — Discover data sources and curate reusable collections
- **Hooks and presets** — Inspect, filter, transform, and process entries, files, and streams
- **Readers and streams** — Connect acquired data with downstream processing
- **Recipes, modifiers, and schemas** — Compose, customize, and validate repeatable workflows
- **Plugins and extensions** — Add domain-specific behavior without changing Fetchez core

Contributions don't require Python plugins. A working YAML example, reusable source configuration, documentation for an unfamiliar API, or curated bundle can be a valuable addition. The goal is to make useful workflows easy to **discover, reproduce, adapt, and share**.

## Documentation & Community

Would you like to know more? Check out the [Official Documentation](https://fetchez.readthedocs.io) to learn about:

* **The Python API** Fetch data, process sources, build and validate recipes and more directly in your application.
* **Modular Components** Modules, Bundles, Hooks, Presets, Streams, Readers and more.
* **Composable Recipes** Build reusable YAML-based recipes performing simple fetches or complex workflows.
* **Extensibility** Build custom Fetchez components as external applications or localized plugins.

Questions, ideas, and new source configurations are welcome in the [community chat](https://cudem.zulip.org/) or through [GitHub issues and pull requests](https://github.com/continuous-dems/fetchez).

### Used By

- **[Globato](https://github.com/continuous-dems/globato)** builds reproducible coastal and topobathymetric DEMs using Fetchez discovery and workflows, elevation-specific readers and hooks, MultiStack accumulation, and multi-resolution interpolation
- **[Transformez](https://github.com/continuous-dems/transformez)** integrates Fetchez data acquisition into spatial and vertical-reference transformation workflows
- **[IVERT](https://github.com/continuous-dems/ivert)** provides an independent elevation-validation workflow using ICESat-2 data

Fetchez grew from the CUDEM fetching engine, but its modules, hooks, recipes, and interfaces are designed for broader geospatial engineering applications.

## License

Fetchez is licensed under the [MIT License](LICENSE).

Copyright (c) 2010–2026 Regents of the University of Colorado.
