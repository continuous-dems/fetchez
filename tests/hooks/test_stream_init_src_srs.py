"""stream-init passes the entry's source CRS to the reader."""

from types import SimpleNamespace

from fetchez.hooks.stream_init import DataStream


def _mod():
    return SimpleNamespace(weight=1.0, uncertainty=0.0, region=None)


def test_entry_src_srs_reaches_the_reader():
    hook = DataStream()
    kwargs = hook._reader_kwargs(_mod(), {"src_srs": "EPSG:26911+5703"})
    assert kwargs["src_srs"] == "EPSG:26911+5703"


def test_explicit_reader_src_srs_wins():
    hook = DataStream(src_srs="EPSG:4326")
    kwargs = hook._reader_kwargs(_mod(), {"src_srs": "EPSG:26911+5703"})
    assert kwargs["src_srs"] == "EPSG:4326"


def test_no_src_srs_is_added_when_the_entry_has_none():
    hook = DataStream()
    assert "src_srs" not in hook._reader_kwargs(_mod(), {"url": "x"})
