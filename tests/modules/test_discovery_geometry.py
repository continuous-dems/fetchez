# tests/modules/test_discovery_geometry.py
"""Modules that know each file's extent at discovery must put it on the entry.

NASADEM names each tile by its 1x1 degree cell, and the HRDEM mosaic and
Maxar STAC searches return a footprint for every item. `run()` dropped that
geometry, so inventories could not show where each file is (issue #552).
These tests use no network.
"""

import datetime
from pathlib import Path

import pytest

from fetchez.modules import hrdem, nasadem
from fetchez.spatial import Region

FOOTPRINT = {
    "type": "Polygon",
    "coordinates": [
        [[-123.0, 49.0], [-122.0, 49.0], [-122.0, 50.0], [-123.0, 50.0], [-123.0, 49.0]]
    ],
}


def _assert_geometry(entry, *, source, kind, bounds):
    assert entry["geometry"].bounds == pytest.approx(bounds)
    assert entry["geometry_crs"] == "EPSG:4326"
    assert entry["geometry_source"] == source
    assert entry["geometry_kind"] == kind
    assert entry["geometry_type"] == "Polygon"


def test_nasadem_entries_carry_their_tile_cell(tmp_path):
    mod = nasadem.NASADEM(
        src_region=Region(-105.5, -104.5, 39.5, 40.5),
        outdir=str(tmp_path),
        use_cache=False,
    )
    mod.run()

    by_name = {Path(entry["dst_fn"]).name: entry for entry in mod.results}
    assert set(by_name) == {
        "NASADEM_HGT_n39w106.tif",
        "NASADEM_HGT_n40w106.tif",
        "NASADEM_HGT_n39w105.tif",
        "NASADEM_HGT_n40w105.tif",
    }
    # Tiles are named by their lower-left corner.
    _assert_geometry(
        by_name["NASADEM_HGT_n39w106.tif"],
        source="nasadem_tile_name",
        kind="bounding_box",
        bounds=(-106.0, 39.0, -105.0, 40.0),
    )
    _assert_geometry(
        by_name["NASADEM_HGT_n40w105.tif"],
        source="nasadem_tile_name",
        kind="bounding_box",
        bounds=(-105.0, 40.0, -104.0, 41.0),
    )


class _FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self._payload


def test_hrdem_mosaic_entries_carry_the_stac_footprint(monkeypatch, tmp_path):
    features = [
        {
            "id": "with-footprint",
            "geometry": FOOTPRINT,
            "assets": {"dtm": {"href": "https://example.test/with.tif"}},
        },
        {
            "id": "no-footprint",
            "geometry": None,
            "assets": {"dtm": {"href": "https://example.test/without.tif"}},
        },
    ]
    monkeypatch.setattr(
        hrdem.requests,
        "post",
        lambda *args, **kwargs: _FakeResponse({"features": features}),
    )

    mod = hrdem.HRDEM(
        src_region=Region(-124.0, -121.0, 48.5, 50.5),
        outdir=str(tmp_path),
        use_cache=False,
    )
    mod.run()

    by_url = {entry["url"]: entry for entry in mod.results}
    _assert_geometry(
        by_url["https://example.test/with.tif"],
        source="stac_item_geometry",
        kind="footprint",
        bounds=(-123.0, 49.0, -122.0, 50.0),
    )
    # An item without a footprint still yields an entry, just no geometry.
    assert "geometry" not in by_url["https://example.test/without.tif"]


def test_maxar_entries_carry_the_stac_item_footprint(monkeypatch, tmp_path):
    pystac = pytest.importorskip("pystac")
    from fetchez.modules import maxar

    item = pystac.Item(
        id="scene-1",
        geometry=FOOTPRINT,
        bbox=[-123.0, 49.0, -122.0, 50.0],
        datetime=datetime.datetime(2023, 9, 12),
        properties={},
    )
    item.add_asset("visual", pystac.Asset(href="https://example.test/scene-1.tif"))

    class FakeCatalog:
        def get_all_items(self):
            return iter([item])

    monkeypatch.setattr(
        pystac.Catalog, "from_file", classmethod(lambda cls, url: FakeCatalog())
    )

    mod = maxar.MaxarOpenData(
        event="Test-Event",
        src_region=Region(-124.0, -121.0, 48.5, 50.5),
        outdir=str(tmp_path),
        use_cache=False,
    )
    mod.run()

    assert len(mod.results) == 1
    _assert_geometry(
        mod.results[0],
        source="stac_item_geometry",
        kind="footprint",
        bounds=(-123.0, 49.0, -122.0, 50.0),
    )
