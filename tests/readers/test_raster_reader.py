"""Regression tests for the generic raster reader."""

import numpy as np
import pytest
import rasterio
from rasterio.crs import CRS
from rasterio.errors import RasterioIOError
from rasterio.transform import from_origin
from rasterio.windows import Window

from fetchez.streams.readers.raster import RasterReader
from fetchez.registry import ReaderRegistry, ProfileRegistry, DataTypeRegistry
from fetchez.spatial import Region

TRANSFORM = from_origin(-124.0, 42.0, 0.01, 0.01)


@pytest.fixture(scope="module")
def reader_cls():
    yield RasterReader


@pytest.fixture
def raster(tmp_path):
    path = tmp_path / "sample.tif"
    data = np.arange(2 * 8 * 10, dtype="float32").reshape(2, 8, 10)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=10,
        height=8,
        count=2,
        dtype="float32",
        nodata=-9999,
        transform=from_origin(100, 50, 2, 2),
        crs="EPSG:4326",
    ) as dst:
        dst.write(data)
    return path, data


def test_existing_chunk_fields(reader_cls, raster):
    path, original = raster
    chunks = list(reader_cls(str(path), chunk_size=4).yield_chunks())
    assert len(chunks) == 6
    assert all(c["data"].ndim == 3 for c in chunks)
    assert np.array_equal(chunks[0]["data"], original[:, :4, :4])
    assert chunks[0]["window"] == chunks[0]["read_window"]
    assert chunks[0]["context"] is chunks[-1]["context"]
    context = chunks[0]["context"]
    assert context.profile["count"] == 2
    assert context.profile["width"] == 10
    assert context.source_profile["height"] == 8
    assert context.source.endswith("sample.tif")
    assert context.metadata["selection_window"] == Window(0, 0, 10, 8)


def test_full_window(reader_cls, raster):
    path, original = raster
    chunks = list(reader_cls(str(path), chunk_size="full").yield_chunks())
    assert len(chunks) == 1
    assert chunks[0]["window"] == Window(0, 0, 10, 8)
    assert np.array_equal(chunks[0]["data"], original)
    assert len(list(reader_cls(str(path), chunk_size=-1).yield_chunks())) == 1


def test_buffer_and_transform(reader_cls, raster):
    path, original = raster
    chunks = list(reader_cls(str(path), chunk_size=4, buffer=2).yield_chunks())
    first = chunks[0]
    assert first["window"] == Window(0, 0, 4, 4)
    assert first["read_window"] == Window(0, 0, 6, 6)
    assert np.array_equal(first["data"], original[:, :6, :6])
    middle = next(
        c for c in chunks if c["window"].col_off == 4 and c["window"].row_off == 4
    )
    assert middle["read_window"] == Window(2, 2, 8, 6)
    assert np.array_equal(middle["data"], original[:, 2:8, 2:10])
    with rasterio.open(path) as src:
        assert middle["transform"] == src.window_transform(middle["read_window"])
        # Restore exactly the core extent after processing a halo.
        x = int(middle["window"].col_off - middle["read_window"].col_off)
        y = int(middle["window"].row_off - middle["read_window"].row_off)
        assert np.array_equal(
            middle["data"][:, y : y + 4, x : x + 4], original[:, 4:8, 4:8]
        )


def test_single_mode(reader_cls, raster):
    path, original = raster
    chunks = list(
        reader_cls(
            str(path), bands=(2,), band_mode="single", chunk_size="full"
        ).yield_chunks()
    )
    assert len(chunks) == 1
    assert chunks[0]["band_index"] == 2
    assert chunks[0]["context"].profile["count"] == 1
    assert np.array_equal(chunks[0]["data"], original[1])
    assert chunks[0]["mask"].shape == original[1].shape


def test_metadata_is_independent_from_source(reader_cls, raster):
    path, _ = raster
    chunk = next(reader_cls(str(path), chunk_size="full").yield_chunks())
    context = chunk["context"]
    context.profile["count"] = 1
    context.metadata["processed"] = True
    assert context.source_profile["count"] == 2


@pytest.mark.parametrize("size", [0, -2, "wrong", (3, 0), True])
def test_bad_size(reader_cls, size):
    with pytest.raises(ValueError):
        reader_cls("dummy.tif", chunk_size=size)


def test_bad_buffer(reader_cls):
    with pytest.raises(ValueError):
        reader_cls("dummy.tif", buffer=-1)


def test_selected_region_full_and_buffer(reader_cls, raster):
    path, original = raster

    # Columns 2:6, rows 1:4 on the fixture's two-degree grid.
    region = Region(104, 112, 42, 48, srs="EPSG:4326")

    (chunk,) = list(
        reader_cls(str(path), region=region, chunk_size="full", buffer=1).yield_chunks()
    )
    assert chunk["window"] == Window(2, 1, 4, 3)
    assert chunk["read_window"] == Window(1, 0, 6, 5)
    assert np.array_equal(chunk["data"], original[:, :5, 1:7])
    assert chunk["context"].profile["width"] == 4
    assert chunk["context"].profile["height"] == 3
    with rasterio.open(path) as src:
        assert chunk["context"].profile["transform"] == src.window_transform(
            chunk["window"]
        )


def test_hook_chain_data_and_context(reader_cls, raster):
    path, original = raster
    processed = []
    for chunk in reader_cls(str(path), chunk_size=4).yield_chunks():
        # Two independent operations; downstream sees the previous result.
        chunk["data"] = chunk["data"] + 3
        chunk["data"] = chunk["data"] * 2
        processed.append(chunk)
    assert np.array_equal(processed[0]["data"], (original[:, :4, :4] + 3) * 2)
    assert all(chunk["context"] is processed[0]["context"] for chunk in processed)


@pytest.fixture
def raster_file(tmp_path):
    path = tmp_path / "multi.tif"
    data = np.stack(
        [
            np.arange(35, dtype="float32").reshape(5, 7) + 10 * band
            for band in range(1, 4)
        ]
    )
    data[0, 0, 0] = -9999
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=5,
        width=7,
        count=3,
        dtype="float32",
        crs="EPSG:4326",
        transform=TRANSFORM,
        nodata=-9999,
    ) as dst:
        dst.write(data)
    return path, data


def _reassemble(chunks, shape=(5, 7), bands=(1, 2, 3)):
    out = np.full((len(bands), *shape), np.nan, dtype="float32")
    for chunk in chunks:
        w = chunk["window"]
        r, c = int(w.row_off), int(w.col_off)
        h, width = int(w.height), int(w.width)
        if "band_indices" in chunk:
            for pos, band in enumerate(chunk["band_indices"]):
                out[bands.index(band), r : r + h, c : c + width] = chunk["data"][pos]
        else:
            band = chunk["band_index"]
            out[bands.index(band), r : r + h, c : c + width] = chunk["data"]
    return out


@pytest.mark.parametrize("mode", ["single", "stack"])
def test_windowed_multiband_roundtrip(raster_file, mode):
    path, expected = raster_file
    chunks = list(RasterReader(str(path), chunk_size=3, band_mode=mode).yield_chunks())
    assert chunks
    np.testing.assert_array_equal(_reassemble(chunks), expected)
    for chunk in chunks:
        w = chunk["window"]
        assert w.width <= 3 and w.height <= 3
        assert chunk["crs"].to_epsg() == 4326
        assert chunk["transform"] == rasterio.windows.transform(w, TRANSFORM)
        if mode == "stack":
            assert chunk["data"].ndim == 3
            assert chunk["data"].shape[0] == len(chunk["band_indices"])
            assert chunk["data"].shape[1:] == (int(w.height), int(w.width))
        else:
            assert chunk["data"].ndim == 2
            assert chunk["band_index"] in (1, 2, 3)


def test_selected_bands_keep_original_numbers(raster_file):
    path, data = raster_file
    chunks = list(
        RasterReader(
            str(path), chunk_size=4, band_mode="stack", bands=[3, 1]
        ).yield_chunks()
    )
    assert chunks
    assert all(tuple(c["band_indices"]) == (3, 1) for c in chunks)
    np.testing.assert_array_equal(
        _reassemble(chunks, bands=(3, 1)),
        data[[2, 0]],
    )


def test_mask_and_nodata(raster_file):
    path, _ = raster_file
    chunks = list(
        RasterReader(
            str(path),
            chunk_size=3,
            band_mode="stack",
            bands=[1],
            include_mask=True,
        ).yield_chunks()
    )
    first = chunks[0]
    assert first["mask"].shape == first["data"].shape
    assert first["mask"][0, 0, 0] == 0
    assert first["data"][0, 0, 0] == -9999
    assert first["nodata"][0] == -9999


def test_region_cropping(raster_file):
    path, _ = raster_file
    # Exact pixel-aligned bounds: columns 2:5, rows 1:4.

    region = Region(-123.98, -123.95, 41.96, 41.99)
    xcount, ycount, dst_gt = region.geo_transform(
        x_inc=0.01,
        y_inc=0.01,
        node="grid",
    )
    chunks = list(
        RasterReader(
            str(path),
            region=region,
            chunk_size=2,
            band_mode="stack",
        ).yield_chunks()
    )
    assert chunks
    assert all(c["window"].col_off >= 2 for c in chunks)
    assert all(c["window"].row_off >= 1 for c in chunks)
    assert all(c["window"].col_off + c["window"].width <= 5 for c in chunks)
    assert all(c["window"].row_off + c["window"].height <= 4 for c in chunks)


def test_nonoverlapping_region_yields_nothing(raster_file):
    path, _ = raster_file
    reader = RasterReader(str(path), region=[0, 1, 0, 1], band_mode="stack")
    assert list(reader.yield_chunks()) == []


def test_reader_registry_resolves_explicit_inline_profile(raster_file):
    path, _ = raster_file
    ReaderRegistry.load_all()
    profile = {
        "name": "test-inline-raster",
        "data_type": "raster",
        "reader": {
            "name": "rasterio",
            "args": {"band_mode": "stack", "bands": [2]},
        },
    }
    entry = {"dst_fn": str(path), "data_type": "raster", "profile": profile}
    reader = ReaderRegistry.get_reader_from_entry(entry)
    assert isinstance(reader, RasterReader)
    chunk = next(reader.yield_chunks())
    assert tuple(chunk["band_indices"]) == (2,)
    assert entry["profile"] == profile


def test_registered_profile_resolution(raster_file):
    path, _ = raster_file
    ProfileRegistry.load_all()
    ReaderRegistry.load_all()
    profile = ProfileRegistry.resolve("rasterio")
    assert profile is not None, "The rasterio.yaml profile must be installed"
    assert profile["reader"]["name"] == "rasterio"
    reader = ReaderRegistry.get_reader_from_entry(
        {
            "dst_fn": str(path),
            "data_type": "raster",
            "profile": "rasterio",
        }
    )
    assert isinstance(reader, RasterReader)


def test_datatype_default_profile_resolution(raster_file, monkeypatch):
    path, _ = raster_file
    ReaderRegistry.load_all()
    # Isolate this test from the installed raster data-type YAML defaults.
    profile = {"reader": {"name": "rasterio", "args": {"band_mode": "stack"}}}
    monkeypatch.setattr(
        DataTypeRegistry,
        "get_default_profile",
        classmethod(lambda cls, name: profile if name == "raster" else None),
    )
    reader = ReaderRegistry.get_reader_from_entry(
        {
            "dst_fn": str(path),
            "data_type": "raster",
        }
    )
    assert isinstance(reader, RasterReader)
    assert next(reader.yield_chunks())["data"].ndim == 3


def test_reader_declares_raster_stream():
    assert RasterReader.meta_produces == "raster-stream"


def test_region_cropping_aligned(raster_file):
    path, _ = raster_file

    region = Region(-123.98, -123.95, 41.96, 41.99)

    chunks = list(
        RasterReader(
            str(path),
            region=region,
            chunk_size=2,
            band_mode="stack",
        ).yield_chunks()
    )

    windows = [chunk["window"] for chunk in chunks]

    assert min(w.col_off for w in windows) == 2
    assert min(w.row_off for w in windows) == 1
    assert max(w.col_off + w.width for w in windows) == 5
    assert max(w.row_off + w.height for w in windows) == 4

    first = min(
        chunks,
        key=lambda c: (
            c["window"].row_off,
            c["window"].col_off,
        ),
    )

    x, y = first["transform"] * (0.5, 0.5)

    assert x == pytest.approx(-123.975)
    assert y == pytest.approx(41.985)


def test_region_cropping_fractional(raster_file):
    path, _ = raster_file

    region = Region(-123.985, -123.955, 41.955, 41.985)

    chunks = list(
        RasterReader(
            str(path),
            region=region,
            chunk_size=2,
            band_mode="stack",
        ).yield_chunks()
    )

    windows = [chunk["window"] for chunk in chunks]

    assert min(w.col_off for w in windows) == 1
    assert min(w.row_off for w in windows) == 1
    assert max(w.col_off + w.width for w in windows) == 5
    assert max(w.row_off + w.height for w in windows) == 5


# CRS resolution and spatial integration.


@pytest.fixture
def projected_raster(tmp_path):
    """A metre-based grid with deliberately unambiguous crop boundaries."""
    path = tmp_path / "projected.tif"
    data = np.arange(80, dtype="float32").reshape(1, 8, 10)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=10,
        height=8,
        count=1,
        dtype="float32",
        crs="EPSG:3857",
        transform=from_origin(1000, 2000, 100, 100),
    ) as dst:
        dst.write(data)
    return path, data


def test_native_srs_matches_context(projected_raster):
    path, _ = projected_raster
    reader = RasterReader(str(path), chunk_size="full")
    (chunk,) = list(reader.yield_chunks())
    context = chunk["context"]
    expected = CRS.from_epsg(3857)
    assert CRS.from_user_input(reader.get_srs()) == expected
    assert CRS.from_user_input(context.metadata["src_srs"]) == expected
    assert chunk["crs"] == expected
    assert context.source_profile["crs"] == expected
    assert context.profile["crs"] == expected


@pytest.mark.parametrize(
    "explicit,legacy,expected",
    [
        ("EPSG:26911", None, 26911),
        (None, "EPSG:26911", 26911),
        ("EPSG:26911", "EPSG:32611", 26911),
    ],
)
def test_srs_override_precedence(projected_raster, explicit, legacy, expected):
    path, original = projected_raster
    region = Region(1200, 1600, 1600, 1900, srs=f"EPSG:{expected}")
    reader = RasterReader(str(path), src_srs=explicit, region=region, chunk_size="full")
    if legacy is not None:
        reader.srs = legacy

    (chunk,) = list(reader.yield_chunks())
    context = chunk["context"]
    crs = CRS.from_epsg(expected)
    assert reader.get_srs() == (explicit or legacy)
    assert context.metadata["src_srs"] == (explicit or legacy)
    assert chunk["crs"] == crs
    assert context.profile["crs"] == crs
    assert context.source_profile["crs"] == CRS.from_epsg(3857)
    assert chunk["window"] == Window(2, 1, 4, 3)
    np.testing.assert_array_equal(chunk["data"], original[:, 1:4, 2:6])
    with rasterio.open(path) as src:
        assert chunk["transform"] == src.window_transform(chunk["window"])
        assert context.profile["transform"] == chunk["transform"]
        assert src.crs == CRS.from_epsg(3857)


@pytest.mark.parametrize("region_srs", [None, "EPSG:4326"])
def test_geographic_region_crops_projected_raster(projected_raster, region_srs):
    from pyproj import Transformer

    path, original = projected_raster
    inverse = Transformer.from_crs(3857, 4326, always_xy=True)
    # Use bounds inside the desired edge pixels, avoiding numerical ambiguity
    # at exact pixel boundaries during the CRS round trip.
    west, south = inverse.transform(1225, 1625)
    east, north = inverse.transform(1575, 1875)
    region = Region(west, east, south, north, srs=region_srs)
    original_bounds = tuple(region)

    (chunk,) = list(
        RasterReader(str(path), region=region, chunk_size="full").yield_chunks()
    )
    assert chunk["window"] == Window(2, 1, 4, 3)
    np.testing.assert_array_equal(chunk["data"], original[:, 1:4, 2:6])
    assert tuple(region) == original_bounds
    assert region.srs == region_srs


@pytest.fixture
def unreferenced_raster(tmp_path):
    path = tmp_path / "unknown.tif"
    data = np.arange(80, dtype="float32").reshape(1, 8, 10)
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        width=10,
        height=8,
        count=1,
        dtype="float32",
        transform=from_origin(1000, 2000, 100, 100),
    ) as dst:
        dst.write(data)
    return path, data


@pytest.mark.parametrize("with_region", [False, True])
def test_missing_crs_is_not_assumed_wgs84(unreferenced_raster, with_region, caplog):
    path, original = unreferenced_raster
    region = Region(1200, 1600, 1600, 1900, srs="EPSG:3857") if with_region else None
    reader = RasterReader(str(path), region=region, chunk_size="full")
    assert reader.get_srs() is None
    with caplog.at_level("WARNING", logger="fetchez.streams.readers.raster"):
        (chunk,) = list(reader.yield_chunks())
    assert chunk["crs"] is None
    assert chunk["context"].metadata["src_srs"] is None
    assert chunk["context"].source_profile["crs"] is None
    assert chunk["context"].profile["crs"] is None
    assert chunk["window"] == Window(0, 0, 10, 8)
    np.testing.assert_array_equal(chunk["data"], original)
    assert (
        "Cannot spatially subset raster without a CRS" in caplog.text
    ) == with_region


@pytest.mark.parametrize("legacy", [False, True])
def test_assigned_crs_enables_crop(unreferenced_raster, legacy):
    path, original = unreferenced_raster
    reader = RasterReader(
        str(path),
        region=Region(1200, 1600, 1600, 1900, srs="EPSG:3857"),
        src_srs=None if legacy else "EPSG:3857",
        chunk_size="full",
    )
    if legacy:
        reader.srs = "EPSG:3857"
    (chunk,) = list(reader.yield_chunks())
    assert chunk["window"] == Window(2, 1, 4, 3)
    np.testing.assert_array_equal(chunk["data"], original[:, 1:4, 2:6])
    assert chunk["crs"] == CRS.from_epsg(3857)
    assert chunk["context"].profile["crs"] == CRS.from_epsg(3857)
    assert chunk["context"].source_profile["crs"] is None


@pytest.mark.parametrize(
    "srs,output_srs",
    [("EPSG:26911+5703", "EPSG:26911+5703"), ("EPSG:26911+mllw", "EPSG:26911")],
)
def test_vertical_override_preserves_full_srs(projected_raster, srs, output_srs):
    path, original = projected_raster
    reader = RasterReader(
        str(path),
        src_srs=srs,
        region=Region(1200, 1600, 1600, 1900, srs=srs),
        chunk_size="full",
    )
    (chunk,) = list(reader.yield_chunks())
    context = chunk["context"]
    assert reader.get_srs() == srs
    assert context.metadata["src_srs"] == srs
    assert chunk["crs"] == CRS.from_epsg(26911)
    assert context.profile["crs"] == CRS.from_user_input(output_srs)
    assert context.source_profile["crs"] == CRS.from_epsg(3857)
    assert chunk["window"] == Window(2, 1, 4, 3)
    np.testing.assert_array_equal(chunk["data"], original[:, 1:4, 2:6])


def test_native_compound_crs_preserved(projected_raster):
    from pyproj import CRS as PyprojCRS

    path, original = projected_raster
    compound = CRS.from_user_input("EPSG:26911+5703")
    with rasterio.open(path, "r+") as dst:
        dst.crs = compound
    with rasterio.open(path) as src:
        native = src.crs
    assert PyprojCRS.from_wkt(native.to_wkt()).is_compound
    reader = RasterReader(
        str(path),
        region=Region(1200, 1600, 1600, 1900, srs="EPSG:26911"),
        chunk_size="full",
    )
    (chunk,) = list(reader.yield_chunks())
    context = chunk["context"]
    assert CRS.from_user_input(reader.get_srs()) == native
    assert CRS.from_user_input(context.metadata["src_srs"]) == native
    assert context.source_profile["crs"] == native
    assert context.profile["crs"] == native
    assert chunk["crs"] == CRS.from_epsg(26911)
    assert chunk["window"] == Window(2, 1, 4, 3)
    np.testing.assert_array_equal(chunk["data"], original[:, 1:4, 2:6])


@pytest.mark.parametrize("legacy", [False, True])
def test_invalid_srs_override_raises(projected_raster, legacy):
    path, _ = projected_raster
    reader = RasterReader(str(path), src_srs=None if legacy else "not-a-crs")
    if legacy:
        reader.srs = "not-a-crs"
    with pytest.raises(ValueError, match="Invalid horizontal CRS"):
        list(reader.yield_chunks())


def test_get_srs_propagates_open_error(tmp_path):
    reader = RasterReader(str(tmp_path / "missing.tif"))
    with pytest.raises(RasterioIOError):
        reader.get_srs()


def test_caller_owned_dataset_is_not_reopened_or_closed(projected_raster, monkeypatch):
    path, original = projected_raster
    reader = RasterReader(str(path), chunk_size="full")
    with rasterio.open(path) as src:

        def unexpected_open(*args, **kwargs):
            pytest.fail("Caller-owned dataset must not be reopened")

        monkeypatch.setattr(rasterio, "open", unexpected_open)
        assert CRS.from_user_input(reader.get_srs(src)) == CRS.from_epsg(3857)
        (chunk,) = list(reader._process_rio_dataset(src))
        assert not src.closed
        np.testing.assert_array_equal(chunk["data"], original)
