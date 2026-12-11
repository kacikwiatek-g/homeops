# syntax=docker/dockerfile:1
FROM python:3.12-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080 \
    HOMEOPS_SERVE_MODE=ui

WORKDIR /app

# Install uv cleanly without leaving build tooling in runtime image
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

# Copy dependency manifest and project sources (runtime DBs excluded by .dockerignore)
COPY pyproject.toml uv.lock README.md ./
COPY homeops ./homeops
COPY data ./data

# Install runtime dependencies including optional GCP production adapters
# (Secret Manager, Firestore, Cloud Trace, Cloud DLP, Model Armor)
RUN uv sync --frozen --no-dev --extra gcp

# Run as dedicated non-root user
RUN useradd --create-home --uid 10001 homeops \
    && mkdir -p /app/data/vector_store \
    && chown -R homeops:homeops /app

USER homeops

# Pre-seed synthetic local database and persistent manual vector index inside container image
RUN .venv/bin/python -m homeops.cli seed --force

EXPOSE 8080

# Honors Cloud Run $PORT; set HOMEOPS_SERVE_MODE=adk_api to serve raw ADK API server instead of Web UI
CMD ["sh", "-c", "if [ \"$HOMEOPS_SERVE_MODE\" = \"adk_api\" ]; then exec .venv/bin/adk api_server --host 0.0.0.0 --port \"${PORT:-8080}\" .; else exec .venv/bin/uvicorn homeops.web.app:web_app --host 0.0.0.0 --port \"${PORT:-8080}\"; fi"]
