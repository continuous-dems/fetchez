"""Digital Coast tile footprints must keep the tile index's own CRS."""

import numpy as np
from pyogrio.raw import write
from shapely import to_wkb
from shapely.geometry import box

from fetchez.modules.dav import DAV
from fetchez.spatial import Region, entry_geometry


def test_projected_tile_index_footprints_are_reprojected(tmp_path):
    # One lidar tile near Tacoma, stored in UTM zone 10N metres (EPSG:26910)
    # (written with pyogrio only, since geopandas isn't a test dependency)
    shp = tmp_path / "index.shp"
    write(
        str(shp),
        geometry=np.array(
            [to_wkb(box(540000, 5230000, 541000, 5231000))], dtype=object
        ),
        field_data=[
            np.array(["tile_1.laz"], dtype=object),
            np.array(["https://example.com/data/"], dtype=object),
        ],
        fields=["name", "url"],
        geometry_type="Polygon",
        crs="EPSG:26910",
        driver="ESRI Shapefile",
    )

    mod = DAV(
        src_region=Region(-123.0, -122.0, 47.0, 47.5),
        outdir=str(tmp_path),
        use_cache=False,
    )
    mod._process_index_shapefile(str(shp), "1234", "lidar", False, "2020")

    assert len(mod.results) == 1
    geom = entry_geometry(
        mod.results[0]
    )  # used to raise: "exceeds WGS84 coordinate limits"
    w, s, e, n = geom.bounds
    assert -123.0 < w < e < -122.0
    assert 47.0 < s < n < 47.5
    assert np.isclose(e - w, 0.0132, atol=0.001)  # ~1 km of longitude at 47 N
