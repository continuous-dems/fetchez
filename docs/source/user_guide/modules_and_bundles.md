# 🌎 Modules & Bundles

Modules are Fetchez's data sources. Each one knows how to discover and retrieve a particular dataset — a government API, a cloud catalog, a REST service, or a directory on your own disk.

Fetchez ships with [more than 100 registered modules](/modules/index.md) covering bathymetry, topography, imagery, lidar, nautical charts, and more. Alongside those provider-specific modules, Fetchez lets you reach new datasets **through configuration first**, without writing Python.

> **Running example:** In [Usage](usage.md) we used the `stac` module to find Copernicus DEM tiles around San Diego. This page explains what that module is, how its arguments work, and how to group modules into reusable bundles.

## Module Reference

For detailed documentation of individual modules, including configuration, examples, and limitations, see the [Module Catalog](/modules/index.md).

Not every registered module has a dedicated documentation page. Use the `fetchez modules` CLI commands or the `ModuleRegistry` to discover additional built-in and extension-provided modules.

```{toctree}
:maxdepth: 2

/modules/index
```

## Two Kinds of Module

| Kind | What it is | When to use it |
|------|------------|----------------|
| **Provider modules** | Named modules that encode provider-specific behaviour for a known dataset | A module already exists for your dataset |
| **Generic modules** | Configurable interfaces for whole classes of service or acquisition mechanism | You need a new source and don't want to write Python |

Both kinds behave identically once registered: they appear in `fetchez modules list`, accept arguments, and can be chained with hooks.

### Generic Modules

These modules cover most "new dataset" situations without requiring new code:

| Generic module | Best for |
|----------------|----------|
| **`local_fs`** | Files, file lists, and directories already on your machine |
| **`fred_local`** | Spatial discovery from a named FRED index or a path to a FRED GeoJSON file |
| [**`http_index`**](/modules/http_index.md) | HTTP directory listings and web pages linking to downloadable assets, with optional FRED spatial indexing |
| [**`rest_api`**](/modules/rest_api.md) | REST/JSON APIs, search responses, pagination, and discovered asset URLs |
| [**`stac`**](/modules/stac.md) | Spatial and temporal asset catalogs, including imagery, elevation, lidar, and other cloud datasets |
| [**`thredds`**](/modules/thredds.md) | Scientific THREDDS catalogs and services including HTTPServer, NCSS, WCS, and OPeNDAP |
| [**`remote_subset`**](/modules/remote_subset.md) | Spatial subsets of static remote HDF5/NetCDF4 grids and GDAL-readable rasters, without an explicit full-file download |

`fred_local` includes usable WGS 84 feature geometry from its index in
discovery entries. The `inventory` hook can export that geometry during a
discovery-only build.

### Provider Modules

Provider modules wrap a specific service and handle its quirks for you — authentication schemes, pagination conventions, product naming, and data-type defaults. Examples include `tnm` (USGS 3DEP elevation), `copernicus` (Copernicus DEM), `charts` (NOAA Electronic Nautical Charts), `nos_hydro` (NOS hydrographic surveys), and `margrav` (Marine Gravity).

Prefer a provider module when one exists. Reach for a generic module when it doesn't, and write a [custom module](../contribute/index.md) only when the source genuinely needs specialised discovery logic.

## Configuring a Module

Every module exposes its own arguments. Discover them with `--help`:

```bash
fetchez build stac --help
fetchez build tnm --help
```

Arguments follow the component they configure, so in a chain each module's flags sit directly after its name:

```bash
fetchez build \
  -R 'loc:san diego, ca' \
  stac \
  --url https://earth-search.aws.element84.com/v1 \
  --collections cop-dem-glo-30 \
  --assets data \
  tnm \
  --products 1m
```

Here `--url`, `--collections`, and `--assets` belong to `stac`, while `--products` belongs to `tnm`.

### Specifying a Region

Many modules accept a region of interest, which Fetchez passes through as `-R`. Three forms are accepted:

```bash
-R 'loc:san diego, ca'          # A named place
-R -117.3/-116.8/32.6/33.0      # West/East/South/North
-R my_location.geojson          # A vector file
```

Named-place lookup is convenient interactively; explicit bounds are preferable in recipes, where reproducibility matters more than brevity.

## Module Bundles

Bundles are YAML files that group modules — optionally with preset arguments and hooks — so a common combination can be invoked by a single name. Bundles are used anywhere a module is used, including inside other bundles.

### Defining a Bundle

Place the file in your `~/.fetchez/modules/bundles/` plugin folder:

```yaml
name: grav_and_bath
description: >
  Some fast bathymetry data sources.
modules:
  - id: gravity_reference
    module: margrav
    args:
      weight: .01
  - id: hydro_surveys
    module: nos_hydro
    args:
      datatype: "xyz"
      weight: .35
    hooks:
      - name: unzip
      - name: set_datatype
        args:
          data_type: "nos_xyz"
  - id: nautical_charts
    module: charts
    args:
      weight: .15
    hooks:
      - name: extract
      - id: chart_file_filter
        name: filename_filter
        args:
          match: ".000"
          stage: "file"
      - name: set_datatype
        args:
          data_type: "charts_000"
```

Note how each module carries its own `hooks` block. Those hooks apply only to that module's entries — the same scoping rule described in [Usage](usage.md), expressed in YAML.

### Running a Bundle

Your new `grav_and_bath` bundle is registered in the `BundleRegistry` and available from the CLI:

```bash
fetchez build -R 'loc:portland, me' grav_and_bath
```

### Using a Bundle in a Recipe

Bundles can also be referenced from recipes, or from other bundles:

```yaml
project:
  name: "my_harbor"

region: 'loc:portland, me'

modules:
  - bundle: grav_and_bath
    args:
      weight: 1.0
```

### Customizing a Bundle with `overrides` or `args`

#### Overrides

Use **`overrides`** on a bundle reference to change existing module or hook configuration without copying the bundle into a new YAML file. This is the preferred syntax for new recipes. Give repeated or important module and hook occurrences explicit `id` values in their definitions, as in the bundle above, so an override can target one occurrence reliably.

```yaml
modules:
  - bundle: grav_and_bath
    overrides:
      modules:
        - id: hydro_surveys
          args:
            weight: 0.6
        - id: nautical_charts
          hooks:
            - id: chart_file_filter
              args:
                match: ".001"
```

The override changes only the named fields. Other module arguments, hooks, and their order are retained. Nested dictionaries merge recursively; ordinary lists and scalar values replace their previous values. `overrides` does **not** add, remove, or reorder module or hook entries.

For component collections such as `modules` and `hooks`, Fetchez matches an explicit `id` first, or a unique `module` / hook `name` when no ID is supplied. Missing targets and ambiguous names raise an error; if both an ID and a name are supplied, they must match the same component. IDs are scoped to the containing collection, so different modules may reuse the same local hook ID. Generated labels such as `entry_1` and `hook_1` are for runtime display and should not be used as stable selectors in YAML overrides.

**`args` vs. `overrides`:** `args` on an individual `module` supplies its constructor options; `overrides` on a `bundle` reference customizes members of the existing bundle. Existing `args.weight` on a bundle reference still **multiplies** member weights rather than replacing an individual module's weight:

```yaml
modules:
  - bundle: grav_and_bath
    args:
      weight: 0.5  # Existing bundle-wide multiplier
    overrides:
      modules:
        - id: gravity_reference
          args:
            weight: 0.02  # Explicit value in the expanded bundle
```

The bundle's `select` filtering, inherited `hooks`, and `append_hooks` composition options remain available and retain their existing meanings. Explicit overrides are applied to expanded bundle members, including nested module hooks; they are not a replacement for selection, weight propagation, or appending hooks. Legacy bundle syntax continues to work unchanged.

For direct Python use, `BundleRegistry.resolve("grav_and_bath", overrides={...})` returns a customized **unexpanded** YAML definition; bundle references within it are not recursively expanded by `resolve()`. See [Identity in Fetchez](identity_guide.md) for the distinction between workflow IDs and source/cache identity.

#### Args

Use **`args`** on a bundle reference to change existing module or hook configuration without copying the bundle into a new YAML file. `args` only replaces arguments explicitly present in the expanded module configurations.

```python
source = {
    "bundle": "example-elevation",
    "args": {
        "buffer": "5000m",
    },
}
```

The `args` updates every instance of the `buffer` arg in the expanded bundle, leaving expanded modules without the `buffer` arg as originally defined, without adding new args to existing definitions. An exception is raised if an argument doesn't exist in any of the expanded modules.

Both `args` and `overrides` can be used on the same bundle:

```python
source = {
    "bundle": "example-elevation",
    "args": {
        "buffer": "5000m",
    },
    "overrides": {
        "modules": [
            {
                "id": "source_a",
                "args": {
                    "buffer": "10000m",
                },
            },
        ],
    },
}
```

Where `overrides` gets applied after `args`, so in the case above, `source_a` would recieve a final buffer argument of 10000m and other sources would receive a buffer argument of 5000m.

### Command-line overrides: `--set` and `--select`

The `fetchez build` command accepts the same targeted overrides without creating a recipe file. Put `--set` **after the bundle name**; it applies to that bundle reference, not to every module in the pipeline.

```bash
fetchez build -R 'loc:portland, me' grav_and_bath \
  --set 'modules[id=hydro_surveys].args.weight=0.6' \
  --set 'modules[id=nautical_charts].hooks[id=chart_file_filter].args.match=.001'
```

The general form is `--set 'PATH=VALUE'`. For bundle members, paths start with `modules[id=...]` (or `modules[module=...]` when that module name is unique). To target a hook attached to a module, continue with `.hooks[id=...]` or `.hooks[name=...]`. Follow the selector with a dotted configuration field, typically `.args.OPTION`. Multiple `--set` flags can target different fields on the same component.

| CLI override | Effect |
|---|---|
| `modules[id=hydro_surveys].args.weight=0.6` | Change one module's weight |
| `modules[module=margrav].args.weight=0.02` | Target a module by its unique registered name |
| `modules[id=nautical_charts].hooks[id=chart_file_filter].args.match=.001` | Change a module-local hook |

Use `--select` to filter bundle members **before** targeted overrides:

```bash
fetchez build -R 'loc:portland, me' grav_and_bath \
  --select module=nos_hydro \
  --set 'modules[id=hydro_surveys].args.weight=0.6'
```

`--select KEY=VALUE` matches existing configuration fields (including dotted fields such as `args.datatype`); slash-separated values are alternatives. `--set` instead changes an existing field. A `--set` selector that doesn't match any remaining member, or matches multiple members by name, raises an error.

**Values and quoting:** the CLI parses `VALUE` as YAML: `true`, `0.6`, `null`, and `[a, b]` become their respective types. Quote the whole `PATH=VALUE` expression to protect brackets, spaces, and shell metacharacters. For string values that would otherwise be interpreted as another YAML type, quote the value *inside* the expression as well. Component IDs are preferred over names because IDs distinguish repeated occurrences. Automatically generated runtime IDs are not reliable YAML/CLI selectors.

For the short syntax reference, use `fetchez build grav_and_bath --help`. To inspect the generated recipe before running it, add `--export my_recipe.yaml` to `fetchez build` (before the bundle name). The export contains the declarative `overrides` mapping, not the fully expanded result.

### Selecting Bundle Members

The `select` key narrows a bundle to specific members at runtime, using dotted paths into their existing YAML definitions:

```yaml
modules:
  - bundle: my_sources
    select:
      module:
        - copernicus
        - margrav
      args.format: GeoTIFF
```

Selection rules:

* Dotted paths such as `args.products` select against the module's existing configuration
* Multiple keys are ANDed; multiple values for one key are ORed
* Members that don't define the selected path are **kept**, so helper modules pass through unchanged
* A path that exists on no member raises an error
* Selection happens before recursive bundle expansion and default argument propagation

From the CLI:

```bash
fetchez build -R '<W/E/S/N>' grav_and_bath --select module=nos_hydro
```

## Extending Modules and Bundles

Fetchez is generic by design. To ship your own modules or bundles as an installable extension, create a `modules` directory in your project — Python files defining modules, and/or a `modules/bundles` directory of YAML bundles — then register them in `pyproject.toml`:

**Modules**

```toml
[project.entry-points."fetchez.modules"]
my_project_modules = "my_project.modules"
```

**Bundles**

```toml
[project.entry-points."fetchez.modules.bundles"]
my_project_bundles = "my_project.modules.bundles"
```

Anything registered this way becomes discoverable through `fetchez.registry` and appears in `fetchez modules list` alongside the built-ins. For local, non-distributed work, drop the same files into `~/.fetchez/modules/` instead — see [Plugins & Extensions](plugins_and_extensions.md).

---

**Next up:** See [Hooks & Presets](hooks_and_presets.md) to learn how to process the data your modules retrieve.
