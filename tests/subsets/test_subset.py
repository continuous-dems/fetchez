"""Initial scientific subset regression tests."""

import numpy as np
import pytest
import rasterio

from fetchez.subset import subset_hdf5, write_geotiff

h5py = pytest.importorskip("h5py")


@pytest.mark.parametrize("reverse_x", [False, True])
@pytest.mark.parametrize("reverse_y", [False, True])
def test_global_seam(tmp_path, reverse_x, reverse_y):
    x = np.arange(360.0)
    y = np.arange(-3.0, 4.0)
    values = np.arange(7 * 360, dtype="float64").reshape(7, 360)
    path = tmp_path / "test.h5"
    with h5py.File(path, "w") as ds:
        ds["longitude"] = x[::-1] if reverse_x else x
        ds["latitude"] = y[::-1] if reverse_y else y
        ds["mss"] = values[:: (-1 if reverse_y else 1), :: (-1 if reverse_x else 1)]
    with h5py.File(path, "r") as ds:
        result = subset_hdf5(ds, (-2, 2, -1, 1), variable="mss", periodic_x=True)
    expected = values[2:5][::-1][:, [358, 359, 0, 1, 2]]
    np.testing.assert_array_equal(result.data, expected)
    assert result.transform * (0.5, 0.5) == pytest.approx((-2, 1))
    tif = tmp_path / "subset.tif"
    write_geotiff(result, tif)
    with rasterio.open(tif) as src:
        np.testing.assert_array_equal(src.read(1), expected)
        assert src.crs.to_epsg() == 4326


def test_packing(tmp_path):
    with h5py.File(tmp_path / "packed.h5", "w") as ds:
        ds["longitude"] = [0.0, 1.0]
        ds["latitude"] = [1.0, 0.0]
        var = ds.create_dataset("z", data=np.array([[2, -999], [6, 8]], dtype="int16"))
        var.attrs["_FillValue"] = -999
        var.attrs["scale_factor"] = 0.5
        var.attrs["add_offset"] = 10.0
        result = subset_hdf5(ds, (-0.5, 1.5, -0.5, 1.5), variable="z")
        np.testing.assert_allclose(
            result.data, [[11, np.nan], [13, 14]], equal_nan=True
        )


def test_no_overlap_and_size_guard(tmp_path):
    with h5py.File(tmp_path / "grid.h5", "w") as ds:
        ds["longitude"] = [0.0, 1.0]
        ds["latitude"] = [1.0, 0.0]
        ds["z"] = np.zeros((2, 2))
        with pytest.raises(ValueError, match="No longitude overlap"):
            subset_hdf5(ds, (10, 11, 0, 1), variable="z")
        with pytest.raises(ValueError, match="max_cells"):
            subset_hdf5(ds, (0, 1, 0, 1), variable="z", max_cells=1)


def test_polar_and_alternate_variable(tmp_path):
    with h5py.File(tmp_path / "polar.h5", "w") as ds:
        ds["longitude"] = np.arange(360.0)
        ds["latitude"] = [88.0, 89.0, 90.0]
        ds["mss"] = np.ones((3, 360))
        ds["sigma"] = np.full((3, 360), 2.0)
        result = subset_hdf5(ds, (179, 181, 89, 90), variable="sigma", periodic_x=True)
        assert result.data.shape == (2, 3)
        np.testing.assert_array_equal(result.data, np.full((2, 3), 2.0))
        assert result.transform * (0.5, 0.5) == pytest.approx((179, 90))
