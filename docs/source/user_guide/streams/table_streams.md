# Table streams

**`TableReader`** reads delimited text, such as CSV and XYZ files, into a `table-stream` of chunk dictionaries. Each chunk holds a number of rows as one NumPy array per column. No column has a meaning of its own: the reader doesn't look for coordinates or elevations.

## Reading rows

The implementation is `fetchez.streams.readers.table.TableReader` (registered reader name: `delimited`). It needs nothing that Fetchez doesn't install.

```python
from fetchez.streams.readers.table import TableReader

reader = TableReader(
    "soundings.csv",
    columns=["depth", "survey_id"],
    dtypes={"survey_id": "str"},
    missing=[-9999],
    chunk_size=10_000,
)

for chunk in reader.yield_chunks():
    print(chunk["rows"][0], chunk["fields"]["depth"].mean())
```

An XYZ file has no names, so its columns are `field_1`, `field_2` and so on, unless `names` gives others. In a stream, select the `delimited` profile:

```python
from fetchez.api import read

stream = read("survey.xyz", region=[-124.1, -124.0, 44.5, 44.7]).pipe(
    "stream-init",
    profile="delimited",
    names=["lon", "lat", "depth"],
    x="lon",
    y="lat",
)
```

It isn't the default of the `csv` data type: `csv-standard` still yields each row as a list of texts.

### Reader options

| Option | Meaning |
| --- | --- |
| `path` | A text file with one row per line. A quoted value can contain delimiters and line breaks. |
| `delimiter=None` | Character between the values. `" "` stands for any run of spaces and tabs, without quoted values. By default, the first of tab, `;`, `\|`, `,` and whitespace that splits most of the first rows into equally many values. |
| `header=None` | Whether the first row has the names of the columns. By default it has if none of its values is a number. |
| `names=None` | Names of the columns, in place of those in the file. |
| `skip_rows=0` | Number of lines to skip at the start of the file. |
| `comment="#"` | Rows that start with this text are skipped. `None` keeps them. |
| `encoding="utf-8-sig"` | Encoding of the file. |
| `columns=None` | Names or positions (from 0) of the columns to read. All by default. An unknown one is an error. |
| `dtypes=None` | NumPy types by column name, in place of those that are found: integers, floats, texts or dates, such as `{"time": "datetime64[s]"}`. |
| `missing=()` | Texts that mean "no value", such as `-9999` or `"N/A"`. They have to match the whole value as it is written. An empty value is always missing. |
| `x=None`, `y=None` | Name or position of the columns with the coordinates. Only `region` needs them. |
| `chunk_size=50000` | Largest number of rows in one chunk. |
| `region=...` | Read only the rows with their coordinates in the region. It is transformed to `src_srs` first. A region without a CRS is in EPSG:4326. Without `x` and `y` all rows are read, with a warning. |
| `src_srs=...` | CRS of the coordinates. The region is taken to be in EPSG:4326 if there is none. |

## The table-stream chunk contract

| Key | Type / meaning | Notes |
| --- | --- | --- |
| `context` | `TableContext` | Shared by all chunks of a file. |
| `fields` | Dictionary of NumPy arrays | One array per column, in the order of the file or of `columns`. |
| `rows` | NumPy array | Numbers of the rows in the file, from 0. The header, comments and blank lines don't count. |
| `crs` | String or `None` | `src_srs`: a text file declares no CRS. |

All arrays of a chunk have the same length and order. A file without matching rows yields no chunk.

**The first 1,000 rows decide the types.** A column is `int64` or `float64` if all its values there are numbers, else it holds texts. Numbers with leading zeros, such as the code `00123`, are texts too, so that nothing is lost. Use `dtypes` where the first rows are not typical.

**Missing and malformed values** become `NaN`, `NaT` in a column of dates, or `None` in a column of texts. NumPy has no missing integer, so an integer column becomes a float column in each chunk in which a value is missing or isn't an integer. A row with too few values is filled up with missing ones, and values beyond the last column are dropped. One warning at the end counts the malformed values and rows.

**Plain tables of numbers are the fastest.** NumPy's own parser reads each chunk that has only numbers, without comments, quotes or gaps, about seven times as fast as the others. It isn't used with `missing`, nor for a file with a column of texts.

### Inspecting a file

`read_context()` returns the `TableContext` from the first rows:

```python
context = TableReader("soundings.csv").read_context()
context.source     # Path of the file
context.fields     # Column names and their types
context.delimiter  # Such as ",", or " " for whitespace
context.header     # Whether the first row has the names
context.metadata   # Empty dictionary for extensions
```

It has neither a number of rows nor bounds, since both need the whole file.
