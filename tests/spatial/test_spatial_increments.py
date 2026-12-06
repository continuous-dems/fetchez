"""Tests for CRS-aware GMT-style increments (fetchez.spatial)."""

import pytest
import math
from fetchez.spatial import (
    parse_increment,
    parse_increment_list,
    parse_increments,
    parse_increment_pair,
    _split_increment_list,
)
from fetchez.utils import str2inc


@pytest.mark.parametrize(
    "value,expected",
    [
        ("10", 10),
        ("100", 100),
        ("0.0010", 0.001),
        ("1e-3", 0.001),
        ("1.0e-3", 0.001),
        ("1E+3", 1000),
        (0.5, 0.5),
        ("1d", 1),
        ("30m", 0.5),
        ("15s", 15 / 3600),
        ("15c", 15 / 3600),
    ],
)
def test_geographic_and_numeric(value, expected):
    assert parse_increment(value) == pytest.approx(expected)


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "none",
        "0",
        0,
        "0s",
        "-1",
        "-1s",
        "10S",
        "10x",
        "nan",
        "inf",
        "10mm",
        "1/2",
    ],
)
def test_invalid(value):
    assert parse_increment(value) is None


@pytest.mark.parametrize(
    "value,expected",
    [
        ("10e", 10),
        ("100f", 30.48),
        ("1k", 1000),
        ("1M", 1609.344),
        ("1n", 1852),
        ("1u", 1200 / 3937),
        ("10t", 10),
    ],
)
def test_linear_to_utm(value, expected):
    assert parse_increment(value, crs="EPSG:32611") == pytest.approx(expected)


def test_geographic_linear_default_at_equator():
    assert parse_increment("10e") == pytest.approx(parse_increment("10e", at=(0, 0)))
    assert 0.00008 < parse_increment("10e") < 0.0001


def test_geographic_linear_latitude_and_axis():
    x_equator = parse_increment("100e", at=(0, 0), axis="x")
    x_midlat = parse_increment("100e", at=(-117, 45), axis="x")
    y_midlat = parse_increment("100e", at=(-117, 45), axis="y")
    assert x_midlat > x_equator
    assert y_midlat > 0


def test_projected_angular_requires_reference():
    with pytest.raises(ValueError, match="at="):
        parse_increment("1s", crs="EPSG:32611")


def test_projected_angular_with_reference():
    x = parse_increment("1s", crs="EPSG:32611", at=(-117, 33), axis="x")
    y = parse_increment("1s", crs="EPSG:32611", at=(-117, 33), axis="y")
    assert 20 < x < 30
    assert 28 < y < 33


def test_projected_feet_crs():
    # NAD83 / California zone 6 (ftUS)
    assert parse_increment("100e", crs="EPSG:2230") == pytest.approx(100 * 3937 / 1200)


def test_compatibility_wrapper():
    assert str2inc("15s") == pytest.approx(parse_increment("15s"))
    assert str2inc("10e", crs="EPSG:32611") == pytest.approx(10)


def test_unsupported_crs_and_axis():
    with pytest.raises(ValueError):
        parse_increment("1s", crs="not-a-crs")
    with pytest.raises(ValueError):
        parse_increment("1s", axis="z")


@pytest.mark.parametrize(
    "value, expected",
    [
        ("(1)s", 1 / 3600),
        ("(1/9)s", 1 / (9 * 3600)),
        ("(1/3)s", 1 / (3 * 3600)),
        ("(.1)s", 0.1 / 3600),
        ("(.1/36000)s", 0.1 / (36000 * 3600)),
        ("( .1 / 36000 ) s", 0.1 / (36000 * 3600)),
    ],
)
def test_parenthesized_increments(value, expected):
    assert parse_increment(value) == pytest.approx(expected)


def test_fractional_increment_pair():
    x, y = parse_increment_pair("(1/9)s/(1/3)s")

    assert x == pytest.approx(1 / (9 * 3600))
    assert y == pytest.approx(1 / (3 * 3600))


@pytest.mark.parametrize(
    "value",
    [
        "(1/9)s",
        "(1)s",
        "(.1)s",
        "(1/9)s/(1/3)s",
        "(1/9)s/3s",
        "1s/(1/3)s",
        "1s/3s",
        "1/2",
        "(1/9)",
    ],
)
def test_increment_pair_syntax(value):
    x, y = parse_increment_pair(value)
    assert x is not None
    assert y is not None
    assert x > 0
    assert y > 0


@pytest.mark.parametrize(
    "value",
    [
        "(1/9s",
        "1/9)s",
        "((1/9))s",
    ],
)
def test_invalid_increment_pair_syntax(value):
    with pytest.raises(ValueError):
        _split_increment_list(value)
    with pytest.raises(ValueError):
        parse_increment_pair(value)


@pytest.mark.parametrize(
    "value",
    [
        "(1/0)",
        "(1/0)s",
    ],
)
def test_zero_denominator(value):
    assert parse_increment(value) is None


def test_legacy_increment_pair():
    assert parse_increment_pair("1/2") == (1.0, 2.0)

    assert parse_increment("1/2") is None


def test_fractional_increment_nesting():
    fine = parse_increment("(1/9)s")
    coarse = parse_increment("1s")

    assert fine * 9 == pytest.approx(coarse, rel=1e-14)


def test_decimal_increment_truncation():
    fine = parse_increment(".11111111s")
    coarse = parse_increment("1s")

    assert not math.isclose(fine * 9, coarse, rel_tol=1e-14)


@pytest.mark.parametrize(
    "value",
    [
        "(0/1)s",
        "(1/0)s",
        "()s",
        "(1/9/3)s",
        "(0s)",
        "(abc)s",
        "(10*.3)s",
    ],
)
def test_invalid_fractional_increments(value):
    assert parse_increment(value) is None


@pytest.mark.parametrize(
    "value",
    [
        "(1/9)s",
        "(1/9) s",
        " (1/9) s ",
        "( 1 / 9 ) s",
    ],
)
def test_fractional_increment_whitespace(value):
    assert parse_increment(value) == pytest.approx(1 / (9 * 3600))


def test_native_fraction_increment():
    from fractions import Fraction

    assert parse_increment(Fraction(1, 9)) == pytest.approx(1 / 9)

    x, y = parse_increment_pair((Fraction(1, 9), Fraction(1, 3)))

    assert x == pytest.approx(1 / 9)
    assert y == pytest.approx(1 / 3)


def test_parse_increments_alias():
    assert parse_increments is parse_increment


@pytest.mark.parametrize(
    "value,expected",
    [
        ("1s", [1]),
        (" 1s ", [1]),
        ("1s/3s/9s", [1, 3, 9]),
        ("(1/9)s/(1/3)s/1s", [1 / 9, 1 / 3, 1]),
        ("(1/9)s / (1/3)s / 1s / 3s", [1 / 9, 1 / 3, 1, 3]),
        ("( 1 / 9 ) s/3s", [1 / 9, 3]),
        (["(1/9)s", "1s", "3s"], [1 / 9, 1, 3]),
        (("1s", "3s"), [1, 3]),
    ],
)
def test_parse_increment_list(value, expected):
    result = parse_increment_list(value)
    assert result == pytest.approx([v / 3600 for v in expected])


def test_parse_increment_list_scalars():
    from fractions import Fraction

    assert parse_increment_list(0.5) == pytest.approx([0.5])
    assert parse_increment_list(Fraction(1, 9)) == pytest.approx([1 / 9])
    assert parse_increment_list("1/2/4") == pytest.approx([1, 2, 4])


@pytest.mark.parametrize(
    "value",
    [
        "",
        "/",
        "1s/",
        "/1s",
        "1s//3s",
        "1s/abc/3s",
        "(1/9s/3s",
        "1s/(1/0)s",
        "((1/9))s/1s",
        [],
        ["1s", None],
        None,
    ],
)
def test_invalid_increment_list(value):
    with pytest.raises(ValueError):
        parse_increment_list(value)


def test_increment_list_per_item_axis():
    at = (-117, 45)
    x, y = parse_increment_list("100e/100e", at=at, axis=("x", "y"))

    assert x == pytest.approx(parse_increment("100e", at=at, axis="x"))
    assert y == pytest.approx(parse_increment("100e", at=at, axis="y"))
    assert x != pytest.approx(y)


def test_increment_list_axis_count_mismatch():
    with pytest.raises(ValueError):
        parse_increment_list("1s/3s/9s", axis=("x", "y"))


def test_increment_pair_single_value_uses_both_axes():
    at = (-117, 45)
    x, y = parse_increment_pair("100e", at=at)

    assert x == pytest.approx(parse_increment("100e", at=at, axis="x"))
    assert y == pytest.approx(parse_increment("100e", at=at, axis="y"))


@pytest.mark.parametrize(
    "value",
    [
        "(1/9)s/3s/1s",
        "1s/3s/9s",
        ("1s", "3s", "9s"),
        (),
        "abc",
        "1s/abc",
        None,
    ],
)
def test_invalid_increment_pair(value):
    with pytest.raises(ValueError):
        parse_increment_pair(value)


@pytest.mark.parametrize("lon", [179.999, -180.001, 539.999])
def test_linear_increment_wraps_longitude(lon):
    expected = parse_increment("1000e", at=(0, 35), axis="x")
    assert parse_increment("1000e", at=(lon, 35), axis="x") == pytest.approx(
        expected, rel=1e-9
    )


@pytest.mark.parametrize("lat", [-90, 90])
def test_linear_longitude_increment_at_pole_rejected(lat):
    with pytest.raises(ValueError):
        parse_increment("1000e", at=(0, lat), axis="x")
    with pytest.raises(ValueError):
        parse_increment_pair("1000e", at=(0, lat))


@pytest.mark.parametrize(
    "value, crs, at",
    [
        ("5e-324s", 4326, None),  # angular to geographic underflow
        ("1e308k", 32611, None),  # linear to projected overflow
        ("1e308k", 4326, (0, 0)),  # linear to geographic overflow
        ("1s", 32611, (0, 90)),  # angular to projected invalid displacement
    ],
)
def test_converted_increment_must_be_positive_and_finite(value, crs, at):
    # Use Y for the projected pole case: its endpoint exceeds 90 degrees.
    axis = "y" if value == "1s" else "x"
    with pytest.raises(ValueError):
        parse_increment(value, crs=crs, at=at, axis=axis)
    with pytest.raises(ValueError):
        parse_increment_pair(value, crs=crs, at=at)


@pytest.mark.parametrize("crs", ["EPSG:4979", "EPSG:4326+3855"])
def test_increment_uses_horizontal_component(crs):
    assert parse_increment_pair("100e", crs=crs, at=(-117, 35)) == pytest.approx(
        parse_increment_pair("100e", crs=4326, at=(-117, 35))
    )


@pytest.mark.parametrize("crs", [4978, 5703, 999999, "EPSG:4326+garbage"])
def test_increment_rejects_invalid_horizontal_crs(crs):
    with pytest.raises(ValueError):
        parse_increment_pair("1s", crs=crs)


@pytest.mark.parametrize(
    "value, crs, at",
    [
        ("1s", 4326, None),
        ("100e", 4326, (-117, 35)),
        ("1s", 32611, (-117, 35)),
        ("100e", 32611, None),
        ("100e", 2230, None),
    ],
)
def test_increment_pair_positive_finite_contract(value, crs, at):
    x, y = parse_increment_pair(value, crs=crs, at=at)
    assert all(math.isfinite(v) and v > 0 for v in (x, y))
