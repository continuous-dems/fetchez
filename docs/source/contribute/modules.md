# 🌎 Adding a New Fetch Module

The most common contribution is adding support for a new data source. Because Fetchez uses dynamic discovery, you do not need to register your module in any central repository!

---

## 🛠️ Steps to Create a Module

1.  **Create the Module File:**
    Create a new Python file in `src/fetchez/modules/` (e.g., `mydata.py`).

2.  **Inherit from FetchModule:**
    Your class must inherit from `fetchez.modules.FetchModule`. You must define the `meta_` class attributes so the CLI and API can discover and index your module. Be sure to include all the relevant metadata for posterity and discoverability.

    ```python
    from fetchez.modules import FetchModule
    from fetchez import cli

    @cli.cli_opts(help_text="Fetch data from MyData Source")
    class MyData(FetchModule):

        name = "mydata"
        meta_category = "Topography"
        meta_desc = "Short summary of the dataset (e.g., Global Lidar Synthesis)"
        meta_agency = "Provider Name (e.g., USGS, NOAA)"
        meta_tags = ["lidar", "elevation", "high-res"]
        meta_coverage = "Coverage Area (e.g., CONUS, Global)"
        meta_resolution = "Nominal Resolution (e.g., 1m)"
        meta_license = "License Type (e.g., Public Domain, CC-BY)"
        meta_urls = {
            "home": "[https://provider.gov/data](https://provider.gov/data)",
            "docs": "[https://provider.gov/docs](https://provider.gov/docs)"
        }

        def __init__(self, product=None, **kwargs):
            super().__init__(name='mydata', **kwargs)
			self.products = products
			self._update_module_config(
				product=product,
			)
            # Initialize your specific headers or API endpoints here


        def run(self):
            # 1. Construct the download URL based on self.wgs_region
            # Note: APIs expect geographic coordinates! Use self.wgs_region
            # for web queries, and defer native self.region spatial logic to hooks.
            if self.wgs_region:
                api_bbox = f"{self.wgs_region.xmin},{self.wgs_region.ymin},{self.wgs_region.xmax},{self.wgs_region.ymax}"
            # 2. Use core.Fetch(url).fetch_req(...) to query the API for download urls
            # 3. Add successful download urls and attributes to the results with `self.add_entry_to_results'
            self.add_entry_to_results(
                url="https://my_fav_data_provider.org/data/data_file.zip",
                dst_fn="data_file.zip",
                data_type="zipped xyz data",
                agency="My Fav Data Provider!",
                date=2020,
                license="Public Domain",
            )
    ```

3. **Module Identity and Configuration**
   Fetchez assigns each configured module a deterministic `module_id`. This identity is shared by framework features such as discovery caching, bundle expansion, and module deduplication.

   Constructor arguments are captured automatically and included in the module's identity configuration. In most cases, module authors do not need to manually register arguments that affect discovery or output.

   ```python
   class MyData(FetchModule):
       name = "mydata"

       def __init__(
           self,
           product=None,
           date_start=None,
           date_end=None,
           **kwargs,
       ):
           super().__init__(**kwargs)

           self.product = product
           self.date_start = date_start
           self.date_end = date_end
   ```

   In this example, `product`, `date_start`, and `date_end` automatically participate in the module identity, so changing any of them produces a different `module_id`.

   Fetchez canonicalizes the captured configuration before generating the identity. Runtime-only settings such as output location and cache usage are excluded, while values such as mappings, sets, regions, and constructor defaults are normalized so equivalent configurations produce stable identities.

   `_update_module_config()` is still available for cases where the module's effective configuration changes after construction, or where an identity-relevant value cannot be represented directly by the constructor arguments:

   ```python
   class MyData(FetchModule):
       name = "mydata"

       def __init__(self, product=None, **kwargs):
           super().__init__(**kwargs)

           self.product = self._normalize_product(product)

           # Only needed when the effective identity differs from the
           # automatically captured constructor configuration.
           self._update_module_config(product=self.product)
   ```

   A useful rule is:

   > Constructor arguments participate in module identity automatically. Use `_update_module_config()` only when the effective module configuration changes or needs additional normalization after construction.

4. **Rebuild the module cache**
   Run `fetchez modules update-cache`

5.  **Test It:**
    Run `fetchez run mydata --help` to ensure it loads correctly.

## Handling Dependencies & Imports

Fetchez aims to keep its core footprint small. If your new module or plugin requires a non-standard library (e.g., `boto3`, `pyshp`, `netCDF4`):

1.  **Do Not Add to Core Requirements:** Do not add the library to the main `dependencies` list in `pyproject.toml`.
2.  **Add to Optional Dependencies:** Open `pyproject.toml` and add your library to a relevant group under `[project.optional-dependencies]`. If no group fits, create a new one (e.g. `netcdf = ["netCDF4"]`).
3.  **Soft Imports:** Wrap your imports in a `try/except ImportError` block so the module does not crash the CLI for users who don't use that specific data source.
4.  **Document It:** Clearly list the required packages (and the install command) in the class docstring.

	**Example:**

	```python
	# fetchez/modules/mys3.py
    from fetchez.core import FetchModule

	try:
        import boto3

        HAS_BOTO = True
    except ImportError:
        HAS_BOTO = False


    @cli.cli_opts(help_text="Fetch data from AWS")
    class MyS3Fetcher(FetchModule):
        """Fetches data from private S3 buckets.

        **Dependencies:**
        This module requires `boto3`.
        Install via: `pip install "fetchez[aws]"`
        Or:          `pip install boto3`
        """

        def run(self):
            if not HAS_BOTO:
                logger.error("Missing dependency 'boto3'. Please run: pip install 'fetchez[aws]'")
                return

            # Proceed with fetching...
	```


## Sharing an HTTP Session

Each `core.Fetch` creates its own HTTP session, which is enough for independent requests. If a provider needs several requests in one session, for example to set a cookie before a download, open the session in `fetch_entry()` and pass it to each request:

```python
from fetchez import core
from fetchez.modules import FetchModule


class MyPortal(FetchModule):
    name = "myportal"

    def fetch_entry(
        self, entry, check_size=True, retries=core.DEFAULT_TRIES, verbose=True
    ):
        try:
            with core.fetchezSession() as session:
                # The portal sets its cookie on this page.
                portal = self.make_fetch("https://portal.example/project", session=session)
                with portal.fetch_req(tries=retries):
                    pass

                download = self.make_fetch(entry["url"], session=session)
                entry["status"] = download.fetch_file(
                    entry["dst_fn"],
                    overwrite=self.overwrite,
                    check_size=check_size,
                    tries=retries,
                    verbose=verbose,
                )
        except core.FetchCancelled:
            raise
        except Exception:
            entry["status"] = -1
            raise
        return entry["status"]
```

* **Ownership:** you close the session you open. `Fetch` only closes a session it created, through `with core.Fetch(url) as fetch:` or `fetch.close()`.
* **Headers:** headers passed to `Fetch` win over the session's. Without them, the Fetchez defaults, such as the user agent, fill in only what the session does not set.
* **Authentication:** `Fetch(auth=...)` wins over an `Authorization` header passed to `Fetch`, which wins over `session.auth`. For a login that redirects to another host, also give the credentials to the session, with `core.fetchezSession(rauth=auth)`: only these follow the redirect.
* **Threads:** entries can be fetched at the same time, and a session is not guaranteed to be thread-safe. Open one in each `fetch_entry()` call instead of sharing one across the module.
* **Discovery cache:** `run()` is skipped when its results are cached, so do not rely on a session from `run()`. Never put cookies, tokens or a session into an entry or a constructor argument: entries are saved to disk, and arguments are part of the module's identity.
* **Random access:** `core.HttpFile(url, session=session)` reads parts of a remote file on the same session.

The `wadnr` module is a complete example.

## Module Tests

Module tests should use mocked or synthetic responses wherever possible to ensure the standard test suite remains fast, reproducible, and independent of external services.

Tests requiring access to live data providers must be decorated with `@pytest.mark.health`. These tests are automatically skipped during normal test execution and can be explicitly enabled with `pytest -m health`.

Health checks should minimize network traffic and server-side processing, preferably inspecting response headers, small byte ranges, or limited catalog responses rather than downloading complete datasets.

> See [Entry Points](entry_points.md) for more information about registering your modules.
