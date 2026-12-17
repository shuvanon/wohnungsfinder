#!/usr/bin/env bash
#
# run-service.sh — Launcher used by the systemd units.
#
#   scripts/run-service.sh scraper     # main.py
#   scripts/run-service.sh api         # read-only HTTP API (uvicorn)
#   scripts/run-service.sh datasette   # data browser
#
# Uses the project's ./venv when it exists (setup.sh creates it), else python3.
#
# Bind address for api/datasette comes from WF_BIND_HOST:
#   127.0.0.1   (default) — reachable from this machine only
#   tailscale   — wait for Tailscale, then bind to this host's tailnet IP
#   <an IP>     — bind to that address
# Set it (and WF_API_PORT / WF_DATASETTE_PORT) in /etc/default/wohnungsfinder.

set -euo pipefail

cd "$(dirname "$0")/.."

PY=python3
if [[ -x venv/bin/python ]]; then
    PY=venv/bin/python
fi

resolve_host() {
    local host="${WF_BIND_HOST:-127.0.0.1}"
    if [[ "$host" == "tailscale" ]]; then
        if ! command -v tailscale >/dev/null 2>&1; then
            echo "WF_BIND_HOST=tailscale but the tailscale command is not installed" >&2
            exit 1
        fi
        until host="$(tailscale ip -4 2>/dev/null | head -n1)" && [[ -n "$host" ]]; do
            echo "Waiting for a Tailscale IP..." >&2
            sleep 2
        done
    fi
    echo "$host"
}

case "${1:-}" in
    scraper)
        exec "$PY" main.py
        ;;
    api)
        HOST="$(resolve_host)"
        exec "$PY" -m uvicorn api.server:app --host "$HOST" --port "${WF_API_PORT:-8002}"
        ;;
    datasette)
        HOST="$(resolve_host)"
        exec "$PY" -m datasette serve "${WOHNUNGSFINDER_DATA_DIR:-data}/listings.db" \
            --host "$HOST" \
            --port "${WF_DATASETTE_PORT:-8001}" \
            --metadata analysis/metadata.json \
            --setting truncate_cells_html 140 \
            --setting sql_time_limit_ms 8000 \
            --setting allow_download off
        ;;
    *)
        echo "usage: $0 {scraper|api|datasette}" >&2
        exit 2
        ;;
esac
