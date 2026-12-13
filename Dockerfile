# Two images from one Dockerfile, both run as non-root:
#   --target platform    ghcr.io/multirh/mrh-services             migrate | ingest | schedule
#   --target forecaster  ghcr.io/multirh/mrh-services-forecaster  generic MLflow model server (extra "forecaster");
#                        a project with its own packages builds FROM it and adds them.
FROM python:3.12-slim-bookworm AS build
COPY --from=ghcr.io/astral-sh/uv:0.13.3 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./

FROM build AS build-platform
# Dependencies first, so code changes do not reinstall them.
RUN uv sync --locked --no-default-groups --no-install-project
COPY src ./src
RUN uv sync --locked --no-default-groups --no-editable

FROM build AS build-forecaster
RUN uv sync --locked --no-default-groups --extra forecaster --no-install-project
COPY src ./src
RUN uv sync --locked --no-default-groups --extra forecaster --no-editable

FROM python:3.12-slim-bookworm AS runtime
RUN useradd --create-home --uid 1000 app
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1

FROM runtime AS forecaster
COPY --from=build-forecaster /app/.venv /app/.venv
# uv stays in this image so project images can add packages:
#   USER root
#   RUN uv pip install --python /app/.venv/bin/python --no-cache "aq-forecasting==1.4.0"
#   USER app
COPY --from=ghcr.io/astral-sh/uv:0.13.3 /uv /bin/uv
USER app
EXPOSE 8000
ENTRYPOINT ["mrh-services"]
CMD ["forecaster"]

FROM runtime AS platform
COPY --from=build-platform /app/.venv /app/.venv
USER app
ENTRYPOINT ["mrh-services"]
