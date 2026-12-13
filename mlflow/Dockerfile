# MLflow server with the PostgreSQL driver (the official image has none), run as non-root.
FROM ghcr.io/mlflow/mlflow:v3.18.0
RUN pip install --no-cache-dir "psycopg[binary]>=3.2,<4" \
    && useradd --create-home --uid 1000 mlflow \
    && mkdir /mlartifacts && chown mlflow /mlartifacts
USER mlflow
