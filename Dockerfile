# PAPER / SIMULATED dashboard + paper loop. No API keys; nothing here can place real orders.
FROM python:3.12-slim
COPY --from=ghcr.io/astral-sh/uv:0.13.1 /uv /bin/uv

ENV UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_PYTHON_DOWNLOADS=never \
    PYTHONUNBUFFERED=1

WORKDIR /app
# Dependencies first (cached layer), then the project itself.
COPY pyproject.toml uv.lock .python-version README.md ./
RUN uv sync --locked --no-dev --no-install-project
COPY src ./src
COPY configs ./configs
RUN uv sync --locked --no-dev
COPY deploy/start.sh ./deploy/start.sh

# Runs as root: Railway mounts volumes root-owned.
CMD ["sh", "/app/deploy/start.sh"]
