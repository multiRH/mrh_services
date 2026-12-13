"""Tests of project manifest loading and validation."""

import pytest

from mrh_services.projects.manifest import ManifestError, Project, Quantity, load_project, load_projects

from .conftest import REPO_PROJECTS

VALID = {"id": "aq", "title": "Air quality", "measurements": {"CO2": "co2"}}


def test_repo_manifests_are_valid():
    projects = load_projects(REPO_PROJECTS)
    assert "aq" in projects
    co2 = projects["aq"].measurements["CO2"]
    assert (co2.column, co2.unit, co2.min, co2.max) == ("co2", "ppm", 0, None)
    assert projects["aq"].measurements["HUM"].max == 100


def test_measurement_shorthand_and_lookup():
    project = Project.model_validate({**VALID, "measurements": {"CO2": "co2", "HUM": {"column": "hum", "max": 100}}})
    assert project.measurements["CO2"] == Quantity(column="co2")
    assert project.columns == ["co2", "hum"]
    assert project.key("hum") == "HUM" and project.key("HUM") == "HUM"
    assert project.column("CO2") == "co2"
    assert project.find("nope") is None
    with pytest.raises(KeyError, match="no measurement 'nope'"):
        project.key("nope")


def test_defaults(write_manifest):
    project = load_project(write_manifest("aq", VALID))
    assert project.timestamp == "ts"
    assert project.compress_after_days == 30
    assert project.retention_days is None


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"id": "AQ"}, "pattern"),
        ({"id": "public"}, "reserved"),
        ({"id": "pg_x"}, "reserved"),
        ({"measurements": {}}, "at least one"),
        ({"measurements": {"CO2": "CO2"}}, "lower-case"),
        ({"measurements": {"CO2": "time"}}, "reserved"),
        ({"measurements": {"a": "x", "b": "x"}}, "used twice"),
        ({"measurements": {"ts": "x"}}, "timestamp key"),
        ({"measurements": {"k" * 65: "x"}}, "1-64"),
        ({"measurements": {f"k{i}": f"c{i}" for i in range(51)}}, "at most"),
        ({"measurements": {"HUM": {"column": "hum", "min": 100, "max": 0}}}, "greater than max"),
        ({"measurements": {"HUM": {"column": "hum", "units": "%"}}}, "Extra inputs"),
        ({"compress_after_days": 0}, "greater than"),
        ({"unknown": 1}, "Extra inputs"),
    ],
)
def test_invalid_manifests(change, message):
    with pytest.raises(ValueError, match=message):
        Project.model_validate({**VALID, **change})


def test_id_must_match_folder(write_manifest):
    with pytest.raises(ManifestError, match="folder name"):
        load_project(write_manifest("other", VALID))


def test_invalid_yaml(write_manifest):
    with pytest.raises(ManifestError):
        load_project(write_manifest("aq", "id: [unclosed"))


def test_top_level_must_be_mapping(write_manifest):
    with pytest.raises(ManifestError, match="mapping"):
        load_project(write_manifest("aq", "- a list"))


def test_validation_error_names_the_file(write_manifest):
    path = write_manifest("aq", {**VALID, "id": "AQ"})
    with pytest.raises(ManifestError, match=str(path).replace("\\", "\\\\")):
        load_project(path)


def test_missing_folder(tmp_path):
    with pytest.raises(ManifestError, match="not found"):
        load_projects(tmp_path / "nope")


def test_empty_folder(tmp_path):
    with pytest.raises(ManifestError, match="no"):
        load_projects(tmp_path)


def test_loads_several_projects(write_manifest):
    write_manifest("aq", VALID)
    path = write_manifest("noise", {**VALID, "id": "noise", "title": "Noise"})
    assert set(load_projects(path.parents[1])) == {"aq", "noise"}
