# Vector streams

**`VectorReader`** reads vector layers into a `vector-stream` of chunk dictionaries. Each chunk holds a number of features: their geometries, their attributes and their feature IDs. The reader exposes source attributes without domain-specific interpretation, subject to the conversions performed by Pyogrio and GDAL. It doesn't look for elevations or any other meaning in them.

## Reading features

The implementation is `fetchez.streams.readers.vector.VectorReader` (registered reader name: `pyogrio`). It reads Shapefile, GeoPackage, GeoJSON and the other vector formats that Pyogrio opens, a zipped Shapefile included. Pyogrio and Shapely are installed with Fetchez.

```python
from fetchez.streams.readers.vector import VectorReader

reader = VectorReader(
    "buildings.gpkg",
    layer="footprints",
    columns=["height", "source"],
    where="height > 10",
    chunk_size=10_000,
)

for chunk in reader.yield_chunks():
    for geometry, height in zip(chunk["geometry"], chunk["fields"]["height"]):
        if geometry is not None and not geometry.is_empty:
            print(height, geometry.bounds)
```

In a stream, select the `pyogrio` profile:

```python
from fetchez.api import read

stream = read("buildings.gpkg", region=[-124.1, -124.0, 44.5, 44.7]).pipe(
    "stream-init",
    profile="pyogrio",
    columns=["height"],
)
```

It isn't the default of the `vector` data type, since other installed readers can produce another stream from the same files.

### Reader options

| Option | Meaning |
| --- | --- |
| `path` | Any vector source that Pyogrio can open. |
| `layer=None` | Layer name or index. The first layer by default. |
| `columns=None` | Names of the attributes to read. All by default, none with `[]`. An unknown name is an error. |
| `where=None` | OGR SQL condition that the features have to meet, such as `"height > 10"`. |
| `chunk_size=50000` | Largest number of features in one chunk. |
| `region=...` | Select features using the region's bounding envelope in the effective horizontal source CRS. A region without a CRS is interpreted as EPSG:4326. Ignored for nonspatial tables. |
| `src_srs=...` | CRS of the coordinates, overriding the one that the source declares. Required for regional selection when the source CRS is unknown. |

### Spatial selection and CRS

The reader uses the shared `fetchez.spatial.Region.warp()` and `Region.to_bbox()` methods to transform the requested region into the effective horizontal source CRS and pass its bounding envelope to Pyogrio. The original region is not modified.

- Regions with an explicit CRS retain that CRS as the starting point for the transformation. Regions without one are interpreted as EPSG:4326.
- The source CRS is taken from `src_srs`, when supplied, or from the layer's declared CRS. If neither is available, regional selection of a spatial layer raises a `ValueError`. Reading without a region still works normally.
- Compound CRSs and extended CRS strings such as `EPSG:32631+mllw` are resolved horizontally for spatial selection. The complete effective CRS is retained in the chunk's `crs` field.
- Invalid region bounds are rejected for spatial layers. A region is ignored for a nonspatial table.

For example, to select features from a projected layer with missing CRS metadata:

```python
from fetchez.spatial import Region

reader = VectorReader(
    "survey.shp",
    region=Region(2.99, 3.01, 4.5, 4.55, srs="EPSG:4326"),
    src_srs="EPSG:32631",
)
```

A region already expressed in the source CRS can also be supplied directly. Only the query region is transformed; the features remain in their native coordinates. `src_srs` changes how those coordinates are interpreted, not their values.

Spatial selection uses the transformed bounding envelope, not an exact polygonal representation of the original region. Depending on the GDAL driver and GEOS support, Pyogrio may select features by their bounding boxes rather than exact geometry intersection. Selected geometries are not clipped, repaired, or reprojected by the reader.

### Reading considerations

When combining `columns` and `where`, include attributes referenced by the SQL condition in `columns`. Some drivers require this for correct filtering.

**Small chunks can be slow.** Every chunk opens the source again and skips the features before it. GeoPackage and Shapefile do that quickly, but a GeoJSON file is parsed as a whole each time. Use large chunks for a large GeoJSON file, or convert it to GeoPackage first. `chunk_size` limits the number of features returned in each chunk, not necessarily the memory used internally by the driver.

## The vector-stream chunk contract

| Key | Type / meaning | Notes |
| --- | --- | --- |
| `context` | `VectorContext` | Shared by all chunks of a layer. |
| `geometry` | NumPy array of Shapely geometries | `None` in place of a geometry that is missing or malformed; the latter also gives a warning. The key itself is `None` for a table without geometries. |
| `fields` | Dictionary of NumPy arrays | One array per attribute, in the order of the layer. |
| `fids` | NumPy array | Feature IDs in the source. |
| `crs` | String or `None` | `src_srs` if it was given, else the CRS that the source declares. |

All arrays of a chunk have the same length and order. A layer without matching features yields no chunk.

NumPy has no missing integer or boolean, so **a column of one of these types becomes a float column with `NaN`** in each chunk in which a value is missing. Its type can therefore differ between chunks; `context.fields` has the declared one. Missing texts are `None`, missing dates are `NaT`. Large integer values may lose precision when promoted to `float64`.

### Inspecting a layer

`read_context()` returns the cached `VectorContext` using Pyogrio metadata inspection, without requesting feature records or forcing a feature count or bounds calculation. Some formats may still require parsing when the source is opened:

```python
context = VectorReader("buildings.gpkg").read_context()
context.source         # Path of the source
context.layer          # Name of the layer
context.driver         # GDAL driver, such as "GPKG"
context.crs            # CRS that the source declares, or None
context.geometry_type  # Such as "Point", "Unknown" if mixed, None without geometries
context.fields         # Attribute names and their types
context.feature_count  # Of the whole layer, or None
context.bounds         # (xmin, ymin, xmax, ymax) of the whole layer, or None
context.metadata       # Empty dictionary for extensions
```

The count and the bounds are `None` when the format can't tell them without reading every feature. They describe the layer, not the features that `region` and `where` select.

`context.crs` describes the CRS declared by the source, even when `src_srs` overrides it. `reader.get_srs()` and `chunk["crs"]` expose the effective CRS instead. The bounds are in native coordinates, so use the effective CRS when interpreting them for downstream spatial operations.
