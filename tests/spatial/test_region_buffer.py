# tests/spatial/test_region_buffer


import pytest

from fetchez.spatial import Region, parse_increment


@pytest.mark.parametrize(
    "mode,margin",
    [
        ("mean", (7, 7)),
        ("axis", (10, 4)),
        ("min", (4, 4)),
        ("max", (10, 10)),
    ],
)
def test_percentage_modes(mode, margin):
    r = Region(0, 100, 0, 40)
    x, y = margin
    assert r.buffer(10, pct_mode=mode) is r
    assert r.to_list() == pytest.approx([-x, 100 + x, -y, 40 + y])


@pytest.mark.parametrize(
    "mode,margin",
    [
        ("legacy", 10),
        ("outward", 20),
        ("inward", 10),
        ("nearest", 20),
        ("none", 19),
    ],
)
def test_rounding(mode, margin):
    r = Region(0, 100, 0, 100).buffer(x_bv=19, y_bv=0, x_inc=10, rounding=mode)
    assert r.to_list() == [-margin, 100 + margin, 0, 100]


def test_legacy_subcell_and_zero():
    r = Region(0, 100, 0, 100).buffer(x_bv=5, y_bv=0, x_inc=10)
    assert r.to_list() == [-5, 105, 0, 100]


def test_signed_and_y_only_rounding():
    r = Region(0, 100, 0, 100).buffer(x_bv=-19, y_bv=-19, y_inc=10, rounding="outward")
    assert r.to_list() == [19, 81, 10, 90]


def test_projected_units():
    r = Region(500000, 510000, 3600000, 3610000, srs="EPSG:32611")
    r.buffer(x_bv="1k", y_bv="-500e")
    assert r.to_list() == [499000, 511000, 3600500, 3609500]
    assert r.srs == "EPSG:32611"


def test_geographic_units():
    r = Region(-118, -117, 59, 61, srs="EPSG:4326")
    r.buffer(x_bv="1k", y_bv="1k")
    assert (r.xmax + 117) > (r.ymax - 61) * 1.9


def test_fraction_zero_and_independent_increments():
    r = Region(0, 1, 0, 1).buffer(
        x_bv="0e", y_bv="(1/3)s", y_inc="(1/9)s", rounding="outward"
    )
    assert r.to_list() == pytest.approx([0, 1, -1 / 10800, 1 + 1 / 10800])
    assert parse_increment("0e") is None


@pytest.mark.parametrize(
    "kwargs",
    [
        {"x_bv": float("nan")},
        {"x_bv": "bad"},
        {"x_inc": 0},
        {"x_inc": -1},
        {"pct": float("inf")},
        {"x_bv": -50},
        {"x_bv": -51},
        {"rounding": "bad"},
        {"pct_mode": "bad"},
        {"geographic": "bad"},
    ],
)
def test_failure_atomic(kwargs):
    r = Region(0, 100, 0, 100)
    with pytest.raises(ValueError):
        r.buffer(**kwargs)
    assert r.to_list() == [0, 100, 0, 100]


def test_geographic_policies():
    r = Region(179, 180, 88, 90)
    assert r.copy().buffer(x_bv=1, y_bv=1).to_list() == [178, 181, 87, 91]
    with pytest.raises(ValueError):
        r.buffer(x_bv=1, y_bv=1, geographic="raise")
    assert r.to_list() == [179, 180, 88, 90]
    assert r.buffer(x_bv=1, y_bv=1, geographic="clip").to_list() == [178, 180, 87, 90]


def test_projected_bounds_not_clipped():
    r = Region(500000, 510000, 3600000, 3610000, srs="EPSG:32611")
    assert r.buffer(x_bv=10, geographic="clip").xmin == 499990


def test_degenerate_and_invalid_input():
    assert Region(0, 0, 0, 0).buffer(x_bv=1, y_bv=1).to_list() == [-1, 1, -1, 1]
    r = Region()
    assert r.buffer() is r


def test_near_integer_outward():
    r = Region(0, 1, 0, 1).buffer(
        x_bv=0.30000000000000004, x_inc=0.1, rounding="outward"
    )
    assert r.xmin == pytest.approx(-0.3)
