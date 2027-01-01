"""Spatial validity and the FetchModule WGS84 contract."""

import math
import numpy as np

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
        # Standard CRS definitions.
        (4326, 4326),
        ("EPSG:4979", 4326),
        ("EPSG:4269+5703", 4269),
        ("EPSG:4326+3855", 4326),
        ("EPSG:32611", 32611),
        (CRS.from_epsg(32611), 32611),
        (CRS.from_epsg(4326).to_wkt(), 4326),
        # Named vertical datum suffixes.
        ("EPSG:4326+mllw", 4326),
        ("EPSG:4269+navd88", 4269),
        ("EPSG:32611+mllw", 32611),
        ("EPSG:32611+msl", 32611),
        # Case and whitespace handling.
        ("epsg:4326+mllw", 4326),
        ("EPSG:4326+MLLW", 4326),
        ("  EPSG:4326+mllw  ", 4326),
        # Extended datum identifiers.
        ("EPSG:4326+custom_datum", 4326),
        ("EPSG:4326+custom-datum", 4326),
        # Vertical datum names are intentionally not validated.
        ("EPSG:4326+garbage", 4326),
    ],
)
def test_horizontal_crs_normalization(value, expected):
    result = horizontal_crs(value)

    assert len(result.axis_info) == 2
    assert result.equals(
        CRS.from_epsg(expected),
        ignore_axis_order=True,
    )


@pytest.mark.parametrize(
    "value",
    [
        # Invalid or nonhorizontal CRS definitions.
        5703,
        4978,
        999999,
        "invalid",
        # Invalid horizontal components.
        "EPSG:999999+mllw",
        "EPSG:5703+mllw",
        "EPSG:4978+mllw",
        # Malformed extended CRS definitions.
        "EPSG:4326+",
        "EPSG:4326++mllw",
        "EPSG:4326+mllw+msl",
        "EPSG:4326+invalid datum",
        "invalid+mllw",
    ],
)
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


@pytest.mark.parametrize(
    "srs",
    [
        "EPSG:4269+5703",
        "EPSG:4269+navd88",
        "EPSG:4269+mllw",
    ],
)
def test_explicit_crs_takes_precedence_over_default(srs):
    region = Region(1, 2, 3, 4, srs=srs)

    assert region.get_crs(default=32611).to_epsg() == 4269
    assert region.srs == srs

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


@pytest.mark.parametrize(
    "src_srs",
    [
        "EPSG:4326+3855",
        "EPSG:4326+mllw",
        "EPSG:4326+msl",
    ],
)
@pytest.mark.parametrize(
    "dst_srs",
    [
        "EPSG:32611",
        "EPSG:32611+5703",
        "EPSG:32611+mllw",
    ],
)
def test_warp_compound_uses_horizontal_crs_only(src_srs, dst_srs):
    region = Region(-119, -118, 33, 34, srs=src_srs)
    expected = Region(*region, srs=4326).warp(32611)

    region.warp(dst_srs)

    assert tuple(region) == pytest.approx(tuple(expected))
    assert region.get_crs().to_epsg() == 32611

    region.warp(src_srs)

    assert CRS.from_user_input(region.srs).equals(
        CRS.from_epsg(4326),
        ignore_axis_order=True,
    )


def test_warp_equivalent_axis_order_preserves_bounds():
    region = Region(-119, -118, 33, 34, srs="OGC:CRS84")
    before = tuple(region)
    region.warp(4326)
    assert tuple(region) == before
    assert region.get_crs().to_epsg() == 4326


def test_region_operations_ignore_vertical_datum():
    a = Region(0, 2, 0, 2, srs="EPSG:4326+mllw")
    b = Region(1, 3, 1, 3, srs="EPSG:4326+msl")

    assert a.intersects(b)

    intersection = a.intersection(b)
    assert tuple(intersection) == (1, 2, 1, 2)
    assert intersection.get_crs().to_epsg() == 4326

    merged = a.merge(b)
    assert tuple(merged) == (0, 3, 0, 3)
    assert merged.get_crs().to_epsg() == 4326

    # Neither input should be modified.
    assert a.srs == "EPSG:4326+mllw"
    assert b.srs == "EPSG:4326+msl"


@pytest.mark.parametrize(
    "x,y,expected",
    [
        # Interior.
        (1, 1, True),
        # Edges.
        (0, 1, True),
        (2, 1, True),
        (1, 0, True),
        (1, 2, True),
        # Corners.
        (0, 0, True),
        (0, 2, True),
        (2, 0, True),
        (2, 2, True),
        # Outside.
        (-0.1, 1, False),
        (2.1, 1, False),
        (1, -0.1, False),
        (1, 2.1, False),
        # Nonfinite coordinates.
        (math.nan, 1, False),
        (1, math.nan, False),
        (math.inf, 1, False),
        (1, -math.inf, False),
    ],
)
def test_region_contains_xy_scalar(x, y, expected):
    region = Region(0, 2, 0, 2)

    assert region.contains_xy(x, y) is expected


def test_region_contains_xy_arrays():
    region = Region(0, 2, 0, 2, srs="EPSG:4326")

    x = np.array([-1, 0, 1, 2, 3, 1, np.nan, 1])
    y = np.array([1, 0, 1, 2, 1, 3, 1, np.nan])

    mask = region.contains_xy(x, y)

    assert isinstance(mask, np.ndarray)
    assert mask.dtype == np.bool_
    assert mask.shape == x.shape

    np.testing.assert_array_equal(
        mask,
        [False, True, True, True, False, False, False, False],
    )


def test_region_contains_xy_multidimensional():
    region = Region(0, 2, 0, 2)

    x, y = np.meshgrid(
        [-1, 0, 1, 2, 3],
        [-1, 0, 1, 2, 3],
    )

    mask = region.contains_xy(x, y)

    expected = np.zeros((5, 5), dtype=bool)
    expected[1:4, 1:4] = True

    assert mask.shape == x.shape
    np.testing.assert_array_equal(mask, expected)


def test_region_contains_xy_empty_arrays():
    region = Region(0, 2, 0, 2)

    mask = region.contains_xy(
        np.array([], dtype=float),
        np.array([], dtype=float),
    )

    assert isinstance(mask, np.ndarray)
    assert mask.dtype == np.bool_
    assert mask.shape == (0,)


@pytest.mark.parametrize(
    "bounds,x,y,expected",
    [
        # Vertical line.
        ((1, 1, 0, 2), 1, 1, True),
        ((1, 1, 0, 2), 1.1, 1, False),
        # Horizontal line.
        ((0, 2, 1, 1), 1, 1, True),
        ((0, 2, 1, 1), 1, 1.1, False),
        # Single point.
        ((1, 1, 1, 1), 1, 1, True),
        ((1, 1, 1, 1), 1, 2, False),
    ],
)
def test_region_contains_xy_degenerate(bounds, x, y, expected):
    region = Region(*bounds)

    assert not region.valid_p()
    assert region.valid_p(check_xy=False)
    assert region.contains_xy(x, y) is expected


@pytest.mark.parametrize(
    "bounds",
    [
        (2, 0, 0, 2),
        (0, 2, 2, 0),
        (None, 2, 0, 2),
        (math.nan, 2, 0, 2),
        (0, math.inf, 0, 2),
    ],
)
def test_region_contains_xy_invalid_region(bounds):
    region = Region(*bounds)

    with pytest.raises(ValueError, match="Invalid region"):
        region.contains_xy(1, 1)


def test_region_contains_xy_projected():
    region = Region(
        400000,
        500000,
        3700000,
        3800000,
        srs="EPSG:32611",
    )
    before = tuple(region), region.srs

    assert region.contains_xy(450000, 3750000)
    assert region.contains_xy(400000, 3700000)
    assert not region.contains_xy(399999, 3750000)

    assert (tuple(region), region.srs) == before


@pytest.mark.parametrize(
    "bounds, expected",
    [
        ((1, 3, 1, 3), True),  # Partial overlap
        ((0, 2, 0, 2), True),  # Identical
        ((0.5, 1.5, 0.5, 1.5), True),  # Contained
        ((2, 3, 0, 2), True),  # Shared edge
        ((2, 3, 2, 3), True),  # Shared corner
        ((3, 4, 3, 4), False),  # Disjoint
        ((1, 1, 0, 2), True),  # Vertical line
        ((0, 2, 1, 1), True),  # Horizontal line
        ((1, 1, 1, 1), True),  # Interior point
        ((2, 2, 2, 2), True),  # Boundary point
        ((3, 3, 3, 3), False),  # Exterior point
        ((3, 3, 0, 2), False),  # Exterior line
    ],
)
def test_intersects_bounds_contract(bounds, expected):
    a = Region(0, 2, 0, 2, srs="EPSG:4326")
    b = Region(*bounds, srs="OGC:CRS84")

    before = [(tuple(r), r.srs) for r in (a, b)]

    assert a.intersects_bounds(b) is expected
    assert b.intersects_bounds(a) is expected

    assert [(tuple(r), r.srs) for r in (a, b)] == before


def test_intersects_bounds_crs_contract():
    a = Region(0, 2, 0, 2, srs="EPSG:4326+mllw")
    b = Region(1, 3, 1, 3, srs="EPSG:4326+msl")

    assert a.intersects_bounds(b)

    projected = Region(1, 3, 1, 3, srs="EPSG:32611")

    with pytest.raises(ValueError, match="different CRSs"):
        a.intersects_bounds(projected)


@pytest.mark.parametrize(
    "bounds",
    [
        (2, 0, 0, 2),
        (0, 2, 2, 0),
        (None, 2, 0, 2),
        (math.nan, 2, 0, 2),
        (0, math.inf, 0, 2),
    ],
)
def test_intersects_bounds_invalid_region(bounds):
    a = Region(0, 2, 0, 2)
    b = Region(*bounds)

    with pytest.raises(ValueError):
        a.intersects_bounds(b)

    with pytest.raises(ValueError):
        b.intersects_bounds(a)


def test_bounds_overlap_does_not_change_intersection_contract():
    a = Region(0, 2, 0, 2)
    b = Region(2, 3, 0, 2)

    assert a.intersects_bounds(b)
    assert not a.intersects(b)
    assert a.intersection(b) is None
