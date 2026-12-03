# tests/test_utils_extract.py

import multiprocessing
import time
import zipfile
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from unittest.mock import patch

import filelock
import pytest
from fetchez import utils


def _extract_worker(
    archive_path: str,
    output_dir: str,
) -> list[str]:
    return utils.p_f_extract(
        archive_path,
        outdir=output_dir,
    )


def test_p_f_extract_is_safe_with_multiple_processes(tmp_path):
    archive_path = tmp_path / "input.zip"
    output_dir = tmp_path / "output"
    output_dir.mkdir()

    expected = b"Transformez/Fetchez shared-cache test data\n" * 10000

    # Create a reasonably large member so extraction has some measurable work.
    source_file = tmp_path / "source.dat"
    source_file.write_bytes(expected)

    import zipfile

    with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.write(source_file, "resource.dat")

    ctx = multiprocessing.get_context("spawn")

    with ctx.Pool(processes=4) as pool:
        results = pool.starmap(
            _extract_worker,
            [(str(archive_path), str(output_dir)) for _ in range(4)],
        )

    output_path = output_dir / "resource.dat"

    assert output_path.exists()
    assert output_path.read_bytes() == expected

    for result in results:
        assert output_path in result

    # No temporary extraction artifacts should remain.
    assert not list(output_dir.glob("*.tmp"))
    assert not list(output_dir.glob(".*.tmp"))


def _report_lock_contention(acquire, blocked):
    with pytest.raises(filelock.Timeout), acquire(timeout=0):
        pass
    blocked.set()


@contextmanager
def _hold_lock_until_contended(process, lock, blocked):
    try:
        with lock:
            process.start()
            assert blocked.wait(timeout=30), "Child did not observe lock contention"
            yield

        process.join(timeout=30)
        assert process.exitcode == 0, "Child did not finish after lock release"
    finally:
        if process.is_alive():
            process.terminate()
            process.join(timeout=30)


def _lock_worker(lock_path, blocked):
    lock = filelock.FileLock(lock_path, timeout=30)
    _report_lock_contention(lock.acquire, blocked)

    with lock:
        pass


def test_filelock_blocks_across_processes(tmp_path):
    lock_path = tmp_path / "test.lock"

    ctx = multiprocessing.get_context("spawn")
    blocked = ctx.Event()
    lock = filelock.FileLock(str(lock_path))
    process = ctx.Process(target=_lock_worker, args=(str(lock_path), blocked))

    with _hold_lock_until_contended(process, lock, blocked):
        pass


def _extract_worker2(
    archive_path: str,
    output_dir: str,
    result_queue,
) -> None:
    started = time.monotonic()

    utils.p_f_extract(
        archive_path,
        outdir=output_dir,
    )

    result_queue.put(time.monotonic() - started)


def _extract_with_observed_lock(
    archive_path: str,
    output_dir: str,
    blocked,
) -> None:
    acquire = filelock.FileLock.acquire

    def observed_acquire(lock, *args, **kwargs):
        _report_lock_contention(partial(acquire, lock), blocked)
        return acquire(lock, *args, **kwargs)

    # Report contention only when the extractor attempts to acquire the lock.
    with patch.object(filelock.FileLock, "acquire", observed_acquire):
        utils.p_f_extract(archive_path, outdir=output_dir)


def test_p_f_extract_waits_for_existing_process_lock(tmp_path):
    archive_path = tmp_path / "input.zip"
    output_dir = tmp_path / "output"
    output_dir.mkdir()

    source_file = tmp_path / "resource.dat"
    source_file.write_bytes(b"shared-cache test")

    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.write(source_file, "resource.dat")

    lock_path = utils._extract_lock_path(
        archive_path,
        output_dir,
    )

    ctx = multiprocessing.get_context("spawn")
    blocked = ctx.Event()
    lock = filelock.FileLock(
        str(lock_path),
        timeout=10,
    )
    process = ctx.Process(
        target=_extract_with_observed_lock,
        args=(str(archive_path), str(output_dir), blocked),
    )
    output_path = output_dir / "resource.dat"

    with _hold_lock_until_contended(process, lock, blocked):
        assert not output_path.exists()

    assert output_path.read_bytes() == b"shared-cache test"


def test_p_f_extract_reuses_complete_existing_file(tmp_path):
    archive_path = tmp_path / "input.zip"
    output_dir = tmp_path / "output"
    output_dir.mkdir()

    source_file = tmp_path / "source.dat"
    source_file.write_bytes(b"original data")

    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.write(source_file, "resource.dat")

    _first = utils.p_f_extract(
        archive_path,
        outdir=output_dir,
    )

    output_path = output_dir / "resource.dat"
    first_mtime = output_path.stat().st_mtime_ns

    second = utils.p_f_extract(
        archive_path,
        outdir=output_dir,
    )

    assert second == [output_path]
    assert output_path.read_bytes() == b"original data"
    assert output_path.stat().st_mtime_ns == first_mtime


def _reader_worker(
    path: str,
    expected_values: tuple[bytes, bytes],
    stop_event,
    failures,
):
    path = Path(path)

    while not stop_event.is_set():
        if not path.exists():
            continue

        try:
            data = path.read_bytes()
        except OSError:
            continue

        if data and data not in expected_values:
            failures.append(
                f"Observed unexpected intermediate file of {len(data)} bytes"
            )
