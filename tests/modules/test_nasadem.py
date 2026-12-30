# tests/modules/test_nasadem.py
import pytest
import requests
import logging
from fetchez.modules.nasadem import NASADEM, HEADERS
from fetchez.spatial import Region

logger = logging.getLogger(__name__)

# A sample region (Colorado)
SAMPLE_REGION = Region(-105.5, -104.5, 39.5, 40.5)


@pytest.mark.health
def test_nasadem_url_generation():
    """Verify the module generates the correct filenames/URLs based on region."""

    mod = NASADEM(src_region=SAMPLE_REGION)
    mod.run()

    assert len(mod.results) > 0

    first_result = mod.results[0]

    assert "opentopography.s3.sdsc.edu" in first_result["url"]
    assert first_result["data_type"] == "gtif"
    assert "NASADEM_HGT_" in first_result["dst_fn"]
    assert ".tif" in first_result["dst_fn"]


@pytest.mark.health
def test_nasadem_server_alive(tmp_path):
    """Verify a discovered NASADEM resource is accessible."""

    mod = NASADEM(
        src_region=SAMPLE_REGION,
        outdir=str(tmp_path),
        use_cache=False,
    )
    mod.run()

    assert mod.results, "NASADEM discovery returned no results."

    target_url = mod.results[0]["url"]

    headers = HEADERS.copy()
    headers["Range"] = "bytes=0-0"

    with requests.get(
        target_url,
        timeout=10,
        allow_redirects=True,
        headers=headers,
        stream=True,
    ) as response:
        assert response.status_code in (200, 206), (
            f"Remote URL returned HTTP {response.status_code}: {target_url}"
        )
