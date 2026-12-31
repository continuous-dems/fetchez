# Vector streams

**`VectorReader`** reads vector layers into a `vector-stream` of chunk dictionaries. Each chunk holds a number of features: their geometries, their attributes and their feature IDs. The reader leaves all attributes as they are in the source and doesn't look for elevations or any other meaning in them.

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
| `region=...` | Read only the features that intersect the region. It is transformed to the CRS of the layer first. A region without a CRS is in EPSG:4326. |
| `src_srs=...` | CRS of the coordinates, in place of the one that the source declares. A layer without any CRS is cropped as EPSG:4326. |

**Small chunks can be slow.** Every chunk opens the source again and skips the features before it. GeoPackage and Shapefile do that quickly, but a GeoJSON file is parsed as a whole each time. Use large chunks for a large GeoJSON file, or convert it to GeoPackage first.

## The vector-stream chunk contract

| Key | Type / meaning | Notes |
| --- | --- | --- |
| `context` | `VectorContext` | Shared by all chunks of a layer. |
| `geometry` | NumPy array of Shapely geometries | `None` in place of a geometry that is missing or malformed; the latter also gives a warning. The key itself is `None` for a table without geometries. |
| `fields` | Dictionary of NumPy arrays | One array per attribute, in the order of the layer. |
| `fids` | NumPy array | Feature IDs in the source. |
| `crs` | String or `None` | `src_srs` if it was given, else the CRS that the source declares. |

All arrays of a chunk have the same length and order. A layer without matching features yields no chunk.

NumPy has no missing integer or boolean, so **a column of one of these types becomes a float column with `NaN`** in each chunk in which a value is missing. Its type can therefore differ between chunks; `context.fields` has the declared one. Missing texts are `None`, missing dates are `NaT`.

### Inspecting a layer

`read_context()` returns the `VectorContext` without reading a feature:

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
