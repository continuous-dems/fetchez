import json

import numpy as np
import pytest
import shapely
from pyogrio.errors import DataSourceError
from pyogrio.raw import write

from fetchez.api import read
from fetchez.registry import ReaderRegistry
from fetchez.spatial import Region
from fetchez.streams.readers.vector import VectorReader

NAMES = ["a", None, "c", "d", "e", "f", "g"]


def write_points(path, *, layer=None, crs="EPSG:4326", offset=0):
    """Seven points on a diagonal, each with an integer, a name and a float."""
    count = len(NAMES)
    coords = np.arange(count, dtype="float64") + offset
    write(
        path,
        geometry=shapely.to_wkb(shapely.points(coords, coords)),
        field_data=[np.arange(count), np.array(NAMES, dtype=object), coords / 2],
        fields=["number", "name", "half"],
        geometry_type="Point",
        crs=crs,
        layer=layer,
    )
    return path


def write_geojson(path, *features):
    features = [
        {"type": "Feature", "properties": properties, "geometry": geometry}
        for properties, geometry in features
    ]
    path.write_text(json.dumps({"type": "FeatureCollection", "features": features}))
    return path


def numbers(chunks):
    return [chunk["fields"]["number"].tolist() for chunk in chunks]


@pytest.fixture(params=["points.shp", "points.gpkg", "points.geojson"])
def points(request, tmp_path):
    return write_points(tmp_path / request.param)


@pytest.mark.parametrize("size, lengths", [(3, [3, 3, 1]), (7, [7]), (50, [7])])
def test_chunks_hold_every_feature_once(points, size, lengths):
    chunks = list(VectorReader(points, chunk_size=size).yield_chunks())

    assert [len(chunk["fids"]) for chunk in chunks] == lengths
    assert sum(numbers(chunks), []) == list(range(7))
    assert len({fid for chunk in chunks for fid in chunk["fids"]}) == 7

    x = np.concatenate([shapely.get_x(chunk["geometry"]) for chunk in chunks])
    assert x.tolist() == list(range(7))
    assert sum((chunk["fields"]["name"].tolist() for chunk in chunks), []) == NAMES
    assert all(chunk["context"] is chunks[0]["context"] for chunk in chunks)
    assert all(chunk["crs"] == "EPSG:4326" for chunk in chunks)


def test_context_describes_the_layer(points):
    context = VectorReader(points, where="number > 4").read_context()

    assert context.source == str(points)
    assert context.layer == "points"
    assert context.crs == "EPSG:4326"
    assert context.geometry_type == "Point"
    assert list(context.fields) == ["number", "name", "half"]
    assert context.feature_count == 7
    if (
        context.driver != "GeoJSON"
    ):  # Older GDAL versions would have to read the features.
        assert context.bounds == (0, 0, 6, 6)


@pytest.mark.parametrize("size", [2, 50])
def test_region_columns_and_where_select_features(points, size):
    reader = VectorReader(
        points,
        region=Region(0.5, 5.5, 0.5, 5.5),
        columns=["number"],
        where="number <> 3",
        chunk_size=size,
    )
    chunks = list(reader.yield_chunks())

    assert sum(numbers(chunks), []) == [1, 2, 4, 5]
    assert all(list(chunk["fields"]) == ["number"] for chunk in chunks)


def test_region_is_transformed_to_the_layer(tmp_path):
    # Zone 31 has 500 km east on the meridian of 3 degrees, and 500 km north is near 4.5 degrees.
    path = write_points(tmp_path / "utm.gpkg", crs="EPSG:32631", offset=500_000)
    here, east = Region(2.99, 3.01, 4.5, 4.55), Region(4, 5, 4.5, 4.55)

    assert numbers(VectorReader(path, region=here).yield_chunks()) == [list(range(7))]
    assert numbers(VectorReader(path, region=east).yield_chunks()) == []


def test_src_srs_replaces_the_declared_crs(tmp_path):
    path = write_points(tmp_path / "wrong.gpkg", offset=500_000)
    reader = VectorReader(
        path, region=Region(2.99, 3.01, 4.5, 4.55), src_srs="EPSG:32631+mllw"
    )
    (chunk,) = reader.yield_chunks()

    assert reader.get_srs() == "EPSG:32631+mllw"
    assert chunk["crs"] == "EPSG:32631+mllw"
    assert chunk["context"].crs == "EPSG:4326"


def test_layer_is_selected_by_name(tmp_path):
    path = write_points(tmp_path / "two.gpkg", layer="first")
    write_points(path, layer="second", offset=10)

    (chunk,) = VectorReader(path, layer="second").yield_chunks()
    assert chunk["context"].layer == "second"
    assert shapely.get_x(chunk["geometry"])[0] == 10


def test_missing_values_and_geometries(tmp_path):
    path = write_geojson(
        tmp_path / "gaps.geojson",
        ({"number": 1, "name": None}, None),
        ({"number": None, "name": "b"}, {"type": "Point", "coordinates": [1, 2, 3]}),
    )
    (chunk,) = VectorReader(path).yield_chunks()

    assert chunk["geometry"][0] is None
    assert shapely.get_z(chunk["geometry"][1]) == 3
    assert chunk["fields"]["name"].tolist() == [None, "b"]
    assert chunk["fields"]["number"][0] == 1
    assert np.isnan(chunk["fields"]["number"][1])


def test_geometries_keep_their_type_and_dimensions(tmp_path):
    texts = [
        "MULTILINESTRING Z ((0 0 5, 1 1 6), (2 2 7, 3 3 8))",
        "MULTIPOLYGON (((0 0, 1 0, 1 1, 0 0)))",
        "LINESTRING EMPTY",
        "POINT Z (1 2 3)",
    ]
    path = tmp_path / "mixed.gpkg"
    write(
        path,
        geometry=shapely.to_wkb(shapely.from_wkt(texts), output_dimension=3),
        field_data=[np.arange(len(texts))],
        fields=["number"],
        geometry_type="Unknown",
        crs="EPSG:4326",
    )
    (chunk,) = VectorReader(path).yield_chunks()

    assert shapely.to_wkt(chunk["geometry"], trim=True).tolist() == texts


@pytest.mark.filterwarnings("ignore:Non closed ring", "ignore:Invalid WKB")
def test_a_malformed_geometry_does_not_lose_the_others(tmp_path):
    open_ring = [[[0, 0], [1, 0], [1, 1]]]
    path = write_geojson(
        tmp_path / "ring.geojson",
        ({"number": 1}, {"type": "Polygon", "coordinates": open_ring}),
        ({"number": 2}, {"type": "Point", "coordinates": [1, 1]}),
    )
    (chunk,) = VectorReader(path).yield_chunks()

    assert chunk["geometry"].tolist() == [None, shapely.Point(1, 1)]
    assert chunk["fields"]["number"].tolist() == [1, 2]


def test_empty_layer_yields_nothing(tmp_path):
    reader = VectorReader(write_geojson(tmp_path / "empty.geojson"))

    assert list(reader.yield_chunks()) == []
    assert reader.read_context().feature_count == 0
    assert reader.read_context().bounds is None


def test_table_without_geometries(tmp_path):
    path = tmp_path / "table.gpkg"
    write(path, geometry=None, field_data=[np.arange(3)], fields=["number"])

    (chunk,) = VectorReader(path, region=Region(0, 1, 0, 1)).yield_chunks()
    assert chunk["geometry"] is None
    assert chunk["context"].geometry_type is None
    assert chunk["fields"]["number"].tolist() == [0, 1, 2]


def test_unknown_column_is_an_error(points):
    with pytest.raises(ValueError, match=r"\['depth'\].*'number'"):
        list(VectorReader(points, columns=["number", "depth"]).yield_chunks())


@pytest.mark.parametrize("size", [0, -1, True, 1.5, None])
def test_invalid_chunk_size(size):
    with pytest.raises(ValueError, match="chunk_size"):
        VectorReader("points.shp", chunk_size=size)


def test_unreadable_source_fails_when_it_is_read(tmp_path):
    path = tmp_path / "broken.geojson"
    path.write_text("not json")
    reader = VectorReader(path)

    assert reader.get_srs() is None
    with pytest.raises(DataSourceError):
        list(reader.yield_chunks())


def test_profile_reads_a_vector_stream(points):
    reader = ReaderRegistry.get_reader_from_entry(
        {"dst_fn": str(points), "profile": "pyogrio"}
    )
    assert isinstance(reader, VectorReader)
    assert reader.meta_produces == "vector-stream"

    stream = read(str(points)).pipe("stream-init", profile="pyogrio", chunk_size=4)
    assert numbers(stream) == [[0, 1, 2, 3], [4, 5, 6]]


@pytest.mark.parametrize("src_srs", ["EPSG:32631", "EPSG:32631+mllw"])
def test_region_with_explicit_projected_crs_is_not_modified(tmp_path, src_srs):
    path = write_points(tmp_path / "utm.gpkg", crs="EPSG:32631", offset=500_000)
    region = Region(499_999, 500_003, 499_999, 500_003, srs="EPSG:32631")
    original = region.copy()
    chunks = list(VectorReader(path, region=region, src_srs=src_srs).yield_chunks())
    assert numbers(chunks) == [[0, 1, 2, 3]]
    assert region == original
    assert region.srs == original.srs
    assert chunks[0]["crs"] == src_srs


def test_region_with_extended_crs(tmp_path):
    path = write_points(tmp_path / "utm.gpkg", crs="EPSG:32631", offset=500_000)
    region = Region(2.99, 3.01, 4.5, 4.55, srs="EPSG:4326+mllw")
    original = region.copy()
    assert numbers(VectorReader(path, region=region).yield_chunks()) == [list(range(7))]
    assert region == original
    assert region.srs == original.srs


def test_unknown_source_crs_requires_override_only_for_spatial_selection(tmp_path):
    with pytest.warns(UserWarning, match="'crs' was not provided"):
        path = write_points(
            tmp_path / "unknown.shp",
            crs=None,
            offset=500_000,
        )
    reader = VectorReader(path)
    assert reader.read_context().crs is None
    assert reader.get_srs() is None
    (chunk,) = reader.yield_chunks()
    assert chunk["crs"] is None
    assert chunk["fields"]["number"].tolist() == list(range(7))

    region = Region(2.99, 3.01, 4.5, 4.55)
    with pytest.raises(ValueError, match="source CRS is unknown.*src_srs"):
        list(VectorReader(path, region=region).yield_chunks())

    (chunk,) = VectorReader(path, region=region, src_srs="EPSG:32631").yield_chunks()
    assert chunk["fields"]["number"].tolist() == list(range(7))
    assert chunk["crs"] == "EPSG:32631"
    assert chunk["context"].crs is None


@pytest.mark.parametrize("region", [Region(2, 1, 0, 1), Region(0, 1, 0, 0)])
def test_invalid_region_is_rejected(points, region):
    with pytest.raises(ValueError, match="invalid region"):
        list(VectorReader(points, region=region).yield_chunks())


def test_spatial_selection_does_not_clip_geometry(tmp_path):
    path = tmp_path / "line.gpkg"
    line = shapely.LineString([(-2, 0, 5), (2, 0, 9)])
    write(
        path,
        geometry=shapely.to_wkb([line]),
        field_data=[np.array([1])],
        fields=["number"],
        geometry_type="LineString Z",
        crs="EPSG:4326",
    )
    (chunk,) = VectorReader(path, region=Region(-1, 1, -1, 1)).yield_chunks()
    assert shapely.to_wkb(chunk["geometry"][0]) == shapely.to_wkb(line)
