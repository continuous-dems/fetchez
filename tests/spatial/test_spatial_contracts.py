"""Spatial validity and the FetchModule WGS84 contract."""

import math

import pytest
from pyproj import CRS, Transformer

from fetchez.modules.base import HttpDataset
from fetchez.spatial import Region, horizontal_crs, regions_reduce, regions_intersect_p


@pytest.mark.parametrize(
    "bounds,strict,relaxed,envelope",
    [
        ((-180, 180, -90, 90), True, True, True),
        ((-120, -119, 33, 34), True, True, True),
        ((170, -170, -10, 10), False, False, False),
        ((170, 190, -10, 10), True, True, False),
        ((-120, -119, 89, 91), True, True, False),
        ((0, 0, 1, 2), False, True, False),
        ((0, 1, 2, 2), False, True, False),
        ((math.nan, 10, 20, 30), False, False, False),
        ((-10, math.inf, 20, 30), False, False, False),
        ((None, 10, 20, 30), False, False, False),
        ((500000, 510000, 3600000, 3610000), True, True, False),
    ],
)
def test_region_validation(bounds, strict, relaxed, envelope):
    region = Region(*bounds)
    assert region.valid_p() is strict
    assert region.is_valid() is strict
    assert region.valid_p(check_xy=False) is relaxed
    assert region.is_geographic_envelope() is envelope


@pytest.mark.parametrize(
    "srs", [None, "EPSG:4326", "OGC:CRS84", "EPSG:4269", "EPSG:3857", "EPSG:26911"]
)
def test_module_normalizes_wgs_region_without_mutating_input(srs):
    bounds = (-120, -119, 33, 34)
    if srs == "EPSG:3857":
        t = Transformer.from_crs(4326, srs, always_xy=True)
        w, s = t.transform(bounds[0], bounds[2])
        e, n = t.transform(bounds[1], bounds[3])
        bounds = (w, e, s, n)
    elif srs == "EPSG:26911":
        bounds = (500000, 510000, 3650000, 3660000)
    region = Region(*bounds, srs=srs)
    module = HttpDataset(src_region=region)
    assert module.region is not region
    assert module.wgs_region is not module.region
    assert region.to_list() == list(bounds)
    assert region.srs == srs
    assert module.region.to_list() == list(bounds)
    assert module.region.srs == srs
    assert module.wgs_region.srs == "EPSG:4326"
    assert module.wgs_region.is_geographic_envelope()
    if srs is None or srs in ("EPSG:4326", "OGC:CRS84"):
        assert module.wgs_region.to_list() == list(bounds)
    else:
        transformer = Transformer.from_crs(srs, 4326, always_xy=True)
        xs, ys = region.densify_edges(20)
        x, y = transformer.transform(xs, ys, errcheck=True)
        assert module.wgs_region.to_list() == pytest.approx(
            [min(x), max(x), min(y), max(y)]
        )


def test_missing_region_defaults_to_global():
    module = HttpDataset()
    assert module.wgs_region.to_list() == [-180, 180, -90, 90]
    assert module.wgs_region.srs == "EPSG:4326"


@pytest.mark.parametrize("bounds", [(1, 0, 0, 1), (0, 0, 0, 1), (math.nan, 1, 0, 1)])
def test_invalid_explicit_region_does_not_become_global(bounds):
    with pytest.raises(ValueError):
        HttpDataset(src_region=Region(*bounds))


def test_warp_failure_does_not_mutate_region():
    region = Region(0, 1, 95, 96, srs="EPSG:4326")
    before = region.to_list()
    with pytest.raises((ValueError, RuntimeError)):
        region.warp("EPSG:3857")
    assert region.to_list() == before
    assert region.srs == "EPSG:4326"


def test_invalid_crs_rejected():
    with pytest.raises((ValueError, RuntimeError)):
        HttpDataset(src_region=Region(0, 1, 0, 1, srs="not-a-crs"))


# Horizontal CRS and spatial relationship contracts.


@pytest.mark.parametrize(
    "value, expected",
    [
        (4326, 4326),
        ("EPSG:4979", 4326),
        ("EPSG:4269+5703", 4269),
        ("EPSG:4326+3855", 4326),
        ("EPSG:32611", 32611),
        (CRS.from_epsg(32611), 32611),
        (CRS.from_epsg(4326).to_wkt(), 4326),
    ],
)
def test_horizontal_crs_normalization(value, expected):
    result = horizontal_crs(value)
    assert len(result.axis_info) == 2
    assert result.equals(CRS.from_epsg(expected), ignore_axis_order=True)


@pytest.mark.parametrize("value", [5703, 4978, 999999, "invalid", "EPSG:4326+garbage"])
def test_horizontal_crs_rejects_invalid_or_nonhorizontal(value):
    with pytest.raises(ValueError):
        horizontal_crs(value)


def test_horizontal_crs_preserves_bound_transformation():
    bound = CRS.from_proj4(
        "+proj=longlat +ellps=clrk66 +towgs84=-8,160,176 +no_defs +type=crs"
    )
    assert bound.is_bound
    result = horizontal_crs(bound)
    assert result.is_bound
    assert result.equals(bound, ignore_axis_order=True)


def test_region_crs_defaults_do_not_mutate():
    region = Region(1, 2, 3, 4)
    assert region.get_crs().to_epsg() == 4326
    assert region.get_crs(default=32611).to_epsg() == 32611
    with pytest.raises(ValueError):
        region.get_crs(default=None)
    assert region.srs is None


def test_explicit_crs_takes_precedence_over_default():
    region = Region(1, 2, 3, 4, srs="EPSG:4269+5703")
    assert region.get_crs(default=32611).to_epsg() == 4269
    assert region.srs == "EPSG:4269+5703"
    with pytest.raises(ValueError):
        Region(1, 2, 3, 4, srs="invalid").get_crs(default=4326)


def test_region_spatial_equality_preserves_legacy_equality():
    a = Region(1, 2, 3, 4, srs="EPSG:4326")
    b = Region(*a, srs="EPSG:32611")
    assert a == b == (1, 2, 3, 4)
    assert a.equals(b) is False
    assert a.equals(Region(*a, srs="OGC:CRS84")) is True
    assert a.equals(Region(*a)) is True
    assert a.equals(tuple(a)) is False
    assert a.equals(Region()) is False
    assert Region().equals(a) is False


@pytest.mark.parametrize(
    "bounds, expected",
    [
        ((1, 3, 1, 3), (1, 2, 1, 2)),
        ((0.5, 1.5, 0.5, 1.5), (0.5, 1.5, 0.5, 1.5)),
        ((0, 2, 0, 2), (0, 2, 0, 2)),
        ((2, 3, 0, 2), None),  # shared edge
        ((2, 3, 2, 3), None),  # shared corner
        ((3, 4, 3, 4), None),
    ],
)
def test_intersection_contract(bounds, expected):
    a = Region(0, 2, 0, 2, srs="EPSG:4326")
    b = Region(*bounds, srs="OGC:CRS84")
    before = [(tuple(r), r.srs) for r in (a, b)]
    result = a.intersection(b)
    reverse = b.intersection(a)
    assert a.intersects(b) is (expected is not None)
    assert regions_intersect_p(a, b) is (expected is not None)
    legacy = regions_reduce(a, b)
    if expected is None:
        assert result is None and reverse is None
        assert isinstance(legacy, Region) and not legacy.valid_p()
    else:
        assert tuple(result) == tuple(reverse) == tuple(legacy) == expected
        assert result.get_crs().equals(a.get_crs(), ignore_axis_order=True)
        assert legacy.get_crs().equals(a.get_crs(), ignore_axis_order=True)
        assert result is not a and result is not b
    assert [(tuple(r), r.srs) for r in (a, b)] == before


def test_projected_intersection_and_explicit_default():
    a = Region(400000, 500000, 3700000, 3800000, srs=32611)
    b = Region(450000, 550000, 3750000, 3850000)
    result = a.intersection(b, default=32611)
    assert tuple(result) == (450000, 500000, 3750000, 3800000)
    assert result.get_crs().to_epsg() == 32611
    assert b.srs is None
    for operation in (a.intersection, a.intersects):
        with pytest.raises(ValueError):
            operation(b)
    for operation in (regions_reduce, regions_intersect_p):
        with pytest.raises(ValueError):
            operation(a, b)


@pytest.mark.parametrize("bounds", [(0, 0, 0, 1), (1, 0, 0, 1), (0, 1, 0, math.inf)])
def test_invalid_intersection(bounds):
    a, b = Region(0, 2, 0, 2), Region(*bounds)
    with pytest.raises(ValueError):
        a.intersection(b)
    with pytest.raises(ValueError):
        a.intersects(b)
    assert regions_intersect_p(a, b) is False
    assert not regions_reduce(a, b).valid_p()


def test_intersection_at_origin_is_not_positive_area():
    a, b = Region(-1, 0, -1, 0), Region(0, 1, 0, 1)
    assert a.intersection(b) is None
    assert regions_intersect_p(a, b) is False


def test_warp_missing_crs_preserves_legacy_noop():
    region = Region(-119, -118, 33, 34)
    before = tuple(region)
    assert region.warp(32611) is region
    assert tuple(region) == before and region.srs is None


def test_warp_explicit_fallback_matches_labelled_source():
    region = Region(-119, -118, 33, 34)
    expected = Region(*region, srs=4326).warp(32611)
    assert region.warp(32611, default=4326) is region
    assert tuple(region) == pytest.approx(tuple(expected))
    assert region.get_crs().to_epsg() == 32611


def test_warp_failed_fallback_does_not_assign_crs():
    region = Region(0, 1, 95, 96)
    before = tuple(region)
    with pytest.raises((ValueError, RuntimeError)):
        region.warp(3857, default=4326)
    assert tuple(region) == before and region.srs is None


def test_warp_compound_uses_horizontal_crs_only():
    region = Region(-119, -118, 33, 34, srs="EPSG:4326+3855")
    expected = Region(*region, srs=4326).warp(32611)
    region.warp(32611)
    assert tuple(region) == pytest.approx(tuple(expected))
    assert region.get_crs().to_epsg() == 32611
    region.warp("EPSG:4326+3855")
    assert CRS.from_user_input(region.srs).equals(CRS.from_epsg(4326))


def test_warp_equivalent_axis_order_preserves_bounds():
    region = Region(-119, -118, 33, 34, srs="OGC:CRS84")
    before = tuple(region)
    region.warp(4326)
    assert tuple(region) == before
    assert region.get_crs().to_epsg() == 4326
