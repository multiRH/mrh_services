"""Tests of the manifest's forecaster section and the CI smoke project."""

from pathlib import Path

import pytest
import yaml

from mrh_services.projects.manifest import Project, load_project

BASE = {"id": "aq", "title": "Air quality", "measurements": {"CO2": "co2", "TEM": "tem"}}
SPEC = {"targets": ["co2"]}


def project(**forecaster):
    return Project.model_validate({**BASE, "forecaster": {**SPEC, **forecaster}})


def test_defaults_and_helpers():
    p = project()
    assert p.forecaster.alias == "champion"
    assert p.forecaster.image is None
    assert p.forecaster.model_input == "frame"
    assert p.forecaster.window is None  # from the model's forecaster_spec
    assert p.forecast_targets == ["co2"]
    assert p.model_name("co2", "UTEC") == "aq-co2-UTEC"


def test_targets_and_inputs_by_payload_key():
    p = project(targets=["CO2"], inputs=["TEM", "co2"], model="{station}-model")
    assert p.forecast_targets == ["co2"]
    assert p.model_name("co2", "PGB") == "PGB-model"


def test_records_input():
    p = project(model_input="records", output_field="co2_ppm")
    assert p.forecaster.output_field == "co2_ppm"


def test_project_without_forecaster():
    p = Project.model_validate(BASE)
    assert p.forecast_targets == []
    with pytest.raises(ValueError, match="no forecaster"):
        p.model_name("co2", "PGB")


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"targets": ["nox"]}, "unknown measurements nox"),
        ({"inputs": ["co2", "hum"]}, "unknown measurements hum"),
        ({"targets": []}, "at least 1"),
        ({"model": "aq-{target}"}, "must contain {station}"),
        ({"model": "{station}-{version}"}, "only"),
        ({"image": "ghcr.io/multirh/x"}, "both image and tag"),
        ({"tag": "abc"}, "both image and tag"),
        ({"image": "Bad Image", "tag": "1"}, "pattern"),
        ({"alias": "has space"}, "pattern"),
        ({"window": 0}, "greater than"),
        ({"memory_mb": 64}, "greater than"),
        ({"model_input": "records"}, "needs output_field"),
        ({"model_input": "json"}, "records"),
    ],
)
def test_invalid_forecaster(change, message):
    with pytest.raises(ValueError, match=message):
        project(**change)


def test_ci_smoke_project_is_valid():
    path = Path(__file__).parent / "smoke" / "project.yaml"
    smoke = Project.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    assert smoke.id == "smoke"
    assert (smoke.forecaster.model_input, smoke.forecaster.output_field) == ("records", "co2_ppm")


def test_load_project_with_forecaster(write_manifest):
    loaded = load_project(write_manifest("aq", {**BASE, "forecaster": {**SPEC, "window": 36}}))
    assert loaded.forecaster.window == 36
