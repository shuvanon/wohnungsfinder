# syntax=docker/dockerfile:1
#
# Wohnungsfinder container image.
#
#   docker compose up -d            # see docker-compose.yml
#
# Volumes / paths inside the container:
#   /config/settings.json   your config (mount read-only)
#   /data                   database + heartbeat (keep on a volume)
#
# Runs as an unprivileged user (uid 10001). Logs go to stdout.
#
# Reproducible: the base image is pinned by digest and every Python package by
# version and hash (requirements.txt, compiled from requirements.in).
# Dependabot updates both (keep the two FROM lines identical).

# ── Build stage: install dependencies into a self-contained venv ───────────────
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016 AS build

RUN python -m venv /venv
COPY requirements.txt /tmp/requirements.txt
RUN /venv/bin/pip install --no-cache-dir --disable-pip-version-check \
        --require-hashes -r /tmp/requirements.txt

# ── Runtime stage ──────────────────────────────────────────────────────────────
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

LABEL org.opencontainers.image.title="wohnungsfinder" \
      org.opencontainers.image.description="Telegram alerts for new apartments on inberlinwohnen.de" \
      org.opencontainers.image.source="https://github.com/shuvanon/wohnungsfinder" \
      org.opencontainers.image.licenses="MIT"

ENV PATH="/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    WOHNUNGSFINDER_CONFIG=/config/settings.json \
    WOHNUNGSFINDER_DATA_DIR=/data

RUN groupadd --system --gid 10001 wohnungsfinder \
 && useradd --system --uid 10001 --gid 10001 --home-dir /app --shell /usr/sbin/nologin wohnungsfinder \
 && mkdir -p /config /data \
 && chown wohnungsfinder:wohnungsfinder /data

COPY --from=build /venv /venv
WORKDIR /app
COPY . /app

USER wohnungsfinder
VOLUME ["/data"]

# Healthy = the scrape loop updated /data/heartbeat.json recently (see
# scripts/healthcheck.py). Start period covers a slow first cycle.
HEALTHCHECK --interval=2m --timeout=20s --start-period=10m --retries=3 \
    CMD ["python", "scripts/healthcheck.py"]

ENTRYPOINT ["python", "main.py"]
