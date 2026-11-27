FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app

FROM base AS build
COPY pyproject.toml ./
COPY app ./app
RUN pip install --prefix=/install ".[otel]"

FROM base AS runtime
RUN useradd --system --uid 10001 --home /app cos
COPY --from=build /install /usr/local
COPY alembic.ini ./
COPY app ./app
USER cos
EXPOSE 8000
# Gunicorn manages Uvicorn workers; tune WEB_CONCURRENCY per host.
CMD ["sh", "-c", "gunicorn app.main:app -k uvicorn.workers.UvicornWorker -w ${WEB_CONCURRENCY:-2} -b 0.0.0.0:8000 --forwarded-allow-ips='*' --access-logfile -"]
