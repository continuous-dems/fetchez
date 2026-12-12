# test_spatial.py

import pytest
from fetchez.spatial import (
    Region,
    buffer_region,
    chunk_region,
    parse_region,
    yield_parsed_regions,
)
from rasterio import Affine


def test_parse_region_with_epsg():
    """Test parse_region with a region@epsg-code"""

    regions = parse_region("-R1/2/3/4@epsg:4326")
    assert len(regions) == 1
    assert regions[0].srs == "epsg:4326"


def test_region_warp_utm_to_wgs84():
    """Test that a projected region correctly transforms to WGS84 (EPSG:4326)."""

    # Approximate bounding box for Suva, Fiji in UTM Zone 60S (EPSG:32760)
    utm_region = Region(648000, 659000, 7987000, 7998000, srs="EPSG:32760")

    # Warp it in place
    utm_region.warp(dst_srs="EPSG:4326")

    assert utm_region.srs.upper() == "EPSG:4326"
    # Verify the coordinates shifted from meters to geographic degrees
    assert 177.0 < utm_region.xmin < 179.0
    assert -19.0 < utm_region.ymin < -17.0


def test_geo_transform_grid_node_handles_buffered_exact_cell_extent():
    region = Region(-117.25, -117.0, 28.0, 28.25).buffer(10)
    inc = 1.0 / 3600.0

    xcount, ycount, gt = region.geo_transform(
        x_inc=inc,
        y_inc=inc,
        node="grid",
    )

    assert region == Region(-117.275, -116.975, 27.975, 28.275)

    assert xcount == 1080
    assert ycount == 1080

    assert gt[0] == pytest.approx(-117.275)
    assert gt[1] == pytest.approx(inc)
    assert gt[3] == pytest.approx(28.275)
    assert gt[5] == pytest.approx(-inc)

    reconstructed = region.geo_transform_from_count(
        x_count=xcount,
        y_count=ycount,
    )

    assert reconstructed == pytest.approx(gt)


def test_region_to_window_aligned():
    region = Region(-123.98, -123.95, 41.96, 41.99)
    transform = Affine(0.01, 0, -124, 0, -0.01, 42)

    assert region.to_window(transform) == (2, 1, 3, 3)


def test_region_to_window_fractional():
    region = Region(-123.985, -123.955, 41.955, 41.985)
    transform = Affine(0.01, 0, -124, 0, -0.01, 42)

    assert region.to_window(transform) == (1, 1, 4, 4)


def test_region_to_window_clipped():
    region = Region(-124.02, -123.95, 41.96, 42.02)
    transform = Affine(0.01, 0, -124, 0, -0.01, 42)

    assert region.to_window(
        transform,
        width=7,
        height=5,
    ) == (0, 0, 5, 4)


def test_region_to_window_outside():
    region = Region(0, 1, 0, 1)
    transform = Affine(0.01, 0, -124, 0, -0.01, 42)

    assert region.to_window(
        transform,
        width=7,
        height=5,
    )[2:] == (0, 0)


@pytest.mark.parametrize(
    "text",
    [
        "400000/500000/3700000/3800000@EPSG:32611",
        "-R400000/500000/3700000/3800000@EPSG:32611",
        "--region=400000/500000/3700000/3800000@EPSG:32611",
        "400000/500000/3700000/3800000,EPSG:32611",
    ],
)
def test_explicit_crs_across_parsing_interfaces(text):
    direct = Region.from_string(text)
    (parsed,) = parse_region(text)
    ((yielded, name),) = yield_parsed_regions(text)
    for region in (direct, parsed, yielded):
        assert tuple(region) == (400000, 500000, 3700000, 3800000)
        assert region.get_crs().to_epsg() == 32611
    assert name is None


def test_batch_regions_preserve_individual_crs():
    a = Region(-119, -118, 33, 34, srs=4326)
    b = Region(400000, 500000, 3700000, 3800000, srs=32611)
    results = list(yield_parsed_regions([a, b]))
    assert len(results) == 2
    for (result, name), source in zip(results, (a, b), strict=True):
        assert result is not source
        assert result.equals(source)
        assert name
    results[0][0].buffer(10)
    assert tuple(a) == (-119, -118, 33, 34)


def test_region_constructors_and_legacy_wrappers_preserve_crs():
    source = Region(400000, 420000, 3700000, 3720000, srs=32611)
    copy = Region.from_list(source)
    assert copy is not source and copy.equals(source)
    assert all(r.get_crs().to_epsg() == 32611 for r in chunk_region(source, s=10000))
    assert len(chunk_region(source, s=10000)) == 4
    assert buffer_region(source).get_crs().to_epsg() == 32611
    assert tuple(source) == (400000, 420000, 3700000, 3720000)


def test_five_element_coordinate_list(monkeypatch):
    # Numeric inputs must never fall through to online geocoding.
    def unexpected_place(*args, **kwargs):
        pytest.fail("Coordinate list was interpreted as a place name")

    monkeypatch.setattr(Region, "from_place", unexpected_place)
    values = [400000, 500000, 3700000, 3800000, "EPSG:32611"]
    direct = Region.from_list(values)
    (parsed,) = parse_region(values)
    assert direct.equals(parsed)
    assert parsed.get_crs().to_epsg() == 32611


def test_from_geotransform_with_explicit_crs():
    region = Region.from_geo_transform(
        ((400000, 10, 0, 3800000, 0, -10), 100, 200), srs=32611
    )
    assert tuple(region) == (400000, 401000, 3798000, 3800000)
    assert region.get_crs().to_epsg() == 32611


def test_projected_window_after_intersection():
    source = Region(400000, 401000, 3799000, 3800000, srs=32611)
    target = Region(399900, 400500, 3799500, 3800100, srs=32611)
    overlap = source.intersection(target)
    transform = Affine(10, 0, 400000, 0, -10, 3800000)
    assert overlap.to_window(transform, width=100, height=100) == (0, 0, 50, 50)


def test_place_constructor_both_modes_without_network(monkeypatch):
    from fetchez.modules import nominatim

    class FakeNominatim:
        def __init__(self, **kwargs):
            self.results = [{"x": -117.1, "y": 32.6}]

        def run(self):
            return self

    monkeypatch.setattr(nominatim, "Nominatim", FakeNominatim)
    for centered in (True, False):
        region = Region.from_place("loc:Example", centered=centered)
        assert region.valid_p()
        assert region.get_crs().to_epsg() == 4326
        assert region.xmin < -117.1 < region.xmax
        assert region.ymin < 32.6 < region.ymax


def test_projected_vector_native_constructor(tmp_path):
    import numpy as np
    from pyogrio.raw import write
    from shapely import box, to_wkb

    path = tmp_path / "tiles.gpkg"
    geometry = np.array([to_wkb(box(400000, 3700000, 410000, 3710000))], dtype=object)
    write(path, geometry, [], [], crs="EPSG:32611", geometry_type="Polygon")
    region = Region.from_vector(str(path))
    assert region.get_crs().to_epsg() == 32611
    assert tuple(region) == (400000, 410000, 3700000, 3710000)


def test_align_already_aligned_region():
    region = Region(0.3, 0.6, 0.3, 0.6)
    before = region.copy()

    region.align(step=0.1)

    assert tuple(region) == pytest.approx(tuple(before))


def test_align_failure_is_atomic():
    region = Region(0.01, 0.02, 0.01, 0.02)
    before = region.copy()

    with pytest.raises(ValueError):
        region.align(step=0.25, to_nearest=True)

    assert region.equals(before)


def test_snapped_chunks_do_not_overlap():
    region = Region(
        0.1,
        0.9,
        0.1,
        0.9,
        srs="EPSG:4326",
    )

    tiles = region.chunk(0.25, snap=True)

    assert len(tiles) == 16

    for tile in tiles:
        assert tile.width == pytest.approx(0.25)
        assert tile.height == pytest.approx(0.25)
        assert tile.srs == region.srs

    for i, first in enumerate(tiles):
        for second in tiles[i + 1 :]:
            assert not first.intersects(second)

    assert sum(tile.width * tile.height for tile in tiles) == pytest.approx(1.0)


@pytest.mark.parametrize(
    "kwargs,expected",
    [
        ({"x_bv": 0, "y_bv": 0.1}, (-118, -117, 31.9, 33.1)),
        ({"x_bv": 0.1, "y_bv": "0"}, (-118.1, -116.9, 32, 33)),
        ({"x_bv": 0}, (-118, -117, 32, 33)),
        ({"x_bv": 0, "y_bv": 0}, (-118, -117, 32, 33)),
        ({"y_bv": 0.1}, (-118.1, -116.9, 31.9, 33.1)),
    ],
)
def test_buffer_explicit_distances_and_zero(kwargs, expected):
    region = Region(-118, -117, 32, 33, srs=4326)
    assert region.buffer(**kwargs) is region
    assert tuple(region) == pytest.approx(expected)
    assert region.srs == 4326


def test_projected_buffer_linear_distance():
    region = Region(480000, 490000, 3600000, 3610000, srs=32611)
    assert region.buffer(x_bv="500e") is region
    assert tuple(region) == (479500, 490500, 3599500, 3610500)
    assert region.srs == 32611


def test_projected_buffer_angular_distance():
    from pyproj import Transformer

    forward = Transformer.from_crs(4326, 32611, always_xy=True)
    cx, cy = forward.transform(-117, 33)
    region = Region(cx - 500, cx + 500, cy - 500, cy + 500, srs=32611)
    x1, _ = forward.transform(-117 + 1 / 3600, 33)
    _, y1 = forward.transform(-117, 33 + 1 / 3600)
    dx, dy = x1 - cx, y1 - cy
    w, e, s, n = region
    region.buffer(x_bv="1s")
    assert tuple(region) == pytest.approx(
        (w - dx, e + dx, s - dy, n + dy), abs=1e-7, rel=0
    )
    assert region.srs == 32611


def test_geographic_buffer_linear_distance_uses_both_axes():
    from pyproj import Geod

    region = Region(-118, -116, 44, 46)
    geod = Geod(ellps="WGS84")
    lon, _, _ = geod.fwd(-117, 45, 90, 1000)
    _, lat, _ = geod.fwd(-117, 45, 0, 1000)
    dx, dy = lon + 117, lat - 45
    region.buffer(x_bv="1k")
    assert tuple(region) == pytest.approx(
        (-118 - dx, -116 + dx, 44 - dy, 46 + dy), abs=1e-10, rel=0
    )
    assert region.srs is None


@pytest.mark.parametrize(
    "kwargs",
    [{"x_bv": "invalid"}, {"x_bv": 1, "y_bv": "invalid"}, {"x_bv": 1, "x_inc": 0}],
)
def test_buffer_invalid_increment_is_atomic(kwargs):
    region = Region(0, 1, 0, 1, srs=4326)
    before = region.copy()
    with pytest.raises(ValueError):
        region.buffer(**kwargs)
    assert region.equals(before)


def test_buffer_preserves_legacy_increment_multiplication():
    region = Region(480000, 490000, 3600000, 3610000, srs=32611)
    region.buffer(x_bv=2, y_bv=3, x_inc="10e", y_inc="20e")
    assert tuple(region) == (479980, 490020, 3599940, 3610060)
    assert region.srs == 32611


def test_buffer_percentage_uses_average_span():
    region = Region(0, 4, 0, 2)
    region.buffer(pct=10)
    assert tuple(region) == pytest.approx((-0.3, 4.3, -0.3, 2.3))


def test_buffer_expands_point_region():
    region = Region(-117, -117, 45, 45)
    assert region.buffer(x_bv=0.1) is region
    assert region.valid_p()
    assert tuple(region) == pytest.approx((-117.1, -116.9, 44.9, 45.1))
