FROM python:3.12.13-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV UV_CACHE_DIR=/tmp/uv-cache

RUN apt-get update \
    && apt-get -y dist-upgrade \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --uid 10001 appuser
RUN pip install --no-cache-dir uv==0.13.4

WORKDIR /app

COPY --chown=appuser:appuser pipeline/pyproject.toml pipeline/uv.lock ./pipeline/
COPY --chown=appuser:appuser pipeline/src ./pipeline/src

USER appuser
WORKDIR /app/pipeline

RUN uv sync --frozen --no-dev

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 CMD /app/pipeline/.venv/bin/python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)"

CMD ["/app/pipeline/.venv/bin/uvicorn", "melimetrics_pipeline.app:app", "--host", "0.0.0.0", "--port", "8000", "--timeout-graceful-shutdown", "2"]
