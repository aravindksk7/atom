# One image for both the Atom API service and the GitLab CI job containers in
# docker-compose.gitlab-live.yml. Jobs need the `atom` CLI (pip install .),
# git, curl, bash and python3 -- the root Dockerfile has neither git nor the
# installed package, so it cannot run scripts/ci/run-atom-target.sh.
FROM python:3.12-slim-bookworm

RUN apt-get update \
    && apt-get install -y --no-install-recommends git curl unixodbc ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=/app PORT=8080

COPY requirements.txt constraints.txt ./
RUN pip install --no-cache-dir -r requirements.txt typer

COPY api/ ./api/
COPY etl_framework/ ./etl_framework/
COPY frontend/ ./frontend/
# Served to CI jobs by GET /api/ci/kit.tar.gz (api/routes/ci_kit.py).
COPY scripts/ci/ ./scripts/ci/
COPY pyproject.toml README.md ./
RUN pip install --no-cache-dir --no-deps . && atom --help >/dev/null

EXPOSE 8080
CMD ["sh", "-c", "exec python -m uvicorn api.main:app --host 0.0.0.0 --port ${PORT:-8080}"]
