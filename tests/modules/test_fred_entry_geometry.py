# tests/modules/test_fred_entry_geometry.py
"""FRED-backed modules must carry each dataset's index footprint into results.

These modules build a local FRED index whose features have a footprint
geometry, but `run()` searched for properties only, so result entries had no
`geometry` and inventories could not show where each dataset is (issue #552).
"""

import pytest

from fetchez import fred, spatial
from fetchez.modules import (
    charts,
    copernicus,
    etopo,
    usgs_ds487,
    usgs_ds702,
    usgs_ds781,
    usgs_of1221,
    usgs_of2005_1170,
    usgs_of2014_1094,
    usgs_sim3324,
    wsf,
)
from fetchez.spatial import Region

# Puget Sound area (west, east, south, north)
REGION = Region(-125.0, -120.0, 45.0, 50.0, srs="EPSG:4326")

FOOTPRINT = {
    "type": "Polygon",
    "coordinates": [
        [[-123.0, 47.0], [-122.0, 47.0], [-122.0, 48.0], [-123.0, 48.0], [-123.0, 47.0]]
    ],
}

MODULES = [
    (usgs_ds487.USGS_DS487, {"ID": "survey"}),
    (usgs_ds702.USGS_DS702, {"ID": "survey"}),
    (usgs_ds781.USGS_DS781, {"ID": "survey"}),
    (usgs_of1221.USGS_OF1221, {"ID": "survey"}),
    (usgs_of2005_1170.USGS_OF2005_1170, {"ID": "cntr10m"}),
    (usgs_of2014_1094.USGS_OF2014_1094, {"ID": "survey"}),
    (usgs_sim3324.USGS_SIM3324, {"ID": "survey"}),
    (etopo.ETOPO, {"Name": "tile", "DataType": "bed", "DataFormat": "gtif"}),
    (copernicus.CopernicusDEM, {"DataType": "1", "Resolution": "30m"}),
    (wsf.WSF, {"Name": "tile"}),
    (charts.NOAACharts, {"Name": "chart", "DataType": "ENC"}),
]


def _fake_fred(extra_props):
    """Stand-in for fred.FRED that holds one indexed dataset and never downloads."""

    class FakeFRED(fred.FRED):
        def __init__(self, name="FRED", **kwargs):
            self.name = name
            self.features = [
                {
                    "type": "Feature",
                    "geometry": FOOTPRINT,
                    "properties": {
                        "DataSource": name,
                        "DataLink": "https://example.com/data/survey.zip",
                        "Info": "test survey",
                        **extra_props,
                    },
                }
            ]

    return FakeFRED


@pytest.mark.parametrize("module_cls, extra_props", MODULES)
def test_results_include_index_footprint(
    tmp_path, monkeypatch, module_cls, extra_props
):
    monkeypatch.setattr(fred, "FRED", _fake_fred(extra_props))

    mod = module_cls(src_region=REGION, outdir=str(tmp_path))
    mod.run()

    assert len(mod.results) == 1
    entry = mod.results[0]
    assert "geom" not in entry
    assert entry["geometry"].equals(spatial.normalize_geometry(FOOTPRINT))
    assert entry["geometry_crs"] == "EPSG:4326"
    assert entry["geometry_source"] == "fred_index_feature"
