"""Regression tests for source CRS resolution and stream metadata."""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from fetchez.hooks.stream_init import DataStream
from fetchez.registry import DataTypeRegistry, ProfileRegistry, ReaderRegistry
from fetchez.streams.readers.base import BaseReader


EXPLICIT = "EPSG:4326"
ENTRY = "EPSG:26911+5703"
PROFILE = "EPSG:26910"
NATIVE = "EPSG:26912"


def _mod():
    return SimpleNamespace(weight=1.0, uncertainty=0.0, region=None)


class RecordingReader(BaseReader):
    """Minimal reader exercising the common CRS contract."""

    name = "test-reader"
    meta_produces = "test-stream"

    def _get_native_srs(self):
        return NATIVE

    def _read_chunks(self):
        # Report the CRS actually used when consuming the stream.
        yield self.get_srs()


@pytest.fixture
def reader_factory(monkeypatch):
    """Isolate plugin discovery, but retain real registry resolution."""
    created = []

    def make_reader(*args, **kwargs):
        reader = RecordingReader(*args, **kwargs)
        created.append(reader)
        return reader

    make_reader.name = RecordingReader.name

    monkeypatch.setattr(ReaderRegistry, "load_all", lambda: None)
    monkeypatch.setattr(ProfileRegistry, "load_all", lambda: None)
    monkeypatch.setattr(
        ReaderRegistry,
        "get_class",
        lambda name: make_reader if name == RecordingReader.name else None,
    )
    monkeypatch.setattr(
        ReaderRegistry,
        "get_reader_for_dtype",
        lambda dtype: make_reader if dtype == "test-data" else None,
    )
    monkeypatch.setattr(
        ReaderRegistry,
        "get_reader_for_ext",
        lambda ext: make_reader if ext == "test" else None,
    )
    monkeypatch.setattr(
        DataTypeRegistry,
        "get_default_profile",
        lambda name: None,
    )
    monkeypatch.setattr(ProfileRegistry, "get_yaml", lambda name: None)
    return created


def _profile(src_srs=None):
    args = {"custom_option": "profile-value"}
    if src_srs is not None:
        args["src_srs"] = src_srs
    return {"reader": {"name": RecordingReader.name, "args": args}}


@pytest.mark.parametrize(
    "explicit, entry_srs, profile_srs, expected_supplied, expected_effective",
    [
        (EXPLICIT, ENTRY, PROFILE, EXPLICIT, EXPLICIT),
        (None, ENTRY, PROFILE, ENTRY, ENTRY),
        (None, None, PROFILE, PROFILE, PROFILE),
        (None, None, None, None, NATIVE),
    ],
    ids=["explicit-wins", "entry-wins", "profile-wins", "native-discovery"],
)
def test_src_srs_precedence(
    reader_factory,
    explicit,
    entry_srs,
    profile_srs,
    expected_supplied,
    expected_effective,
):
    profile = _profile(profile_srs)
    original_profile = deepcopy(profile)
    entry = {"dst_fn": "survey.test", "profile": profile}
    if entry_srs is not None:
        entry["src_srs"] = entry_srs

    entries = [(_mod(), entry)]
    hook = DataStream(src_srs=explicit, custom_option="hook-value")
    assert hook.run(entries) is entries

    assert len(reader_factory) == 1
    reader = reader_factory[0]
    assert reader.src_srs == expected_supplied
    assert reader.get_srs() == expected_effective
    assert entry["src_srs"] == expected_effective
    assert entry["stream_type"] == "test-stream"
    assert list(entry["stream"]) == [expected_effective]
    assert reader.kwargs["custom_option"] == "hook-value"
    assert "src_srs" not in reader.kwargs
    assert profile == original_profile


def test_src_srs_is_not_forwarded_as_arbitrary_metadata(reader_factory):
    entry = {
        "dst_fn": "survey.test",
        "src_srs": ENTRY,
        "unrelated_metadata": "not a reader option",
    }
    hook = DataStream()
    assert "src_srs" not in hook._reader_kwargs(_mod(), entry)
    hook.run([(_mod(), entry)])
    reader = reader_factory[0]
    assert reader.src_srs == ENTRY
    assert "unrelated_metadata" not in reader.kwargs
    assert list(entry["stream"]) == [ENTRY]


def test_legacy_entry_kwargs_cannot_override_explicit_src_srs(reader_factory):
    entry = {
        "dst_fn": "survey.test",
        "src_srs": ENTRY,
        "custom_option": "legacy-value",
    }
    hook = DataStream(src_srs=EXPLICIT, legacy_entry_kwargs=True)
    assert "src_srs" not in hook._reader_kwargs(_mod(), entry)
    hook.run([(_mod(), entry)])
    reader = reader_factory[0]
    assert reader.src_srs == EXPLICIT
    assert reader.kwargs["custom_option"] == "legacy-value"
    assert entry["src_srs"] == EXPLICIT
    assert list(entry["stream"]) == [EXPLICIT]


@pytest.mark.parametrize("data_type", ["test-data", None])
def test_registry_dtype_and_extension_fallback(reader_factory, data_type):
    entry = {"dst_fn": "survey.test", "src_srs": ENTRY}
    if data_type is not None:
        entry["data_type"] = data_type
    reader = ReaderRegistry.get_reader_from_entry(entry)
    assert reader.src_srs == ENTRY
    assert reader.get_srs() == ENTRY


def test_default_profile_src_srs(reader_factory, monkeypatch):
    monkeypatch.setattr(
        DataTypeRegistry,
        "get_default_profile",
        lambda name: _profile(PROFILE),
    )
    entry = {"dst_fn": "survey.test", "data_type": "test-data"}
    DataStream().run([(_mod(), entry)])
    assert reader_factory[0].src_srs == PROFILE
    assert entry["src_srs"] == PROFILE
    assert list(entry["stream"]) == [PROFILE]


@pytest.mark.parametrize("explicit, expected", [(None, PROFILE), (EXPLICIT, EXPLICIT)])
def test_legacy_registry_profile_precedence(
    reader_factory,
    monkeypatch,
    explicit,
    expected,
):
    profile = _profile(PROFILE)
    original = deepcopy(profile)
    monkeypatch.setattr(
        ProfileRegistry,
        "get_yaml",
        lambda name: profile if name == "test-profile" else None,
    )
    reader = ReaderRegistry.get_reader(
        "survey.test",
        "test-profile",
        src_srs=explicit,
    )
    assert reader.src_srs == expected
    assert reader.get_srs() == expected
    assert profile == original


def test_legacy_stream_type_preserves_entry_src_srs(reader_factory):
    entry = {"dst_fn": "survey.test", "src_srs": ENTRY}
    DataStream(stream_type="test-data").run([(_mod(), entry)])
    assert reader_factory[0].src_srs == ENTRY
    assert entry["src_srs"] == ENTRY
    assert list(entry["stream"]) == [ENTRY]


def test_explicit_src_srs_skips_native_discovery(monkeypatch):
    reader = RecordingReader("survey.test", src_srs=ENTRY)

    def unexpected_discovery():
        pytest.fail("Native CRS discovery should not run with a supplied CRS")

    monkeypatch.setattr(reader, "_get_native_srs", unexpected_discovery)
    assert reader.get_srs() == ENTRY


def test_base_reader_unknown_src_srs():
    assert BaseReader("unknown.test").get_srs() is None


@pytest.mark.parametrize(
    "entry_srs, expected",
    [
        (None, NATIVE + "+5703"),
        ("EPSG:26911", "EPSG:26911+5703"),
        (ENTRY, ENTRY),
    ],
    ids=["native-horizontal", "entry-horizontal", "existing-compound"],
)
def test_stream_init_vertical_supplementation(reader_factory, entry_srs, expected):
    """Pin current hook-level vert_srs behavior pending its own refactor."""
    entry = {"dst_fn": "survey.test"}
    if entry_srs is not None:
        entry["src_srs"] = entry_srs
    DataStream(vert_srs=5703).run([(_mod(), entry)])
    assert entry["src_srs"] == expected
    assert "stream" in entry
