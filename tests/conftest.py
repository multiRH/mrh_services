"""Shared fixtures: a valid project and a helper that writes manifests to a temporary folder."""

from pathlib import Path

import pytest
import yaml

from mrh_services.projects.manifest import Project

REPO_PROJECTS = Path(__file__).resolve().parents[1] / "projects"


@pytest.fixture
def project() -> Project:
    return Project(id="aq", title="Air quality", measurements={"TEM": "tem", "CO2": "co2"})


@pytest.fixture
def write_manifest(tmp_path):
    """write_manifest(folder, data) -> path of the written projects/<folder>/project.yaml."""

    def write(folder: str, data: dict | str) -> Path:
        path = tmp_path / "projects" / folder / "project.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data if isinstance(data, str) else yaml.safe_dump(data), encoding="utf-8")
        return path

    return write
