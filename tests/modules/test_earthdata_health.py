"""Opt-in NASA health checks using the IVERT positive-control region."""

import base64
import os
import time
from pathlib import Path

import pytest

from fetchez import core, spatial
from fetchez.modules import earthdata

pytestmark = pytest.mark.health


HARMONY_POLL_TIMEOUT = float(
    os.environ.get(
        "FETCHEZ_HARMONY_POLL_TIMEOUT",
        "1800",
    )
)


@pytest.fixture
def bounded_requests(monkeypatch):
    """Keep provider checks from using the production retry budget."""
    original = core.Fetch.fetch_req

    def fetch_req(self, *args, **kwargs):
        kwargs.update(tries=2, timeout=15, read_timeout=30)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(core.Fetch, "fetch_req", fetch_req)


@pytest.fixture
def earthdata_credentials(monkeypatch):
    user, password = core.get_userpass(
        "https://urs.earthdata.nasa.gov",
        env_user="EARTHDATA_USERNAME",
        env_pass="EARTHDATA_PASSWORD",
    )
    if not (user and password):
        pytest.skip("Earthdata credentials not configured (environment or .netrc)")
    # Avoid the interactive credential validator; actual requests still authenticate.
    encoded = base64.b64encode(f"{user}:{password}".encode()).decode()
    monkeypatch.setattr(core, "get_credentials", lambda **kw: encoded)


def make_module(tmp_path, *, subset=False):
    return earthdata.IceSat2(
        src_region=spatial.Region(-118.35, -118.25, 33.9, 34.0, srs="EPSG:4326"),
        outdir=tmp_path,
        version="007",
        subset=subset,
        use_cache=False,
        time_start=os.environ.get("FETCHEZ_EARTHDATA_HEALTH_START", "2026-06-23"),
        # time_start=os.environ.get("FETCHEZ_EARTHDATA_HEALTH_START", "2026-06-23"),
        time_end=os.environ.get("FETCHEZ_EARTHDATA_HEALTH_END", "2026-12-23"),
    )


def test_cmr_atl03_discovery(tmp_path, monkeypatch, bounded_requests):
    # CMR granule discovery itself is public; avoid interactive initialization.
    monkeypatch.setattr(core, "get_credentials", lambda **kw: None)
    mod = make_module(tmp_path)
    mod.run()
    assert not mod._discovery_failed
    assert mod.results, "Known positive-control CMR query returned no data links"
    assert any(Path(e["dst_fn"]).name.startswith("ATL03_") for e in mod.results)


def test_harmony_atl03_subset(
    tmp_path, monkeypatch, bounded_requests, earthdata_credentials
):
    h5py = pytest.importorskip("h5py")
    mod = make_module(tmp_path, subset=True)
    job = mod.harmony_make_request()
    assert job and job.get("jobID")
    mod.subset_job_id = job["jobID"]
    deadline = time.monotonic() + HARMONY_POLL_TIMEOUT
    original_ping = mod.harmony_ping_for_status

    def bounded_ping(*args, **kwargs):
        if time.monotonic() >= deadline:
            raise core.FetchCancelled(
                "Harmony health check exceeded its "
                f"{HARMONY_POLL_TIMEOUT:g}-second polling budget "
                f"(job ID: {mod.subset_job_id})"
            )

        return original_ping(*args, **kwargs)

    monkeypatch.setattr(mod, "harmony_ping_for_status", bounded_ping)
    mod.run()
    assert not mod._discovery_failed
    assert mod.results, "Harmony job completed without downloadable subsets"
    entry = mod.results[0]
    assert mod.fetch_entry(entry, retries=2, verbose=False) == 0
    path = Path(entry["dst_fn"])
    assert path.stat().st_size > 0
    with h5py.File(path, "r") as dataset:
        assert any(
            f"gt{number}{side}/" in dataset
            for number in range(1, 4)
            for side in ("l", "r")
        ), "Downloaded file does not look like an ATL03 subset"
