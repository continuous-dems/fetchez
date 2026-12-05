"""Spatial validity and the FetchModule WGS84 contract."""

import math

import pytest
from pyproj import Transformer

from fetchez.modules.base import HttpDataset
from fetchez.spatial import Region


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
