"""One entry with an unusable geometry must not fail the whole module's inventory."""

import json
import logging
from types import SimpleNamespace

from shapely.geometry import box

from fetchez.hooks.inventory import Inventory


def entries():
    module = SimpleNamespace(name="dav", instance_id="dav_1")
    good = {
        "url": "https://example.com/good.laz",
        "dst_fn": "good.laz",
        "data_type": "lidar",
        "geometry": box(-122.5, 47.0, -122.4, 47.1),
    }
    # projected metres read as degrees: fails the WGS84 bounds check in entry_geometry
    bad = {
        "url": "https://example.com/bad.laz",
        "dst_fn": "bad.laz",
        "data_type": "lidar",
        "geometry": box(540000, 5230000, 541000, 5231000),
    }
    return [(module, good), (module, bad)]


def test_bad_geometry_is_logged_and_entry_kept_without_geometry(tmp_path, caplog):
    out = tmp_path / "inventory.geojson"
    with caplog.at_level(logging.WARNING, logger="fetchez.hooks.inventory"):
        Inventory(output=out).run(entries())

    features = json.loads(out.read_text())["features"]
    by_file = {f["properties"]["filename"]: f for f in features}
    assert set(by_file) == {"good.laz", "bad.laz"}
    assert by_file["good.laz"]["geometry"] is not None
    assert by_file["bad.laz"]["geometry"] is None
    assert any(
        "bad.laz" in r.getMessage() and "dav" in r.getMessage() for r in caplog.records
    )


def test_bad_geometry_is_skipped_when_geometry_required(tmp_path, caplog):
    out = tmp_path / "inventory.geojson"
    with caplog.at_level(logging.WARNING, logger="fetchez.hooks.inventory"):
        Inventory(output=out, geometry_required=True).run(entries())

    features = json.loads(out.read_text())["features"]
    assert [f["properties"]["filename"] for f in features] == ["good.laz"]
    assert any("bad.laz" in r.getMessage() for r in caplog.records)
