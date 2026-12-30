# tests/modules/test_provider_footprints.py
"""Modules whose search results carry a provider footprint must keep it.

AusSeabed's WFS index, the CDSE OData catalogue and NASA CMR (via earthaccess)
all return each item's footprint with the search results, but `run()` left it
off the entries, so inventories could not show where each file is (#552).
These tests use no network.
"""

import sys
import time
import types

import pytest

from fetchez.modules import ausseabed, cdse, earthaccess
from fetchez.spatial import Region

REGION = Region(150.0, 154.0, -36.0, -32.0)

SQUARE = {
    "type": "Polygon",
    "coordinates": [
        [[151.0, -34.0], [152.0, -34.0], [152.0, -33.0], [151.0, -33.0], [151.0, -34.0]]
    ],
}


def _assert_footprint(entry, *, source, bounds):
    assert entry["geometry"].bounds == pytest.approx(bounds)
    assert entry["geometry_crs"] == "EPSG:4326"
    assert entry["geometry_source"] == source
    assert entry["geometry_kind"] == "footprint"


# --- AusSeabed (WFS) -----------------------------------------------------------


def _wfs_feature(fid, url, geometry):
    return {
        "type": "Feature",
        "id": fid,
        "geometry": geometry,
        "properties": {
            "NAME": fid,
            "DATA_URL": url,
            "PRODUCT_STATUS": "Published",
            "PRODUCT_TYPE": "Bathymetry",
        },
    }


def test_ausseabed_entries_carry_the_wfs_footprint(monkeypatch, tmp_path):
    shifted = {
        "type": "Polygon",
        "coordinates": [
            [
                [151.5, -34.0],
                [153.0, -34.0],
                [153.0, -33.0],
                [151.5, -33.0],
                [151.5, -34.0],
            ]
        ],
    }
    features = [
        _wfs_feature("a", "https://example.test/a.zip", SQUARE),
        # Two index records for one file: the footprint covers both.
        _wfs_feature("b1", "https://example.test/b.zip", SQUARE),
        _wfs_feature("b2", "https://example.test/b.zip", shifted),
        _wfs_feature("c", "https://example.test/c.zip", None),
    ]
    monkeypatch.setattr(
        ausseabed.AusSeabed,
        "_get_json",
        lambda self, params: {
            "type": "FeatureCollection",
            "features": features if params["startIndex"] == 0 else [],
        },
    )

    mod = ausseabed.AusSeabed(src_region=REGION, outdir=str(tmp_path), use_cache=False)
    mod.run()

    by_url = {entry["url"]: entry for entry in mod.results}
    _assert_footprint(
        by_url["https://example.test/a.zip"],
        source="wfs_feature_geometry",
        bounds=(151.0, -34.0, 152.0, -33.0),
    )
    _assert_footprint(
        by_url["https://example.test/b.zip"],
        source="wfs_feature_geometry",
        bounds=(151.0, -34.0, 153.0, -33.0),
    )
    assert "geometry" not in by_url["https://example.test/c.zip"]


# --- CDSE (OData) --------------------------------------------------------------


class _Response:
    def __init__(self, payload=None, text="", status_code=200):
        self._payload = payload
        self.text = text
        self.status_code = status_code
        self.headers = {}

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


METADATA_XML = """<?xml version="1.0"?>
<Level-1C_User_Product xmlns="https://psd-14.sentinel2.eo.esa.int/PSD/User_Product_Level-1C.xsd">
  <IMAGE_FILE>GRANULE/L1C_T56HLH/IMG_DATA/T56HLH_B02</IMAGE_FILE>
  <IMAGE_FILE>GRANULE/L1C_T56HLH/IMG_DATA/T56HLH_B05</IMAGE_FILE>
</Level-1C_User_Product>
"""


def test_cdse_entries_carry_the_odata_geofootprint(monkeypatch, tmp_path):
    def fake_token(self):
        self._token_expiry = time.time() + 3600
        self._headers = {"Authorization": "Bearer test"}
        return "test"

    products = [
        {"Id": "p1", "Name": "S2A_ONE.SAFE", "GeoFootprint": SQUARE},
        {"Id": "p2", "Name": "S2A_TWO.SAFE"},
    ]

    def fake_get(url, *args, **kwargs):
        if "MTD_MSIL1C.xml" in url:
            return _Response(text=METADATA_XML)
        if "Products?" in url:
            return _Response(payload={"value": products})
        raise AssertionError(f"unexpected URL {url}")

    monkeypatch.setattr(cdse.CDSE, "refresh_token", fake_token)
    monkeypatch.setattr(cdse.requests, "get", fake_get)
    monkeypatch.setattr(
        cdse.requests, "head", lambda *args, **kwargs: _Response(status_code=200)
    )

    mod = cdse.CDSE(src_region=REGION, outdir=str(tmp_path), use_cache=False)
    mod.run()

    by_product = {
        entry["url"].split("Products(")[1].split(")")[0]: entry for entry in mod.results
    }
    assert set(by_product) == {"p1", "p2"}
    _assert_footprint(
        by_product["p1"],
        source="cdse_odata_geofootprint",
        bounds=(151.0, -34.0, 152.0, -33.0),
    )
    assert "geometry" not in by_product["p2"]


# --- earthaccess (NASA CMR) ----------------------------------------------------


class _Granule(dict):
    def __init__(self, gid, geometry, url):
        super().__init__(
            meta={"concept-id": gid},
            umm={"SpatialExtent": {"HorizontalSpatialDomain": {"Geometry": geometry}}},
        )
        self._url = url

    def data_links(self, access="external"):
        return [self._url]


def _rect(west, east, south, north):
    return {
        "WestBoundingCoordinate": west,
        "EastBoundingCoordinate": east,
        "SouthBoundingCoordinate": south,
        "NorthBoundingCoordinate": north,
    }


def _gpolygon(coords):
    return {
        "Boundary": {"Points": [{"Longitude": x, "Latitude": y} for x, y in coords]}
    }


def test_earthaccess_entries_carry_the_cmr_footprint(monkeypatch, tmp_path):
    granules = [
        _Granule(
            "G-rect",
            {"BoundingRectangles": [_rect(151, 152, -34, -33)]},
            "https://example.test/rect.h5",
        ),
        _Granule(
            "G-poly",
            {
                "GPolygons": [
                    _gpolygon(
                        [(151, -34), (152, -34), (152, -33), (151, -33), (151, -34)]
                    )
                ]
            },
            "https://example.test/poly.h5",
        ),
        # Crosses the antimeridian: no plain lon/lat polygon, so no geometry.
        _Granule(
            "G-dateline",
            {"BoundingRectangles": [_rect(179, -179, -34, -33)]},
            "https://example.test/dateline.h5",
        ),
        _Granule("G-none", {}, "https://example.test/none.h5"),
    ]
    fake = types.ModuleType("earthaccess")
    fake.search_data = lambda count=None, **query: granules
    monkeypatch.setitem(sys.modules, "earthaccess", fake)

    mod = earthaccess.EarthAccess(
        short_name="TEST",
        auth="none",
        src_region=REGION,
        outdir=str(tmp_path),
        use_cache=False,
    )
    mod.run()

    by_url = {entry["url"]: entry for entry in mod.results}
    for url in ("https://example.test/rect.h5", "https://example.test/poly.h5"):
        _assert_footprint(
            by_url[url],
            source="cmr_umm_spatial_extent",
            bounds=(151.0, -34.0, 152.0, -33.0),
        )
    assert "geometry" not in by_url["https://example.test/dateline.h5"]
    assert "geometry" not in by_url["https://example.test/none.h5"]
