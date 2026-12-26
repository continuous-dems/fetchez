import pytest

import fetchez.api as api
from fetchez.core import FetchCancelled, PipelineResult
from fetchez.modules import FetchModule


class BrokenModule(FetchModule):
    name = "api_test_broken"

    def __init__(self, src_region=None, hook=None, **kwargs):
        self.src_region = src_region
        self.results = []
        self.context = None

        self._hooks = list(hook or [])

    @property
    def hooks(self):
        return self._hooks

    @hooks.setter
    def hooks(self, value):
        self._hooks = value

    def run(self):
        raise RuntimeError("discovery unavailable")


def test_api_get_discovery_error_propagates_in_strict_mode():
    with pytest.raises(RuntimeError, match="discovery unavailable"):
        api.get(BrokenModule, ignore_failures=False)


def test_api_get_discovery_error_ignored_in_tolerant_mode():
    assert api.get(BrokenModule, ignore_failures=True) == []
    (result,) = api.get(BrokenModule, ignore_failures=True, return_result=True)
    assert isinstance(result, PipelineResult)
    assert result.entries == []


@pytest.mark.parametrize("ignore_failures", [False, True])
def test_api_get_cancellation_stops_subsequent_regions(ignore_failures):
    discovered = []

    class CancelledModule(BrokenModule):
        def run(self):
            discovered.append(list(self.src_region.to_list()[:4]))
            raise FetchCancelled("cancelled during discovery")

    regions = [[-120, -119, 33, 34], [-124, -123, 40, 41]]
    with pytest.raises(FetchCancelled, match="cancelled during discovery"):
        api.get(CancelledModule, region=regions, ignore_failures=ignore_failures)
    assert discovered == [regions[0]]


def test_api_get_tolerant_discovery_continues_to_next_region(tmp_path):
    regions = [[-120, -119, 33, 34], [-124, -123, 40, 41]]
    output = tmp_path / "recovered.txt"

    class RegionalModule(BrokenModule):
        def run(self):
            if self.src_region.to_list()[0] == regions[0][0]:
                raise RuntimeError("discovery unavailable")
            self.results = [
                {
                    "url": "https://example.invalid/recovered.txt",
                    "dst_fn": str(output),
                    "status": 0,
                }
            ]

        def fetch_entry(self, entry, **kwargs):
            output.touch()
            return 0

    results = api.get(
        RegionalModule, region=regions, ignore_failures=True, return_result=True
    )
    assert len(results) == 2
    assert results[0].entries == []
    assert len(results[1].entries) == 1
    assert output.exists()


def test_api_get_strict_acquisition_failure_raises(tmp_path):
    class FailedAcquisition(BrokenModule):
        def run(self):
            self.results = [
                {
                    "url": "https://example.invalid/broken.txt",
                    "dst_fn": str(tmp_path / "broken.txt"),
                    "status": 0,
                }
            ]

        def fetch_entry(self, entry, **kwargs):
            raise RuntimeError("acquisition unavailable")

    with pytest.raises(RuntimeError, match="acquisition unavailable"):
        api.get(FailedAcquisition)


def test_api_get_partial_acquisition_failure(tmp_path):
    good = tmp_path / "good.txt"
    bad = tmp_path / "bad.txt"
    # An old file must not cause the failed entry to appear successful.
    bad.touch()

    class PartialAcquisition(BrokenModule):
        def run(self):
            self.results = [
                {
                    "url": f"https://example.invalid/{path.name}",
                    "dst_fn": str(path),
                    "status": 0,
                }
                for path in (good, bad)
            ]

        def fetch_entry(self, entry, **kwargs):
            if entry["dst_fn"] == str(bad):
                raise RuntimeError("acquisition unavailable")
            good.touch()
            return 0

    assert api.get(PartialAcquisition, ignore_failures=True) == [str(good.resolve())]
    (result,) = api.get(PartialAcquisition, ignore_failures=True, return_result=True)
    entries = {entry["dst_fn"]: entry for _, entry in result.entries}
    assert entries[str(good)]["status"] == 0
    assert entries[str(bad)]["status"] == "failed"
    assert entries[str(bad)]["error"]["stage"] == "fetch"
