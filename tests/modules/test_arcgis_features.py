"""Exercise ArcGIS acquisition through the native Fetchez recipe CLI."""

from contextlib import nullcontext
import json
from types import SimpleNamespace

from click.testing import CliRunner
import pytest
import yaml

from fetchez.cli import cli
from fetchez.core import Fetch


LAYER = "https://arcgis.example.org/arcgis/rest/services/Rivers/MapServer/3/query"


@pytest.fixture
def run_recipe(tmp_path):
    recipe = tmp_path / "arcgis.yaml"
    recipe.write_text(
        yaml.safe_dump(
            {
                "project": {"name": "arcgis_test"},
                "region": "-71/-70/42/43",
                "modules": [
                    {
                        "module": "arcgis_features",
                        "args": {"url": LAYER, "batch_size": 2},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    cache = tmp_path / "cache"

    def run(*flags):
        return CliRunner().invoke(
            cli,
            [
                "run",
                str(recipe),
                "--outdir",
                str(tmp_path / "run"),
                "--shared-cache",
                str(cache),
                *flags,
            ],
        )

    return run, cache


@pytest.fixture
def stub_arcgis(monkeypatch):
    def install(response):
        def fetch_req(self, *, params, **kwargs):
            assert self.url == LAYER
            return nullcontext(SimpleNamespace(json=lambda: response(params)))

        monkeypatch.setattr(Fetch, "fetch_req", fetch_req)

    return install


def feature(key):
    return {
        "type": "Feature",
        "properties": {"OBJECTID": key, "name": "River"},
        "geometry": {"type": "Point", "coordinates": [-70.5, 42.5]},
    }


def test_arcgis_recipe_and_cache(run_recipe, stub_arcgis):
    run, cache = run_recipe
    calls = []

    def response(params):
        if params.get("returnIdsOnly") == "true":
            assert params["geometry"] == "-71.0,42.0,-70.0,43.0"
            calls.append("inventory")
            return {"objectIdFieldName": "OBJECTID", "objectIds": [9, 4, 7]}
        ids = [int(key) for key in params["objectIds"].split(",")]
        calls.append(ids)
        return {
            "type": "FeatureCollection",
            "features": [feature(key) for key in reversed(ids)],
        }

    stub_arcgis(response)
    result = run("--no-resume")
    assert result.exit_code == 0, result.output
    (path,) = cache.rglob("*.geojson")
    source = json.loads(path.read_text(encoding="utf-8"))
    assert source["features"] == [feature(4), feature(7), feature(9)]
    assert source["fetchez"]["feature_count"] == 3
    assert calls == ["inventory", [4, 7], [9]]

    result = run("--no-resume")
    assert result.exit_code == 0, result.output
    assert calls == ["inventory", [4, 7], [9]]

    result = run("--refresh", "--no-resume")
    assert result.exit_code == 0, result.output
    assert calls == ["inventory", [4, 7], [9]]

    source["features"][0]["properties"]["name"] = "Changed"
    path.write_text(json.dumps(source), encoding="utf-8")
    result = run("--no-resume")
    assert result.exit_code == 1, result.output
    assert "Invalid ArcGIS cache entry" in result.output

    result = run("--refresh", "--no-resume")
    assert result.exit_code == 1, result.output
    assert "--overwrite" in result.output
    assert calls == ["inventory", [4, 7], [9]]

    result = run("--overwrite", "--no-resume")
    assert result.exit_code == 0, result.output
    assert calls == ["inventory", [4, 7], [9]] * 2
    restored = json.loads(path.read_text(encoding="utf-8"))
    assert restored["features"] == [feature(4), feature(7), feature(9)]


def test_arcgis_empty_layer_publishes_empty_collection(run_recipe, stub_arcgis):
    run, cache = run_recipe

    def empty_inventory(params):
        assert params["returnIdsOnly"] == "true"
        return {"objectIdFieldName": "OBJECTID", "objectIds": None}

    stub_arcgis(empty_inventory)
    result = run()
    assert result.exit_code == 0, result.output
    (path,) = cache.rglob("*.geojson")
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["features"] == []
    assert data["fetchez"]["feature_count"] == 0


@pytest.mark.parametrize(
    "returned_ids", [[4], [4, 4], [4, 9]], ids=["missing", "duplicate", "unexpected"]
)
def test_arcgis_rejects_incomplete_batch(run_recipe, stub_arcgis, returned_ids):
    run, cache = run_recipe

    def response(params):
        if params.get("returnIdsOnly") == "true":
            return {"objectIdFieldName": "OBJECTID", "objectIds": [4, 7]}
        return {
            "type": "FeatureCollection",
            "features": [feature(key) for key in returned_ids],
        }

    stub_arcgis(response)
    result = run()
    assert result.exit_code == 1, result.output
    assert "does not match the requested object IDs" in result.output
    assert not list(cache.rglob("*.geojson"))


def test_failed_overwrite_preserves_previous_collection(run_recipe, stub_arcgis):
    run, cache = run_recipe
    valid = True

    def response(params):
        if params.get("returnIdsOnly") == "true":
            return {"objectIdFieldName": "OBJECTID", "objectIds": [4]}
        return {"type": "FeatureCollection", "features": [feature(4)] if valid else []}

    stub_arcgis(response)
    result = run()
    assert result.exit_code == 0, result.output
    (path,) = cache.rglob("*.geojson")
    before = path.read_bytes()
    valid = False
    result = run("--overwrite", "--no-resume")
    assert result.exit_code != 0, result.output
    assert path.read_bytes() == before


def test_arcgis_request_identity(tmp_path):
    from fetchez.entry import dataset_id, entry_id, source_id
    from fetchez.modules.arcgis_features import ArcGISFeatures
    from fetchez.spatial import Region

    def discover(bounds, where="1=1"):
        module = ArcGISFeatures(
            url=LAYER,
            where=where,
            src_region=Region(*bounds),
            outdir=tmp_path,
            use_cache=False,
        )
        module.run()
        return module.results[0]

    first = discover((-71, -70, 42, 43))
    same = discover((-71, -70, 42, 43))
    other_region = discover((-70, -69, 42, 43))
    other_where = discover((-71, -70, 42, 43), "OBJECTID > 10")
    assert entry_id(first) == entry_id(same)
    assert dataset_id(first) == dataset_id(same)
    for other in (other_region, other_where):
        assert source_id(first) == source_id(other)
        assert dataset_id(first) != dataset_id(other)
        assert entry_id(first) != entry_id(other)
        assert first["dst_fn"] != other["dst_fn"]


@pytest.mark.parametrize(
    "bounds", [(170, -170, -10, 10), (170, 190, -10, 10), (-71, -70, 89, 91)]
)
def test_arcgis_rejects_invalid_envelope(bounds):
    from fetchez.modules.arcgis_features import ArcGISFeatures
    from fetchez.spatial import Region

    with pytest.raises(ValueError):
        ArcGISFeatures(url=LAYER, src_region=Region(*bounds))
