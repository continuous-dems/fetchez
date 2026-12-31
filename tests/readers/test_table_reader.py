import logging

import numpy as np
import pytest

from fetchez.api import read
from fetchez.registry import ReaderRegistry
from fetchez.spatial import Region
from fetchez.streams.readers.table import TableReader

STATIONS = """station,lon,lat,depth,when,code
"Pier 1, north",-124.5,44.5,10,2026-01-02,00012
Buoy,-124.25,44.25,,2026-01-03,00013
,-124.0,44.0,30,,00014
"""


@pytest.fixture
def stations(tmp_path):
    path = tmp_path / "stations.csv"
    path.write_text(STATIONS)
    return path


def write_text(tmp_path, text, name="data.xyz"):
    path = tmp_path / name
    path.write_text(text)
    return path


def column(reader, name):
    """All values of a column, with None for a missing number."""
    values = [
        value for chunk in reader.yield_chunks() for value in chunk["fields"][name]
    ]
    return [None if value != value else value for value in values]


@pytest.mark.parametrize("size, lengths", [(2, [2, 2, 1]), (5, [5]), (50, [5])])
def test_chunks_hold_every_row_once(tmp_path, size, lengths):
    path = write_text(tmp_path, "".join(f"{n} {n / 2} {-n}\n" for n in range(5)))
    chunks = list(
        TableReader(path, chunk_size=size, src_srs="EPSG:26910").yield_chunks()
    )

    assert [len(chunk["rows"]) for chunk in chunks] == lengths
    assert np.concatenate([chunk["rows"] for chunk in chunks]).tolist() == list(
        range(5)
    )
    halves = np.concatenate([chunk["fields"]["field_2"] for chunk in chunks])
    assert halves.tolist() == [0, 0.5, 1, 1.5, 2]
    assert all(chunk["context"] is chunks[0]["context"] for chunk in chunks)
    assert all(chunk["crs"] == "EPSG:26910" for chunk in chunks)


def test_types_and_missing_values(stations):
    reader = TableReader(stations)
    context = reader.read_context()

    assert context.source == str(stations)
    assert (context.delimiter, context.header) == (",", True)
    assert {name: dtype.kind for name, dtype in context.fields.items()} == {
        "station": "O",
        "lon": "f",
        "lat": "f",
        "depth": "i",
        "when": "O",
        "code": "O",
    }
    (chunk,) = reader.yield_chunks()
    assert chunk["crs"] is None
    assert chunk["fields"]["station"].tolist() == ["Pier 1, north", "Buoy", None]
    assert chunk["fields"]["code"].tolist() == ["00012", "00013", "00014"]
    # An integer column has no NaN, so it is a float one where a value is missing.
    np.testing.assert_array_equal(chunk["fields"]["depth"], [10, np.nan, 30])


@pytest.mark.parametrize(
    "text, delimiter",
    [
        ("1,2,3\n4,5,6\n", ","),
        ("1, 2, 3\n4, 5, 6\n", ","),
        ("1;2;3\n4;5;6\n", ";"),
        ("1\t2\t3\n4\t5\t6\n", "\t"),
        ("1|2|3\n4|5|6\n", "|"),
        ("  1   2 \t3\n 4 5   6  \n", " "),
        ("1\n4\n", ","),
    ],
)
def test_delimiter_is_found(tmp_path, text, delimiter):
    reader = TableReader(write_text(tmp_path, text))

    assert reader.read_context().delimiter == delimiter
    assert column(reader, "field_1") == [1, 4]


@pytest.mark.parametrize(
    "text, options, names",
    [
        ("x y z\n1 2 3\n", {}, ["x", "y", "z"]),
        ("1 2 3\n", {}, ["field_1", "field_2", "field_3"]),
        ("1 2 3\n", {"names": ["x", "y"]}, ["x", "y", "field_3"]),
        ("a b c\n1 2 3\n", {"names": ["x", "y"]}, ["x", "y", "c"]),
        ("a,a,\n1,2,3\n", {}, ["a", "a_2", "field_3"]),
        ("2019 2020 2021\n1 2 3\n", {"header": True}, ["2019", "2020", "2021"]),
        ("a survey, of 3 lines\n# x y z\n\n1 2 3\n", {"skip_rows": 1}, ["field_1"]),
    ],
)
def test_names_and_header(tmp_path, text, options, names):
    reader = TableReader(write_text(tmp_path, text), **options)

    assert list(reader.read_context().fields)[: len(names)] == names
    (chunk,) = reader.yield_chunks()
    assert [values.tolist() for values in chunk["fields"].values()] == [[1], [2], [3]]


@pytest.mark.parametrize("size", [1, 50])
def test_region_columns_and_types_select(stations, size):
    reader = TableReader(
        stations,
        columns=["code", 3],
        dtypes={"code": "int32", "depth": "float32"},
        x="lon",
        y=2,
        region=Region(-124.3, -123.9, 43.9, 44.3),
        chunk_size=size,
    )
    chunks = list(reader.yield_chunks())

    assert list(chunks[0]["fields"]) == ["code", "depth"]
    assert column(reader, "code") == [13, 14]
    assert column(reader, "depth") == [None, 30]
    assert np.concatenate([chunk["rows"] for chunk in chunks]).tolist() == [1, 2]
    assert chunks[0]["fields"]["depth"].dtype == "float32"


def test_region_without_coordinates_keeps_all_and_says_so(stations, caplog):
    reader = TableReader(stations, region=[0, 1, 0, 1])

    assert len(column(reader, "lon")) == 3
    assert "not cropped" in caplog.text


@pytest.mark.parametrize("size", [1, 50])
def test_malformed_rows_keep_the_others(tmp_path, caplog, size):
    text = "x,y,z\n1,1,-9999\n2,2,abc,7\n3,3\n4,4,4,\n5,5,1.5\n"
    reader = TableReader(
        write_text(tmp_path, text),
        dtypes={"z": "int64"},
        missing=-9999,
        chunk_size=size,
    )

    with caplog.at_level(logging.WARNING):
        assert column(reader, "z") == [None, None, None, 4, 1.5]
    assert column(reader, "x") == [1, 2, 3, 4, 5]
    assert "1 malformed values" in caplog.text
    assert "2 rows" in caplog.text


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
@pytest.mark.parametrize("delimiter", [",", " "])
@pytest.mark.parametrize("size", [1, 2, 3, 50])
def test_numbers_are_the_same_without_the_fast_path(
    tmp_path, monkeypatch, newline, delimiter, size
):
    """NumPy reads a chunk of plain numbers, and ``csv`` any other."""
    lines = [
        "1 2.5 -3", "4 .5 1e3", "", "# a comment 7", "7 nan 9", "8 1.5 2.5",
        "9007199254740993 1 1", "1 2", "3 4 5 6", '"5" 6 7', "9 0.1 9",
    ]  # fmt: skip
    path = write_text(
        tmp_path, "".join(line.replace(" ", delimiter) + newline for line in lines)
    )
    dtypes = {"field_1": "int64", "field_2": "float64", "field_3": "int16"}

    def read_all():
        chunks = list(TableReader(path, dtypes=dtypes, chunk_size=size).yield_chunks())
        rows = np.concatenate([chunk["rows"] for chunk in chunks]).tolist()
        return rows, [
            [repr(float(v)) if v % 1 else repr(int(v)) if v == v else "nan" for v in a]
            for a in (
                np.concatenate(
                    [chunk["fields"][name].astype(object) for chunk in chunks]
                )
                for name in dtypes
            )
        ]

    fast = read_all()
    monkeypatch.setattr(TableReader, "_read_numbers", lambda *args: None)

    assert fast == read_all()
    assert fast[0] == list(range(9))
    if size == 1:
        assert fast[1][0][4] == "9007199254740993"


def test_dates_can_be_read(stations):
    reader = TableReader(stations, columns=["when"], dtypes={"when": "datetime64[D]"})
    (chunk,) = reader.yield_chunks()

    assert np.isnat(chunk["fields"]["when"]).tolist() == [False, False, True]
    assert chunk["fields"]["when"][0] == np.datetime64("2026-01-02")


@pytest.mark.parametrize(
    "text, names", [("", []), ("\n# nothing\n", []), ("x,y\n", ["x", "y"])]
)
def test_file_without_rows_has_no_chunks(tmp_path, text, names):
    reader = TableReader(write_text(tmp_path, text), columns=["x"], x="x", y="y")

    assert list(reader.read_context().fields) == names
    assert list(reader.yield_chunks()) == []


@pytest.mark.parametrize(
    "options",
    [
        {"chunk_size": 0},
        {"columns": "lon"},
        {"x": "lon"},
        {"dtypes": {"lon": "bool"}},
        {"dtypes": {"nope": "float64"}},
        {"columns": ["nope"]},
        {"columns": [6]},
    ],
)
def test_wrong_options_are_refused(stations, options):
    with pytest.raises(ValueError):
        list(TableReader(stations, **options).yield_chunks())


def test_profile_reads_a_stream(stations):
    ReaderRegistry.load_all()
    stream = read(str(stations), region=[-124.3, -123.9, 43.9, 44.3]).pipe(
        "stream-init", profile="delimited", x="lon", y="lat"
    )

    assert [value for chunk in stream for value in chunk["fields"]["lat"]] == [
        44.25,
        44.0,
    ]


@pytest.mark.parametrize(
    "src_srs",
    [
        "EPSG:32610",
        "EPSG:32610+mllw",
        "EPSG:32610+5703",
    ],
)
def test_region_is_transformed_to_the_source_crs(tmp_path, src_srs):
    path = write_text(
        tmp_path,
        "500000 4649776\n600000 4649776\n",
    )
    reader = TableReader(
        path,
        x=0,
        y=1,
        src_srs=src_srs,
        region=[-123.1, -122.9, 41.9, 42.1],
    )

    (chunk,) = reader.yield_chunks()

    assert chunk["fields"]["field_1"].tolist() == [500000]
    assert chunk["fields"]["field_2"].tolist() == [4649776]
    assert chunk["rows"].tolist() == [0]
    assert chunk["crs"] == src_srs


def test_projected_region_with_geographic_coordinates(tmp_path):
    path = write_text(
        tmp_path,
        "-123.0 42.0 10\n-122.0 42.0 20\n-123.0 43.0 30\n",
    )

    region = Region(
        490000,
        510000,
        4640000,
        4660000,
        srs="EPSG:32610",
    )

    reader = TableReader(
        path,
        x=0,
        y=1,
        src_srs="EPSG:4326",
        region=region,
    )

    (chunk,) = reader.yield_chunks()

    assert chunk["rows"].tolist() == [0]
    assert chunk["fields"]["field_3"].tolist() == [10]
    assert chunk["crs"] == "EPSG:4326"


@pytest.mark.parametrize("size", [1, 3, 50])
@pytest.mark.parametrize("fast_path", [True, False])
def test_region_includes_boundaries(tmp_path, monkeypatch, size, fast_path):
    path = write_text(
        tmp_path,
        "0 0 10\n"
        "2 0 20\n"
        "0 2 30\n"
        "2 2 40\n"
        "1 1 50\n"
        "-0.1 1 60\n"
        "2.1 1 70\n"
        "1 -0.1 80\n"
        "1 2.1 90\n"
        "nan 1 100\n"
        "1 nan 110\n"
        "inf 1 120\n"
        "1 -inf 130\n",
    )

    if not fast_path:
        monkeypatch.setattr(
            TableReader,
            "_read_numbers",
            lambda *args: None,
        )

    reader = TableReader(
        path,
        x=0,
        y=1,
        region=Region(0, 2, 0, 2, srs="EPSG:4326"),
        src_srs="EPSG:4326",
        chunk_size=size,
    )

    chunks = list(reader.yield_chunks())

    rows = np.concatenate([chunk["rows"] for chunk in chunks])
    values = np.concatenate([chunk["fields"]["field_3"] for chunk in chunks])

    assert rows.tolist() == [0, 1, 2, 3, 4]
    assert values.tolist() == [10, 20, 30, 40, 50]


def test_region_is_not_modified(tmp_path):
    path = write_text(
        tmp_path,
        "500000 4649776\n600000 4649776\n",
    )

    region = Region(
        -123.1,
        -122.9,
        41.9,
        42.1,
        srs="EPSG:4326",
    )
    original = region.copy()

    reader = TableReader(
        path,
        x=0,
        y=1,
        src_srs="EPSG:32610",
        region=region,
    )

    assert column(reader, "field_1") == [500000]

    # The caller's region must remain unchanged.
    assert region.to_list() == original.to_list()
    assert region.srs == original.srs

    # The reader's region must also remain unchanged.
    assert reader.region.to_list() == original.to_list()
    assert reader.region.srs == original.srs

    # Repeated iteration should produce the same result.
    assert column(reader, "field_1") == [500000]


@pytest.mark.parametrize("size", [1, 50])
def test_region_without_matching_rows(stations, size):
    reader = TableReader(
        stations,
        x="lon",
        y="lat",
        region=Region(0, 1, 0, 1, srs="EPSG:4326"),
        src_srs="EPSG:4326",
        chunk_size=size,
    )

    assert list(reader.yield_chunks()) == []


@pytest.mark.parametrize(
    "src_srs, region",
    [
        (
            "not-a-crs",
            Region(-125, -124, 44, 45),
        ),
        (
            "EPSG:5703",
            Region(-125, -124, 44, 45),
        ),
        (
            "EPSG:4326",
            Region(-124, -125, 44, 45),
        ),
        (
            "EPSG:4326",
            Region(-125, -124, 44, 45, srs="not-a-crs"),
        ),
    ],
)
def test_invalid_spatial_inputs_raise(stations, src_srs, region):
    with pytest.raises(ValueError):
        reader = TableReader(
            stations,
            x="lon",
            y="lat",
            region=region,
            src_srs=src_srs,
        )
        list(reader.yield_chunks())
