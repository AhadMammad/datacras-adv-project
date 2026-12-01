# advetl image. Build context is the repository root (see docker-compose.yml): the extractor rebuilds
# advgen's model from source/ + overrides/ and reads config/advetl and the manifest.
FROM ghcr.io/astral-sh/uv:python3.14-bookworm-slim

ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=0 \
    ADV_ROOT=/app PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1
WORKDIR /app

# Dependencies first, so code changes don't reinstall them. All member pyprojects: the lock covers them.
COPY pyproject.toml uv.lock ./
COPY packages/advgen/pyproject.toml packages/advgen/
COPY packages/advsim/pyproject.toml packages/advsim/
COPY packages/advetl/pyproject.toml packages/advetl/
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --package advetl --no-install-workspace

COPY source source
COPY overrides overrides
COPY config/advetl config/advetl
COPY models/physical/manifest.json models/physical/
COPY packages/advgen packages/advgen
COPY packages/advetl packages/advetl
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --package advetl

ENTRYPOINT ["advetl"]
CMD ["--help"]
