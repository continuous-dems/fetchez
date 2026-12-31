import json

from click.testing import CliRunner

from fetchez.cli import cli


def test_regions_grid_geographic_json_uses_historical_grid_node():
    result = CliRunner().invoke(
        cli,
        ["regions", "grid", "-R", "-119/-118/33/34", "-I", "1s", "-F", "json"],
    )

    assert result.exit_code == 0, result.output
    record = json.loads(result.output)[0]
    assert (record["columns"], record["rows"]) == (3600, 3600)
    assert record["cells"] == 12_960_000
    assert record["crs"] == "EPSG:4326"
    assert record["geotransform"] == [-119, 1 / 3600, 0, 34, 0, -1 / 3600]
    assert record["extent"] == "-119.0/-118.0/33.0/34.0@EPSG:4326"
    assert record["array_bytes"] == 51_840_000


def test_regions_grid_projected_pair_and_bands():
    result = CliRunner().invoke(
        cli,
        [
            "regions",
            "grid",
            "-R",
            "500000/500060/4100000/4100030@EPSG:32611",
            "-I",
            "10e/5e",
            "--dtype",
            "uint16",
            "--bands",
            "2",
            "--format",
            "json",
        ],
    )

    assert result.exit_code == 0, result.output
    record = json.loads(result.output)[0]
    assert (record["columns"], record["rows"]) == (6, 6)
    assert record["increment"] == [10, 5]
    assert record["crs"] == "EPSG:32611"
    assert record["geotransform"] == [500000, 10, 0, 4100030, 0, -5]
    assert record["array_bytes"] == 144


def test_regions_grid_converts_angular_increment_for_projected_crs():
    result = CliRunner().invoke(
        cli,
        [
            "regions",
            "grid",
            "-R",
            "500000/500500/3650000/3650500@EPSG:32611",
            "-I",
            "1s",
            "--format",
            "json",
        ],
    )

    assert result.exit_code == 0, result.output
    record = json.loads(result.output)[0]
    assert record["increment"][0] > 20
    assert record["increment"][1] > 20
    assert record["crs"] == "EPSG:32611"


def test_regions_grid_reports_nearest_node_effective_extent():
    result = CliRunner().invoke(
        cli,
        ["regions", "grid", "-R", "0/1.1/0/1.1", "-I", "1", "--format", "json"],
    )

    assert result.exit_code == 0, result.output
    record = json.loads(result.output)[0]
    assert (record["columns"], record["rows"]) == (1, 1)
    assert record["input_region"] == "0.0/1.1/0.0/1.1@EPSG:4326"
    assert record["effective_extent"]["xmin"] == 0
    assert record["effective_extent"]["xmax"] == 1
    assert abs(record["effective_extent"]["ymin"] - 0.1) < 1e-12
    assert record["effective_extent"]["ymax"] == 1.1


def test_regions_grid_batch_and_stdin_human_output():
    runner = CliRunner()
    inputs = "1/2/3/4\n5/6/7/8\n"
    json_result = runner.invoke(
        cli,
        ["regions", "grid", "-R", "-", "-I", "0.5", "-F", "json"],
        input=inputs,
    )
    assert json_result.exit_code == 0, json_result.output
    assert len(json.loads(json_result.output)) == 2

    result = runner.invoke(
        cli,
        ["regions", "grid", "-R", "-", "-I", "0.5"],
        input=inputs,
    )

    assert result.exit_code == 0, result.output
    assert result.output.count("Region:") == 2
    assert "Columns:      2" in result.output
    assert "Rows:         2" in result.output
    assert "Cells:        4" in result.output
    assert "Array size:   16 B" in result.output


def test_regions_grid_rejects_empty_grid_and_invalid_size_options():
    runner = CliRunner()
    zero_cells = runner.invoke(
        cli,
        ["regions", "grid", "-R", "0/0.1/0/0.1", "-I", "1", "--format", "json"],
    )
    invalid_bands = runner.invoke(
        cli,
        ["regions", "grid", "-R", "0/1/0/1", "-I", "0.1", "--bands", "0"],
    )

    assert zero_cells.exit_code != 0
    assert (
        "zero" in zero_cells.output.lower() or "positive" in zero_cells.output.lower()
    )
    assert invalid_bands.exit_code == 2
    assert "x>=1" in invalid_bands.output


def test_regions_grid_rejects_increment_outside_numeric_range():
    result = CliRunner().invoke(
        cli,
        ["regions", "grid", "-R", "0/1/0/1", "-I", "1e-320", "--format", "json"],
    )

    assert result.exit_code != 0
    assert "numeric grid range" in result.output
