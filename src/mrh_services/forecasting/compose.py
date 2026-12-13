"""Generate `compose.projects.yaml`: one forecaster service per project with a `forecaster` section.

The file is committed and checked in pre-commit and CI (`mrh-services render-compose projects --check ...`), so
onboarding a project stays a reviewed change to `projects/` plus the regenerated file, never a manual edit.
"""

from typing import Any

import yaml

from mrh_services.forecasting.contract import FORECASTER_PORT
from mrh_services.projects.manifest import Project

GENERIC_IMAGE = "ghcr.io/multirh/mrh-services-forecaster:${PLATFORM_TAG:-local}"
HEADER = (
    "# Generated from projects/*/project.yaml by `mrh-services render-compose projects`: do not edit.\n"
    "# One forecaster per project (its own image, or the generic one); compose.yaml adds it via COMPOSE_FILE.\n"
)


def service_name(project: Project) -> str:
    return f"forecaster-{project.id}"


def forecaster_service(project: Project) -> dict[str, Any]:
    """The compose service of one project's forecaster."""
    spec = project.forecaster
    if spec is None:
        raise ValueError(f"project '{project.id}' has no forecaster")
    service: dict[str, Any] = {}
    if spec.image is None:
        service["build"] = {"context": ".", "target": "forecaster"}
        service["image"] = GENERIC_IMAGE
    else:
        service["image"] = f"{spec.image}:{spec.tag}"
    service.update(
        {
            "restart": "unless-stopped",
            "mem_limit": f"{spec.memory_mb}m",
            "logging": {"driver": "json-file", "options": {"max-size": "10m", "max-file": "3"}},
            "environment": {
                "FORECASTER_PROJECT": project.id,
                "MODEL_TEMPLATE": spec.model,
                "MODEL_ALIAS": spec.alias,
                "MODEL_INPUT": spec.model_input,
                "MODEL_OUTPUT_FIELD": spec.output_field or "",
                "MLFLOW_TRACKING_URI": "http://mlflow:5000",
            },
            "depends_on": {"mlflow": {"condition": "service_healthy"}},
            "healthcheck": {
                "test": [
                    "CMD",
                    "python",
                    "-c",
                    f"import urllib.request; urllib.request.urlopen('http://localhost:{FORECASTER_PORT}/health')",
                ],
                "interval": "15s",
                "start_period": "30s",
                "retries": 6,
            },
        }
    )
    return service


def render(projects: dict[str, Project]) -> str:
    """The full `compose.projects.yaml` text (deterministic, sorted by project id)."""
    services = {
        service_name(p): forecaster_service(p) for _, p in sorted(projects.items()) if p.forecaster is not None
    }
    return HEADER + yaml.safe_dump({"services": services}, sort_keys=False, width=120)
