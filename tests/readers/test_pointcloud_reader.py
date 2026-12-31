import logging
import sys

import laspy
import numpy as np
import pytest
from pyproj import CRS

from fetchez.api import read
from fetchez.registry import ReaderRegistry
from fetchez.spatial import Region
from fetchez.streams.readers.pointcloud import PointCloudReader

CODES = [1, 2, 2, 5, 2, 7, 1]


def write_points(path, *, crs="EPSG:4326", offset=0, point_format=6, count=7):
    """Points on a diagonal, with a standard and three extra attributes set."""
    header = laspy.LasHeader(point_format=point_format, version="1.4")
    header.scales = [0.001] * 3
    header.offsets = [offset, offset, 0]
    if crs:
        header.add_crs(CRS.from_user_input(crs))
    header.add_extra_dims(
        [
            laspy.ExtraBytesParams("amplitude", "f8"),
            laspy.ExtraBytesParams("normal", "3f4"),
            laspy.ExtraBytesParams("width", "u2", scales=[0.1], offsets=[0.0]),
        ]
    )
    numbers = np.arange(count, dtype="float64")
    points = laspy.LasData(header)
    points.x = points.y = numbers + offset
    points.z = -numbers / 2
    points.classification = CODES[:count]
    points.withheld = numbers == 5
    if point_format not in (0, 2):
        points.gps_time = numbers * 10
    points.amplitude = numbers / 3
    points.normal = np.repeat(numbers, 3).reshape(-1, 3)
    points.width = numbers / 10
    points.write(path)
    return path


def indices(chunks):
    return [chunk["indices"].tolist() for chunk in chunks]


@pytest.fixture(params=["points.las", "points.laz"])
def points(request, tmp_path):
    return write_points(tmp_path / request.param)


@pytest.mark.parametrize("size, lengths", [(3, [3, 3, 1]), (7, [7]), (50, [7])])
def test_chunks_hold_every_point_once(points, size, lengths):
    chunks = list(PointCloudReader(points, chunk_size=size).yield_chunks())

    assert [len(chunk["indices"]) for chunk in chunks] == lengths
    assert sum(indices(chunks), []) == list(range(7))
    assert all(chunk["context"] is chunks[0]["context"] for chunk in chunks)
    assert all(chunk["crs"] == "EPSG:4326" for chunk in chunks)

    fields = {
        name: np.concatenate([chunk["fields"][name] for chunk in chunks])
        for name in chunks[0]["fields"]
    }
    numbers = np.arange(7)
    np.testing.assert_allclose(fields["x"], numbers)
    np.testing.assert_allclose(fields["y"], numbers)
    np.testing.assert_allclose(fields["z"], -numbers / 2)
    np.testing.assert_allclose(fields["width"], numbers / 10)
    np.testing.assert_array_equal(fields["amplitude"], numbers / 3)
    np.testing.assert_array_equal(fields["normal"][:, 2], numbers)
    np.testing.assert_array_equal(fields["gps_time"], numbers * 10)
    np.testing.assert_array_equal(fields["withheld"], numbers == 5)
    assert fields["classification"].tolist() == CODES


@pytest.mark.parametrize("point_format", range(11))
def test_context_has_the_fields_of_every_point_format(tmp_path, point_format):
    path = write_points(tmp_path / "points.las", point_format=point_format)
    reader = PointCloudReader(path)
    (chunk,) = reader.yield_chunks()

    declared = reader.read_context().fields
    assert list(chunk["fields"]) == list(declared)
    for name, array in chunk["fields"].items():
        assert np.zeros(len(array), declared[name]).dtype == array.dtype, name
        assert array.base is None, name


def test_context_describes_the_file(points):
    context = PointCloudReader(points, classes=[2]).read_context()

    assert context.source == str(points)
    assert context.crs == "EPSG:4326"
    assert context.point_count == 7
    assert context.bounds == pytest.approx((0, 0, 6, 6))
    assert list(context.fields)[:3] == ["x", "y", "z"]
    assert context.header.point_format.id == 6
    assert context.header.mins[2] == pytest.approx(-3)


@pytest.mark.parametrize("size", [2, 50])
def test_region_classes_and_columns_select_points(points, size):
    reader = PointCloudReader(
        points,
        region=Region(1.5, 5.5, 0.5, 5.5),
        classes=[2, 7],
        columns=["z"],
        chunk_size=size,
    )
    chunks = list(reader.yield_chunks())

    assert sum(indices(chunks), []) == [2, 4, 5]
    assert all(list(chunk["fields"]) == ["z"] for chunk in chunks)
    np.testing.assert_allclose(
        np.concatenate([chunk["fields"]["z"] for chunk in chunks]), [-1, -2, -2.5]
    )


def test_one_class_and_no_class(points):
    assert indices(PointCloudReader(points, classes=5).yield_chunks()) == [[3]]
    assert indices(PointCloudReader(points, classes=[]).yield_chunks()) == []


@pytest.mark.parametrize("crs", ["EPSG:32631", "EPSG:32631+5773"])
def test_region_is_transformed_to_the_points(tmp_path, crs):
    # Zone 31 has 500 km east on the meridian of 3 degrees, and 500 km north is near 4.5 degrees.
    path = write_points(tmp_path / "utm.laz", crs=crs, offset=500_000)
    here, east = Region(2.99, 3.01, 4.5, 4.55), Region(4, 5, 4.5, 4.55)

    assert indices(PointCloudReader(path, region=here).yield_chunks()) == [
        list(range(7))
    ]
    assert indices(PointCloudReader(path, region=east).yield_chunks()) == []


def test_a_file_outside_the_region_is_not_decompressed(points, monkeypatch):
    def fail(*args):
        raise AssertionError("points were read")

    monkeypatch.setattr(laspy.LasReader, "read_points", fail)

    reader = PointCloudReader(points, region=Region(10, 11, 10, 11))
    assert indices(reader.yield_chunks()) == []


def test_src_srs_replaces_the_declared_crs(tmp_path):
    path = write_points(tmp_path / "wrong.las", offset=500_000)
    reader = PointCloudReader(
        path, region=Region(2.99, 3.01, 4.5, 4.55), src_srs="EPSG:32631+mllw"
    )
    (chunk,) = reader.yield_chunks()

    assert chunk["crs"] == "EPSG:32631+mllw"
    assert chunk["context"].crs == "EPSG:4326"


def test_a_file_without_a_crs_is_not_cropped(tmp_path, caplog):
    path = write_points(tmp_path / "local.las", crs=None, offset=500_000)
    reader = PointCloudReader(path, region=Region(0, 1, 0, 1))

    with caplog.at_level(logging.WARNING):
        (chunk,) = reader.yield_chunks()
    assert len(chunk["indices"]) == 7
    assert chunk["crs"] is None
    assert "is not cropped to the region: it has no CRS" in caplog.text


def test_a_malformed_crs_does_not_lose_the_points(tmp_path, caplog):
    path = write_points(tmp_path / "broken.las")
    path.write_bytes(path.read_bytes().replace(b"GEOGCRS[", b"GEOGCRS("))
    reader = PointCloudReader(path)

    with caplog.at_level(logging.WARNING):
        (chunk,) = reader.yield_chunks()
    assert len(chunk["indices"]) == 7
    assert chunk["crs"] is None
    assert "can't be read" in caplog.text


@pytest.mark.parametrize("name", ["empty.las", "empty.laz"])
def test_empty_file_yields_nothing(tmp_path, name):
    reader = PointCloudReader(
        write_points(tmp_path / name, count=0), region=Region(0, 1, 0, 1)
    )

    assert list(reader.yield_chunks()) == []
    assert reader.read_context().point_count == 0
    assert reader.read_context().bounds is None


def test_unknown_column_is_an_error(points):
    with pytest.raises(ValueError, match=r"\['depth'\].*'intensity'"):
        list(PointCloudReader(points, columns=["z", "depth"]).yield_chunks())


@pytest.mark.parametrize("size", [0, -1, True, 1.5, None])
def test_invalid_chunk_size(size):
    with pytest.raises(ValueError, match="chunk_size"):
        PointCloudReader("points.las", chunk_size=size)


def test_unreadable_source_fails_when_it_is_read(tmp_path):
    path = tmp_path / "broken.las"
    path.write_text("not a point cloud")
    reader = PointCloudReader(path)

    assert reader.get_srs() is None
    with pytest.raises(laspy.LaspyException):
        list(reader.yield_chunks())


def test_a_missing_laspy_is_named(points, monkeypatch):
    monkeypatch.setitem(sys.modules, "laspy", None)

    with pytest.raises(ImportError, match=r"fetchez\[lidar\]"):
        list(PointCloudReader(points).yield_chunks())


def test_profile_reads_a_point_cloud_stream(points):
    reader = ReaderRegistry.get_reader_from_entry(
        {"dst_fn": str(points), "profile": "laspy"}
    )
    assert isinstance(reader, PointCloudReader)
    assert reader.meta_produces == "point-cloud-stream"

    stream = read(str(points)).pipe("stream-init", profile="laspy", chunk_size=4)
    assert indices(stream) == [[0, 1, 2, 3], [4, 5, 6]]
