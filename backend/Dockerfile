# Campaign Intelligence API / worker image. Same image runs api, worker and beat.
# Build from the repo root:  docker build -f backend/Dockerfile -t <repo>:<tag> .
FROM python:3.13-slim AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /src
COPY backend/requirements.lock.txt backend/pyproject.toml ./
COPY backend/app ./app
RUN python -m venv /venv \
 && /venv/bin/pip install -r requirements.lock.txt \
 && /venv/bin/pip install --no-deps . \
 && /venv/bin/pip check

FROM python:3.13-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PATH=/venv/bin:$PATH
# ffmpeg/ffprobe are needed for Phase 4 recording transcription (called without a shell).
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg tini \
 && rm -rf /var/lib/apt/lists/* \
 && groupadd -g 10001 app && useradd -u 10001 -g app -s /usr/sbin/nologin -M app \
 && install -d -o 10001 -g 10001 -m 0700 /work
COPY --from=build /venv /venv
COPY frontend /srv/frontend
ENV CI_FRONTEND_DIR=/srv/frontend
USER 10001:10001
WORKDIR /tmp
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --retries=3 CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=4).status==200 else 1)"
ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["uvicorn", "--factory", "app.main:app_factory", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers", "--forwarded-allow-ips", "*", "--no-server-header", "--timeout-keep-alive", "15"]
