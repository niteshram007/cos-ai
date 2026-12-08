FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app

FROM base AS build
COPY pyproject.toml ./
COPY app ./app
RUN pip install --prefix=/install ".[otel]"

# Speech-to-text extras (faster-whisper, CTranslate2, PyAV) for the transcriber service only,
# so the API and worker images stay small.
FROM base AS build-stt
COPY pyproject.toml ./
COPY app ./app
RUN pip install --prefix=/install ".[otel,stt]"

# Transcriber: the same app with speech-to-text installed. Runs a Celery worker on the
# "transcribe" queue only (docker-compose.prod.yml). Models are downloaded on first use into
# /models (HF_HOME), a volume, so restarts don't download them again.
FROM base AS transcriber
RUN apt-get update && apt-get install -y --no-install-recommends fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*
RUN useradd --system --uid 10001 --home /app cos \
    && mkdir -p /data/documents /models && chown cos /data/documents /models
COPY --from=build-stt /install /usr/local
COPY alembic.ini ./
COPY app ./app
ENV HF_HOME=/models
USER cos
CMD ["celery", "-A", "app.workers.celery_app", "worker", "-Q", "transcribe", "--concurrency", "1", "--loglevel", "INFO"]

# The default (last) stage is the API/worker image; keep it last.
FROM base AS runtime
# DejaVu: a Unicode font for PDFs the agent generates.
RUN apt-get update && apt-get install -y --no-install-recommends fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*
RUN useradd --system --uid 10001 --home /app cos \
    && mkdir -p /data/documents && chown cos /data/documents
COPY --from=build /install /usr/local
COPY alembic.ini ./
COPY app ./app
USER cos
EXPOSE 8000
# Gunicorn manages Uvicorn workers; tune WEB_CONCURRENCY per host.
CMD ["sh", "-c", "gunicorn app.main:app -k uvicorn.workers.UvicornWorker -w ${WEB_CONCURRENCY:-2} -b 0.0.0.0:8000 --forwarded-allow-ips='*' --access-logfile -"]
