"""RemoteSubset lifecycle and identity regression tests; no external services."""

import json
from pathlib import Path

import numpy as np
import pytest
import rasterio
from rasterio.transform import from_origin

from fetchez.core import FetchCancelled, FetchContext, FetchError
from fetchez.entry import dataset_id, serialize_entry, deserialize_entry
from fetchez.modules.remote_subset import RemoteSubset
from fetchez.spatial import Region, entry_geometry


def module(tmp_path, **kwargs):
    args = dict(
        url="https://example.test/grid.tif",
        backend="raster",
        src_region=Region(-2, 2, -1, 1, srs="EPSG:4326"),
        outdir=tmp_path,
    )
    args.update(kwargs)
    return RemoteSubset(**args)


def discover(mod):
    mod.run()
    return mod.results[0]


def test_identity(tmp_path):
    a = discover(module(tmp_path, buffer="0.1d"))
    b = discover(
        module(
            tmp_path / "other",
            buffer="6m",
            cache_size=0,
            range_tries=1,
            overwrite=True,
            weight=2,
        )
    )
    assert a["subset_id"] == b["subset_id"]
    assert dataset_id(a) == dataset_id(b)
    assert Path(a["dst_fn"]).name == Path(b["dst_fn"]).name
    for kwargs in (
        dict(buffer="0.2d"),
        dict(band=2),
        dict(source_version="v2"),
        dict(src_region=Region(-3, 2, -1, 1)),
    ):
        options = {"buffer": "0.1d", **kwargs}
        assert discover(module(tmp_path, **options))["subset_id"] != a["subset_id"]
    restored = deserialize_entry(
        json.loads(json.dumps(serialize_entry(a), allow_nan=False))
    )
    assert restored["subset_spec"] == a["subset_spec"]
    assert dataset_id(restored) == dataset_id(a)
    assert "geometry" not in a


def test_buffer_in_query_crs(tmp_path):
    original = Region(1000, 2000, 3000, 4000, srs="EPSG:3857")
    mod = module(tmp_path, src_region=original, buffer="100e/200e")
    region = discover(mod)["subset_spec"]["region"]
    assert region == dict(
        xmin=900.0, xmax=2100.0, ymin=2800.0, ymax=4200.0, crs="EPSG:3857"
    )
    assert mod.region.equals(original)
    assert discover(module(tmp_path, buffer="(1/3)s"))["subset_id"]
    with pytest.raises(ValueError):
        discover(module(tmp_path, buffer="nonsense"))


@pytest.fixture
def source(tmp_path, monkeypatch):
    path = tmp_path / "source.tif"
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=8,
        height=4,
        count=1,
        dtype="int16",
        crs="EPSG:4326",
        transform=from_origin(-4, 2, 1, 1),
    ) as ds:
        ds.write(np.arange(32, dtype="int16").reshape(4, 8), 1)
    calls = []

    def vsi(url):
        calls.append(url)
        return str(path)

    monkeypatch.setattr("fetchez.modules.remote_subset.gdal_vsi_path", vsi)
    return calls


def test_acquisition_and_reuse(tmp_path, source):
    mod = module(tmp_path)
    entry = discover(mod)
    assert not source
    assert mod.fetch_entry(entry) == 0
    assert len(source) == 1
    assert entry["status"] == 0
    assert entry_geometry(entry).bounds == (-2, -1, 2, 1)
    with rasterio.open(entry["dst_fn"]) as ds:
        assert ds.dtypes == ("int16",)
        assert ds.tags()["subset_id"] == entry["subset_id"]
        np.testing.assert_array_equal(ds.read(1), [[10, 11, 12, 13], [18, 19, 20, 21]])
    fresh = discover(module(tmp_path))
    assert mod.fetch_entry(fresh) == 0
    assert len(source) == 1
    assert fresh["geometry"].equals(entry["geometry"])
    assert dataset_id(fresh) == dataset_id(entry)


def test_failed_overwrite_and_cancellation(tmp_path, source, monkeypatch):
    mod = module(tmp_path, overwrite=True)
    entry = discover(mod)
    mod.fetch_entry(entry)
    path = Path(entry["dst_fn"])
    original = path.read_bytes()

    def fail(*args, **kwargs):
        raise OSError("simulated output failure")

    monkeypatch.setattr("fetchez.subset.write_geotiff", fail)
    with pytest.raises(OSError):
        mod.fetch_entry(entry)
    assert path.read_bytes() == original
    mod.context = FetchContext()
    mod.context.cancel()
    with pytest.raises(FetchCancelled):
        mod.fetch_entry(entry)
    assert path.read_bytes() == original


def test_tampered_spec(tmp_path):
    mod = module(tmp_path)
    entry = discover(mod)
    entry["subset_spec"]["band"] = 2
    with pytest.raises(FetchError, match="specification changed"):
        mod.fetch_entry(entry)


def test_hdf_variable_identity(tmp_path):
    a = discover(module(tmp_path, backend="hdf5", variable="mss", periodic_x=True))
    b = discover(module(tmp_path, backend="hdf5", variable="sigma", periodic_x=True))
    assert dataset_id(a) != dataset_id(b)


def test_wrapped_output_geometry(tmp_path):
    path = tmp_path / "wrapped.tif"
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=4,
        height=2,
        count=1,
        dtype="uint8",
        crs="EPSG:4326",
        transform=from_origin(178, 1, 1, 1),
    ) as ds:
        ds.write(np.ones((2, 4), dtype="uint8"), 1)
    entry = RemoteSubset._output_metadata(path)
    geom = entry_geometry(entry)
    assert geom.geom_type == "MultiPolygon"
    assert geom.area == pytest.approx(8)
    assert geom.bounds == (-180, -1, 180, 1)
