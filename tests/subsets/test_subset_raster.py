"""Native raster window tests, independent of optional h5py."""

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin
from rasterio.warp import transform_bounds
from fetchez.subset import subset_raster, write_geotiff


@pytest.fixture
def source(tmp_path):
    path = tmp_path / "source.tif"
    data = np.arange(100, dtype="int16").reshape(10, 10)
    data[3, 3] = -9999
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=10,
        height=10,
        count=2,
        dtype="int16",
        crs="EPSG:4326",
        transform=from_origin(-120, 40, 0.1, 0.1),
        nodata=-9999,
    ) as ds:
        ds.write(data, 1)
        ds.write(data, 2)
        ds.scales = (1.0, 0.5)
        ds.offsets = (0.0, 10.0)
    return path, data


def test_native_window(source, tmp_path):
    path, data = source
    with rasterio.open(path) as ds:
        result = subset_raster(ds, (-119.8, -119.5, 39.5, 39.8), band=2)
        assert result.transform == ds.window_transform(
            rasterio.windows.Window(2, 2, 3, 3)
        )
    expected = data[2:5, 2:5]
    np.testing.assert_array_equal(result.data, expected)
    assert result.data.dtype == np.int16
    assert result.scale == 0.5 and result.offset == 10
    np.testing.assert_array_equal(result.mask, expected == -9999)
    out = tmp_path / "subset.tif"
    write_geotiff(result, out)
    with rasterio.open(out) as ds:
        np.testing.assert_array_equal(ds.read(1), result.data)
        assert ds.crs.to_epsg() == 4326
        assert ds.nodata == -9999
        assert ds.scales == (0.5,) and ds.offsets == (10.0,)
        np.testing.assert_array_equal(ds.read(1, masked=True).mask, result.mask)


def test_clip_and_guard(source):
    path, _ = source
    with rasterio.open(path) as ds:
        assert subset_raster(ds, (-121, -119.8, 39.8, 41)).data.shape == (2, 2)
        with pytest.raises(ValueError, match="No raster overlap"):
            subset_raster(ds, (0, 1, 0, 1))
        with pytest.raises(ValueError, match="max_cells"):
            subset_raster(ds, (-120, -119, 39, 40), max_cells=1)
        with pytest.raises(ValueError, match="Band"):
            subset_raster(ds, (-120, -119, 39, 40), band=3)


def test_projected_native_grid(tmp_path):
    path = tmp_path / "projected.tif"
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=10,
        height=10,
        count=1,
        dtype="float32",
        crs="EPSG:3857",
        transform=from_origin(0, 10000, 1000, 1000),
    ) as ds:
        ds.write(np.arange(100, dtype="float32").reshape(10, 10), 1)
    w, s, e, n = transform_bounds("EPSG:3857", "EPSG:4326", 2001, 4001, 4999, 6999)
    with rasterio.open(path) as ds:
        result = subset_raster(ds, (w, e, s, n))
        np.testing.assert_array_equal(result.data, ds.read(1)[3:6, 2:5])
        assert rasterio.crs.CRS.from_user_input(result.crs).to_epsg() == 3857
        assert result.transform.a == 1000


def test_internal_mask_and_band_metadata(tmp_path):
    path = tmp_path / "masked.tif"
    values = np.arange(16, dtype="uint8").reshape(4, 4)
    valid = np.ones((4, 4), dtype="uint8") * 255
    valid[1, 1] = 0
    with rasterio.Env(GDAL_TIFF_INTERNAL_MASK=True):
        with rasterio.open(
            path,
            "w",
            driver="GTiff",
            width=4,
            height=4,
            count=1,
            dtype="uint8",
            crs="EPSG:4326",
            transform=from_origin(0, 4, 1, 1),
        ) as ds:
            ds.write(values, 1)
            ds.write_mask(valid)
            ds.set_band_description(1, "classification")
            ds.set_band_unit(1, "class")
            ds.update_tags(AREA_OR_POINT="Point")
    with rasterio.open(path) as ds:
        subset = subset_raster(ds, (1, 3, 1, 3))
    out = tmp_path / "out.tif"
    write_geotiff(subset, out)
    assert not (tmp_path / "out.tif.msk").exists()
    with rasterio.open(out) as ds:
        assert ds.dtypes == ("uint8",)
        assert ds.nodata is None
        assert ds.descriptions == ("classification",)
        assert ds.units == ("class",)
        assert ds.tags()["AREA_OR_POINT"] == "Point"
        np.testing.assert_array_equal(ds.read(1), values[1:3, 1:3])
        np.testing.assert_array_equal(ds.read_masks(1), valid[1:3, 1:3])
