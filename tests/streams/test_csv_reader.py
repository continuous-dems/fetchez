"""Tests for the basic CSV reader."""

import pytest

from fetchez.streams.readers.csv_reader import CSVReader


@pytest.fixture
def table(tmp_path):
    path = tmp_path / "a.csv"
    path.write_text("id,lon,lat\n7,1.5,'2,5'\n8,3.5,4.5\n")
    return path


@pytest.mark.parametrize("fields", [[0, 1], ["0", "1"], [1, 0], [0]])
def test_fields_select_columns_by_position(table, fields):
    rows = [["id", "lon"], ["7", "1.5"], ["8", "3.5"]]
    expected = [[row[int(n)] for n in fields] for row in rows]
    assert (
        list(CSVReader(table, fields=fields, quotechar="'").yield_chunks()) == expected
    )


def test_fields_select_columns_by_name(table):
    reader = CSVReader(table, fields=["lon", "id"])
    assert list(reader.yield_chunks()) == [["1.5", "7"], ["3.5", "8"]]


def test_each_read_skips_the_same_lines(table):
    reader = CSVReader(table, fields=[1], skiplines=1)
    assert [list(reader.yield_chunks()) for _ in range(2)] == [[["1.5"], ["3.5"]]] * 2


def test_quotechar_keeps_a_delimiter_in_a_value(table):
    reader = CSVReader(table, quotechar="'", skiplines=1)
    assert next(reader.yield_chunks()) == ["7", "1.5", "2,5"]


@pytest.mark.parametrize("fields", [["lat", "id"], [2, 0]])
def test_as_dict_streams_the_selected_columns_by_name(table, fields):
    reader = CSVReader(table, as_dict=True, fields=fields, quotechar="'")
    assert list(reader.yield_chunks()) == [
        {"lat": "2,5", "id": "7"},
        {"lat": "4.5", "id": "8"},
    ]


def test_as_dict_streams_all_columns(table):
    reader = CSVReader(table, as_dict=True, quotechar="'")
    assert list(reader.yield_chunks())[1:] == [{"id": "8", "lon": "3.5", "lat": "4.5"}]
