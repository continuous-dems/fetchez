# ArcGIS feature layers

Use `arcgis_features` to fetch a complete regional subset of an ArcGIS MapServer
or FeatureServer layer that supports GeoJSON and integer object IDs.

```yaml
project:
  name: merrimack-nhd
region: -71.164484177/-70.745515823/42.7120337765/42.8779662235
modules:
  - id: flowlines
    module: arcgis_features
    args:
      url: https://hydro.nationalmap.gov/arcgis/rest/services/NHDPlus_HR/MapServer/3/query
  - id: areas
    module: arcgis_features
    args:
      url: https://hydro.nationalmap.gov/arcgis/rest/services/NHDPlus_HR/MapServer/8/query
```

Run the file with `fetchez run merrimack-nhd.yaml`. Each layer produces one
GeoJSON FeatureCollection in EPSG:4326. Use `where` for an optional attribute
filter and lower `batch_size` if a service accepts fewer than 100 IDs per request.

Fetchez first lists the matching IDs, then downloads and checks every batch.
An empty response with an empty ID inventory produces an empty collection.
Missing, unexpected or duplicate features fail acquisition. The GeoJSON
contains a `fetchez` member with the request, feature count and checksums for
the IDs and features. Fetchez checks these before reusing a cached result.
Use `fetchez run --refresh merrimack-nhd.yaml` to request a new snapshot.
