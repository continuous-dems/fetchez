# Point cloud streams

**`PointCloudReader`** reads LAS and LAZ files into a `point-cloud-stream` of chunk dictionaries. Each chunk holds a number of points as one NumPy array per attribute. The reader leaves out no points by itself and doesn't take `z` for an elevation of the ground: noise and withheld points come with their classification and flags.

## Reading points

The implementation is `fetchez.streams.readers.pointcloud.PointCloudReader` (registered reader name: `laspy`). It needs laspy, which the `lidar` extra installs:

```bash
pip install "fetchez[lidar]"
```

```python
from fetchez.streams.readers.pointcloud import PointCloudReader

reader = PointCloudReader(
    "tile.laz",
    columns=["x", "y", "z", "intensity"],
    classes=[2, 29, 40],
)

for chunk in reader.yield_chunks():
    print(len(chunk["indices"]), chunk["fields"]["z"].mean())
```

In a stream, select the `laspy` profile:

```python
from fetchez.api import read

stream = read("tile.laz", region=[-124.1, -124.0, 44.5, 44.7]).pipe(
    "stream-init",
    profile="laspy",
    classes=[2],
)
```

It isn't the default for `.las` and `.laz` files, since other installed readers can produce another stream from them.

### Reader options

| Option | Meaning |
| --- | --- |
| `path` | A LAS or LAZ file. |
| `columns=None` | Names of the attributes to read. All by default. An unknown name is an error. |
| `classes=None` | Classification codes of the points to read, such as `[2, 29]`. All by default. |
| `chunk_size=50000` | Largest number of points in one chunk. laspy decompresses larger chunks of a LAZ file in parallel, so `1000000` is faster and takes more memory. |
| `region=...` | Read only the points in the region. It is transformed to the CRS of the file first. A region without a CRS is in EPSG:4326. |
| `src_srs=...` | CRS of the coordinates, in place of the one that the file declares. |

**A file outside the region is skipped by its header,** without reading its points. The bounds in the header have to be right for that.

**A file without a CRS isn't cropped**, since its coordinates could be in any. All its points are read, with a warning; `src_srs` names the CRS.

**A COPC file is read as the LAZ file that it also is.** Its octree isn't used, so a small region takes as long as in any other LAZ file.

## The point-cloud-stream chunk contract

| Key | Type / meaning | Notes |
| --- | --- | --- |
| `context` | `PointCloudContext` | Shared by all chunks of a file. |
| `fields` | Dictionary of NumPy arrays | One array per attribute, in the order of the file or of `columns`. |
| `indices` | NumPy array | Positions of the points in the file, from 0. |
| `crs` | String or `None` | `src_srs` if it was given, else the CRS that the file declares. |

All arrays of a chunk have the same length and order. A file without matching points yields no chunk.

`x`, `y` and `z` are the scaled coordinates as `float64`. All other attributes have laspy's names and the types of the file: `intensity`, `return_number`, `number_of_returns`, `classification`, `withheld`, `gps_time`, `red` and so on, as far as the point format has them, and the extra bytes of the file. A scaled extra attribute is `float64`, and one with several values per point is a two-dimensional array.

### Inspecting a file

`read_context()` returns the `PointCloudContext` without reading a point:

```python
context = PointCloudReader("tile.laz").read_context()
context.source       # Path of the file
context.crs          # CRS that the file declares, or None
context.fields       # Attribute names and their types
context.point_count  # Of the whole file
context.bounds       # (xmin, ymin, xmax, ymax) of the whole file, or None without points
context.header       # laspy's header: version, point format, scales, z range, VLRs, ...
context.metadata     # Empty dictionary for extensions
```

The count and the bounds describe the file, not the points that `region` and `classes` select. If the CRS is given by GeoTIFF keys, as in older files, laspy reads only the horizontal one; the keys themselves are in `context.header.vlrs`.
