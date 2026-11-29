FROM python:3.12-slim

# Optional extras: "push" (iPhone and web notifications), "voice" (Whisper voice notes, Piper replies).
# docker compose passes COS_EXTRAS from .env; the installer sets it.
ARG COS_EXTRAS=push

WORKDIR /app
COPY pyproject.toml ./
COPY cos ./cos
RUN pip install --no-cache-dir ".[${COS_EXTRAS}]"

ENV COS_DATA_DIR=/data \
    COS_HOST=0.0.0.0 \
    COS_PORT=8700 \
    COS_SCHEDULER=1
VOLUME /data
EXPOSE 8700

HEALTHCHECK CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8700/health')"
CMD ["cos", "serve"]
