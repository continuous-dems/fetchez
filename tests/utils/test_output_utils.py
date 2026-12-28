import os
import stat

import pytest
from fetchez.utils import output_name, atomic_output


def test_names(tmp_path):
    entry = {"dst_fn": str(tmp_path / "scene.tif")}
    assert output_name(entry, suffix="_crop") == tmp_path / "scene_crop.tif"
    assert output_name(entry, extension=".nc") == tmp_path / "scene_processed.nc"
    assert (
        output_name(entry, output_path=str(tmp_path / "results") + "/")
        == tmp_path / "results/scene_processed.tif"
    )
    assert (
        output_name(
            entry, output_path=str(tmp_path / "{stem}_{index}.tif"), total=2, index=1
        )
        == tmp_path / "scene_1.tif"
    )
    with pytest.raises(ValueError):
        output_name(entry, output_path=str(tmp_path / "shared.tif"), total=2)
    with pytest.raises(ValueError):
        output_name(entry, output_path="{invalid}.tif")


def test_atomic_success(tmp_path):
    target = tmp_path / "out.tif"
    with atomic_output(target) as tmp:
        assert tmp.parent == target.parent
        assert tmp.suffix == ".tif"
        tmp.write_bytes(b"new")
        assert not target.exists()
    assert target.read_bytes() == b"new"
    assert list(tmp_path.iterdir()) == [target]


def test_atomic_failure_preserves_previous(tmp_path):
    target = tmp_path / "out.tif"
    target.write_bytes(b"old")
    with pytest.raises(RuntimeError):
        with atomic_output(target) as tmp:
            tmp.write_bytes(b"new")
            raise RuntimeError("failed")
    assert target.read_bytes() == b"old"
    assert list(tmp_path.iterdir()) == [target]


def test_no_overwrite(tmp_path):
    target = tmp_path / "out.tif"
    target.write_bytes(b"old")
    with pytest.raises(FileExistsError):
        with atomic_output(target, overwrite=False):
            pass


@pytest.fixture
def umask():
    previous = os.umask(0o022)
    yield os.umask
    os.umask(previous)


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")
@pytest.mark.parametrize("mask, expected", [(0o022, 0o644), (0o002, 0o664)])
def test_atomic_new_output_uses_umask(tmp_path, umask, mask, expected):
    umask(mask)
    target = tmp_path / "out.tif"
    with atomic_output(target) as tmp:
        tmp.write_bytes(b"new")
    assert stat.S_IMODE(target.stat().st_mode) == expected


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions")
@pytest.mark.parametrize("mode", [0o600, 0o640, 0o664])
def test_atomic_replacement_keeps_permissions(tmp_path, umask, mode):
    target = tmp_path / "out.tif"
    target.write_bytes(b"old")
    target.chmod(mode)
    with atomic_output(target) as tmp:
        assert stat.S_IMODE(tmp.stat().st_mode) == 0o600
        tmp.write_bytes(b"new")
    assert target.read_bytes() == b"new"
    assert stat.S_IMODE(target.stat().st_mode) == mode
