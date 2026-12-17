#!/usr/bin/env bash
# setup.sh — One-command setup for Ubuntu/Debian (tested on Ubuntu 22.04 / 24.04)
#
# Usage:
#   chmod +x setup.sh
#   sudo ./setup.sh      # sudo is only needed for the optional systemd install
#
# What it does:
#   1. Checks Python version
#   2. Creates ./venv and installs dependencies into it
#      (system-wide pip is refused on Ubuntu 24.04+ — PEP 668)
#   3. Creates logs/ and data/ directories
#   4. Validates that settings.json has been configured
#   5. Runs the test suite
#   6. Optionally installs the systemd service
#
# When run with sudo, everything except step 6 runs as the invoking user, so
# venv/, data/ and logs/ stay owned by the user the service runs as.

set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON=python3
VENV="$PROJECT_DIR/venv"
VENV_PY="$VENV/bin/python"
SERVICE_FILE="$PROJECT_DIR/wohnungsfinder.service"
SYSTEMD_DIR="/etc/systemd/system"

GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
NC='\033[0m'

info()    { echo -e "${GREEN}[✔]${NC} $*"; }
warning() { echo -e "${YELLOW}[!]${NC} $*"; }
error()   { echo -e "${RED}[✘]${NC} $*"; exit 1; }

# The user the files (and the service) belong to.
RUN_USER="${SUDO_USER:-$(id -un)}"

# Run a command as RUN_USER (drops root when invoked via sudo).
as_user() {
    if [[ $EUID -eq 0 && -n "${SUDO_USER:-}" ]]; then
        sudo -u "$SUDO_USER" -H "$@"
    else
        "$@"
    fi
}

echo ""
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo "  Wohnungsfinder Scraper — Server Setup"
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo ""

# ── 1. Python version check ────────────────────────────────────────────────────
read -r PYTHON_MAJOR PYTHON_MINOR PYTHON_VERSION < <(
    $PYTHON -c 'import sys; v=sys.version_info; print(v.major, v.minor, f"{v.major}.{v.minor}")'
)

if [[ $PYTHON_MAJOR -lt 3 ]] || [[ $PYTHON_MAJOR -eq 3 && $PYTHON_MINOR -lt 10 ]]; then
    error "Python 3.10+ required (found $PYTHON_VERSION). Install it with: sudo apt install python3.12"
fi
info "Python $PYTHON_VERSION found"

# ── 2. Virtual environment + dependencies ─────────────────────────────────────
echo ""
if [[ ! -x "$VENV_PY" ]]; then
    echo "Creating virtual environment in $VENV ..."
    if ! as_user $PYTHON -m venv "$VENV"; then
        rm -rf "$VENV"
        error "Could not create a virtual environment. Install venv support with:
       sudo apt install python3-venv   (or python${PYTHON_VERSION}-venv)
     then re-run this script."
    fi
    info "Virtual environment created"
else
    info "Virtual environment found ($VENV)"
fi

echo "Installing Python dependencies..."
as_user "$VENV_PY" -m pip install --quiet --upgrade pip
as_user "$VENV_PY" -m pip install --quiet -r "$PROJECT_DIR/requirements.txt"
as_user "$VENV_PY" -m pip install --quiet pytest
info "Dependencies installed into venv"

# ── 3. Create runtime directories ─────────────────────────────────────────────
as_user mkdir -p "$PROJECT_DIR/logs" "$PROJECT_DIR/data"
info "Runtime directories ready"

# ── 4. Validate config ────────────────────────────────────────────────────────
CONFIG="$PROJECT_DIR/config/settings.json"
EXAMPLE="$PROJECT_DIR/config/settings.json.example"

# settings.json is gitignored (it holds the real Telegram token + per-machine
# values). On a fresh checkout it won't exist — seed it from the template.
if [[ ! -f "$CONFIG" ]]; then
    if [[ -f "$EXAMPLE" ]]; then
        as_user cp "$EXAMPLE" "$CONFIG"
        warning "Created config/settings.json from the template."
        warning "Edit it with your Telegram bot_token and chat_ids. See README.md."
    else
        error "Neither config/settings.json nor config/settings.json.example found."
    fi
fi

# Full validation with the same loader the scraper uses (precise messages).
if ! CONFIG_PROBLEMS=$(cd "$PROJECT_DIR" && "$VENV_PY" -c "from config.loader import load_config; load_config()" 2>&1); then
    echo "$CONFIG_PROBLEMS" | tail -n 20
    error "config/settings.json has problems (listed above) — fix them and re-run."
fi
info "config/settings.json is valid"

BOT_TOKEN=$("$VENV_PY" -c "import json, sys; c=json.load(open(sys.argv[1], encoding='utf-8')); print(c.get('telegram', {}).get('bot_token', ''))" "$CONFIG")
CHAT_IDS=$("$VENV_PY" -c "import json, sys; c=json.load(open(sys.argv[1], encoding='utf-8')); ids=c.get('telegram', {}).get('chat_ids', []); ids=[ids] if isinstance(ids, (str, int)) else ids; print(','.join(map(str, ids)))" "$CONFIG")

if [[ -z "$BOT_TOKEN" || "$BOT_TOKEN" == YOUR_* ]]; then
    warning "Telegram bot_token is not configured in config/settings.json"
    warning "The scraper will print notifications to stdout instead of Telegram."
    warning "Edit config/settings.json when ready. See README.md for instructions."
else
    info "Telegram bot_token is configured"
fi

if [[ -z "$CHAT_IDS" || "$CHAT_IDS" == *YOUR_* ]]; then
    warning "Telegram chat_ids are not configured in config/settings.json"
fi

# ── 5. Run tests ───────────────────────────────────────────────────────────────
echo ""
echo "Running test suite..."
cd "$PROJECT_DIR"
if as_user "$VENV_PY" -m pytest tests/ -q --tb=short 2>&1; then
    info "All tests passed"
else
    error "Tests failed — fix errors above before running the scraper"
fi

# ── 6. Optional systemd install ───────────────────────────────────────────────
echo ""
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
read -r -p "Install as a systemd service for 24/7 operation? [y/N] " INSTALL_SERVICE

if [[ "${INSTALL_SERVICE,,}" == "y" ]]; then
    if [[ $EUID -ne 0 ]]; then
        error "Root required to install systemd service. Re-run with: sudo ./setup.sh"
    fi

    if [[ "$RUN_USER" == "root" ]]; then
        read -r -p "Enter the (non-root) username to run the service as: " RUN_USER
    fi

    # Patch the unit with the real user and project path. ExecStart goes
    # through scripts/run-service.sh, which picks up ./venv automatically.
    sed \
        -e "s|User=youruser|User=$RUN_USER|g" \
        -e "s|WorkingDirectory=.*|WorkingDirectory=$PROJECT_DIR|g" \
        "$SERVICE_FILE" > "$SYSTEMD_DIR/wohnungsfinder.service"

    systemctl daemon-reload
    systemctl enable wohnungsfinder
    systemctl start wohnungsfinder

    info "Service installed and started"
    info "Check status:  sudo systemctl status wohnungsfinder"
    info "Follow logs:   sudo journalctl -u wohnungsfinder -f"
else
    echo ""
    info "Skipped systemd install. To run manually:"
    echo ""
    echo "    cd $PROJECT_DIR"
    echo "    venv/bin/python main.py"
    echo ""
    echo "To run in the background:"
    echo ""
    echo "    nohup venv/bin/python main.py &"
fi

echo ""
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
info "Setup complete"
echo ""
