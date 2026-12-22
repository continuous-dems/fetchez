# tests/modules/test_point_station_geometry.py
"""Point-station modules must attach their station location as `geometry`.

`add_entry_to_results` passes unknown keyword arguments straight through, so a
module that writes `geom=` produces entries with a stray `geom` key and no
`geometry`, and downstream inventories lose the station location (issue #552).
"""

import json
from pathlib import Path

from fetchez.modules import psmsl, uhslc
from fetchez.spatial import Region

# Puget Sound area (west, east, south, north)
REGION = Region(-125.0, -120.0, 45.0, 50.0, srs="EPSG:4326")


def _fake_fetch(text):
    """Stand-in for core.Fetch that writes `text` instead of downloading."""

    class FakeFetch:
        def __init__(self, url, *args, **kwargs):
            self.url = url

        def fetch_file(self, dst_fn, *args, **kwargs):
            Path(dst_fn).write_text(text, encoding="utf-8")
            return 0

    return FakeFetch


def _assert_point(entry, lon, lat):
    assert "geom" not in entry
    assert entry["geometry"] == {"type": "Point", "coordinates": [lon, lat]}


def test_psmsl_entries_have_geometry(tmp_path, monkeypatch):
    filelist = (
        "127;  47.602; -122.338; SEATTLE; 960; 140; N\n"
        "1;  51.000;  -10.000; OUTSIDE; 1; 1; N\n"
    )
    monkeypatch.setattr(psmsl.core, "Fetch", _fake_fetch(filelist))

    mod = psmsl.PSMSL(src_region=REGION, outdir=str(tmp_path))
    mod.run()

    assert len(mod.results) == 1
    _assert_point(mod.results[0], -122.338, 47.602)


def test_uhslc_entries_have_geometry(tmp_path, monkeypatch):
    meta = {
        "type": "FeatureCollection",
        "features": [
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [-122.338, 47.602]},
                "properties": {
                    "uhslc_id": 556,
                    "location_name": "Seattle",
                    "country": "USA",
                },
            },
            {
                "type": "Feature",
                "geometry": {"type": "Point", "coordinates": [-10.0, 51.0]},
                "properties": {"uhslc_id": 1, "location_name": "Outside"},
            },
        ],
    }
    monkeypatch.setattr(uhslc.core, "Fetch", _fake_fetch(json.dumps(meta)))

    mod = uhslc.UHSLC(src_region=REGION, outdir=str(tmp_path))
    mod.run()

    assert len(mod.results) == 1
    _assert_point(mod.results[0], -122.338, 47.602)
    # The downloaded metadata file is cleaned up after parsing.
    assert not (tmp_path / "uhslc_meta.geojson").exists()
