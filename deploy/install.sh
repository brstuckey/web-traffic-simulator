#!/usr/bin/env bash
# Web Traffic Simulator
# Copyright (C) 2026 Brian R. Stuckey
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, version 3 of the License.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.
#
# install.sh — one-shot installer / upgrader for the Web Traffic Simulator.
#
# The quickest path on a fresh server — no checkout needed, the script
# clones the public repo itself:
#
#     sudo bash -c "$(curl -fsSL https://raw.githubusercontent.com/brstuckey/web-traffic-simulator/main/deploy/install.sh)"
#
# Or from a checkout of this repo (also the way to install a fork or an
# offline copy):
#
#     sudo ./deploy/install.sh
#
# Every step is idempotent: re-running the script upgrades an existing
# install (re-copies the code, refreshes dependencies, reinstalls the
# units, restarts the services). Use --dry-run to preview what it would
# do without changing anything.
set -euo pipefail

# ---- defaults -------------------------------------------------------------
REPO_URL=""                      # "" = auto: this checkout, else the public repo
PUBLIC_REPO_URL="https://github.com/brstuckey/web-traffic-simulator.git"
INSTALL_DIR="/opt/trafficsim"
SERVICE_USER="trafficsim"
WITH_NETWORK=1                   # root helpers (netfirewall + egress proxy)
DRYRUN=0
PORT=8080
EGRESS_PORT=18080                # the egress proxy's listen port

usage() {
  cat <<'EOF'
Usage: sudo ./deploy/install.sh [options]

Installs the Web Traffic Simulator on a fresh Linux server: system
packages, a service user, the app + venv, headless Chromium, the
systemd units, and (optionally) the root network helpers. Safe to
re-run at any time to upgrade.

Where the code comes from: run from a checkout and it copies that
checkout; run standalone (piped through bash -c, or from a zip) and it
clones the public repo. --repo overrides either.

Options:
  --repo URL       install from this git URL instead (clone or update;
                   e.g. https://github.com/you/repo.git)
  --dir PATH       install location            (default: /opt/trafficsim)
  --user NAME      user the panel service runs as (default: trafficsim;
                   created as a system user if it doesn't exist)
  --no-network     skip the root helpers (netfirewall, egress proxy) and
                   the sudoers rule; the panel works without them
  --dry-run        print what would be done, change nothing
  -h, --help       show this help

Examples:
  sudo ./deploy/install.sh
  sudo ./deploy/install.sh --dir /srv/trafficsim --user webtraffic
  sudo ./deploy/install.sh --repo git@github.com:you/repo.git
EOF
}

# ---- args -----------------------------------------------------------------
while [[ $# -gt 0 ]]; do
  case "$1" in
    --repo)       REPO_URL="${2:?--repo needs a URL}"; shift 2;;
    --dir)        INSTALL_DIR="${2:?--dir needs a path}"; shift 2;;
    --user)       SERVICE_USER="${2:?--user needs a name}"; shift 2;;
    --no-network) WITH_NETWORK=0; shift;;
    --dry-run)    DRYRUN=1; shift;;
    -h|--help)    usage; exit 0;;
    *)            echo "error: unknown option: $1" >&2; usage >&2; exit 2;;
  esac
done

INSTALL_DIR="${INSTALL_DIR%/}"
[[ -n "$INSTALL_DIR" && "$INSTALL_DIR" != "/" ]] || { echo "error: --dir must be a real directory" >&2; exit 2; }

# ${BASH_SOURCE[0]:-$0} also works when the script is piped through
# bash -c (no script file exists in that case).
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)"

# ---- helpers --------------------------------------------------------------
log()  { printf '==> %s\n' "$*"; }
warn() { printf 'warning: %s\n' "$*" >&2; }
die()  { printf 'error: %s\n' "$*" >&2; exit 1; }

run() {
  if (( DRYRUN )); then
    printf 'DRY-RUN: %s\n' "$*"
  else
    "$@"
  fi
}

# Write a generated file to a root-owned destination (dry-run aware).
write_root_file() {  # write_root_file <content-file> <mode> <dest>
  local src="$1" mode="$2" dest="$3"
  if (( DRYRUN )); then
    printf 'DRY-RUN: write %s (mode %s)\n' "$dest" "$mode"
  else
    run install -m "$mode" -o root -g root "$src" "$dest"
  fi
}

# Locate a deploy/ template: prefer the copy in the code being installed;
# fall back to this checkout (dry runs, or --repo before the clone exists).
tmpl() {
  local f="$INSTALL_DIR/deploy/$1"
  [[ -f "$f" ]] || f="$SCRIPT_DIR/$1"
  [[ -f "$f" ]] || die "no $1 template available — run --dry-run from a checkout or clone"
  printf '%s' "$f"
}

# ---- preflight ------------------------------------------------------------
if (( ! DRYRUN )) && (( EUID != 0 )); then
  die "this installer must run as root (it installs systemd units and root helpers). Try: sudo $0"
fi

# Where the code comes from when --repo isn't given:
#   * inside a git checkout → copy that checkout (forks, offline copies)
#   * anywhere else (piped through bash -c, a zip, ...) → clone the
#     public repo
# safe.directory lets root read a checkout owned by another user — the
# normal case when installing with sudo from a user's clone.
SRC=""
if [[ -z "$REPO_URL" ]]; then
  SRC="$(git -c safe.directory='*' -C "$SCRIPT_DIR/.." rev-parse --show-toplevel 2>/dev/null || true)"
  if [[ -z "$SRC" ]]; then
    REPO_URL="$PUBLIC_REPO_URL"
    log "not inside a git checkout — will clone $REPO_URL"
  else
    [[ "$(realpath "$SRC")" != "$(realpath "$INSTALL_DIR")" ]] \
      || die "--dir is the checkout itself; pick a different install location"
  fi
fi

if command -v ss >/dev/null 2>&1 && ss -ltn 2>/dev/null | grep -qE "[:.]$PORT\b"; then
  if ! systemctl is-active --quiet trafficsim.service 2>/dev/null; then
    die "port $PORT is already in use by something other than the trafficsim service — stop it first"
  fi
  log "port $PORT is in use by the existing trafficsim service (upgrade mode)"
fi

# ---- 1. system packages ---------------------------------------------------
log "installing system packages"
if command -v apt-get >/dev/null 2>&1; then
  run apt-get update -qq
  run apt-get install -y -qq python3 python3-venv python3-pip git rsync curl
elif command -v dnf >/dev/null 2>&1; then
  run dnf install -y python3 python3-pip git rsync curl
elif command -v pacman >/dev/null 2>&1; then
  run pacman -Sy --noconfirm python git rsync curl
else
  warn "no known package manager — install python3, python3-venv, git, rsync and curl manually"
fi

# ---- 2. service user ------------------------------------------------------
if id -u "$SERVICE_USER" >/dev/null 2>&1; then
  log "service user '$SERVICE_USER' already exists"
  [[ "$SERVICE_USER" != "root" ]] || warn "running the panel as root is not recommended"
else
  nologin_shell="/usr/sbin/nologin"
  [[ -x "$nologin_shell" ]] || nologin_shell="/bin/false"
  [[ -x "$nologin_shell" ]] || nologin_shell="/bin/sh"
  log "creating system user '$SERVICE_USER'"
  run useradd --system --shell "$nologin_shell" --home-dir "$INSTALL_DIR" "$SERVICE_USER"
fi
SERVICE_GROUP="$(id -gn "$SERVICE_USER" 2>/dev/null || echo "$SERVICE_USER")"

# ---- 3. get the code ------------------------------------------------------
if [[ -n "$REPO_URL" ]]; then
  if [[ -d "$INSTALL_DIR/.git" ]]; then
    log "updating existing clone at $INSTALL_DIR"
    run git -C "$INSTALL_DIR" pull --ff-only
  else
    [[ ! -e "$INSTALL_DIR" ]] || die "$INSTALL_DIR exists but is not a git clone — remove it or pick another --dir"
    log "cloning $REPO_URL into $INSTALL_DIR"
    run git clone "$REPO_URL" "$INSTALL_DIR"
  fi
else
  log "copying $SRC -> $INSTALL_DIR (venv and caches are preserved)"
  run mkdir -p "$INSTALL_DIR"
  run rsync -a --delete \
    --exclude 'venv/' --exclude '__pycache__/' --exclude '*.pyc' \
    --exclude '.pytest_cache/' --exclude 'ms-playwright/' \
    --exclude 'visits.log' --exclude 'network.json' \
    "$SRC/" "$INSTALL_DIR/"
fi
run chown -R "$SERVICE_USER:$SERVICE_GROUP" "$INSTALL_DIR"

# ---- 4. python venv + dependencies ----------------------------------------
log "creating python venv"
if (( DRYRUN )); then
  printf 'DRY-RUN: runuser -u %s -- python3 -m venv %s/venv\n' "$SERVICE_USER" "$INSTALL_DIR"
  printf 'DRY-RUN: runuser -u %s -- %s/venv/bin/pip install -r %s/requirements.txt\n' \
    "$SERVICE_USER" "$INSTALL_DIR" "$INSTALL_DIR"
else
  runuser -u "$SERVICE_USER" -- python3 -m venv "$INSTALL_DIR/venv"
  runuser -u "$SERVICE_USER" -- "$INSTALL_DIR/venv/bin/pip" install --quiet \
    -r "$INSTALL_DIR/requirements.txt"
fi

# ---- 5. Chromium (Playwright) ---------------------------------------------
# Browsers live under the install dir, not $HOME — the unit sets the same
# PLAYWRIGHT_BROWSERS_PATH so the service finds them.
PLAYWRIGHT_BROWSERS="$INSTALL_DIR/ms-playwright"
log "installing headless Chromium (~150 MB download)"
if (( DRYRUN )); then
  printf 'DRY-RUN: runuser -u %s -- env PLAYWRIGHT_BROWSERS_PATH=%s %s/venv/bin/playwright install chromium\n' \
    "$SERVICE_USER" "$PLAYWRIGHT_BROWSERS" "$INSTALL_DIR"
else
  runuser -u "$SERVICE_USER" -- \
    env PLAYWRIGHT_BROWSERS_PATH="$PLAYWRIGHT_BROWSERS" \
    "$INSTALL_DIR/venv/bin/playwright" install chromium
fi

if command -v apt-get >/dev/null 2>&1; then
  log "installing Chromium system libraries (playwright install-deps)"
  run "$INSTALL_DIR/venv/bin/playwright" install-deps chromium
else
  warn "playwright install-deps only supports apt-based distros; on this system install the Chromium dependencies manually"
fi

# ---- 6. runtime dirs ------------------------------------------------------
log "preparing /var/lib/trafficsim (network config lives here)"
run install -d -m 0750 -o "$SERVICE_USER" -g "$SERVICE_GROUP" /var/lib/trafficsim
# On an adopted machine the dir (and files in it) may still be owned by the
# old user — hand the whole thing to the service user.
run chown -R "$SERVICE_USER:$SERVICE_GROUP" /var/lib/trafficsim

# ---- 7. systemd units -----------------------------------------------------
log "installing systemd units"
tmp_unit="$(mktemp)"
tmp_sudoers="$(mktemp)"
trap 'rm -f "$tmp_unit" "$tmp_sudoers"' EXIT

sed -e "s|/opt/trafficsim|$INSTALL_DIR|g" \
    -e "s|^User=trafficsim$|User=$SERVICE_USER|" \
    "$(tmpl trafficsim.service)" > "$tmp_unit"
write_root_file "$tmp_unit" 0644 /etc/systemd/system/trafficsim.service

if (( WITH_NETWORK )); then
  write_root_file "$(tmpl trafficsim-egress.service)" 0644 \
    /etc/systemd/system/trafficsim-egress.service
fi
run systemctl daemon-reload

# ---- 8. root network helpers (optional) -----------------------------------
if (( WITH_NETWORK )); then
  log "installing root helpers in /usr/libexec/trafficsim"
  run install -d -m 0755 -o root -g root /usr/libexec/trafficsim
  run install -m 0755 -o root -g root "$(tmpl netfirewall)" \
    /usr/libexec/trafficsim/netfirewall
  run install -m 0755 -o root -g root "$(tmpl egress-proxy)" \
    /usr/libexec/trafficsim/egress-proxy

  log "installing sudoers rule for $SERVICE_USER"
  sed "s/^trafficsim /$SERVICE_USER /" "$(tmpl trafficsim.sudoers)" > "$tmp_sudoers"
  if (( DRYRUN )); then
    printf 'DRY-RUN: visudo -cf + write /etc/sudoers.d/trafficsim (mode 0440)\n'
  else
    visudo -cf "$tmp_sudoers" || die "generated sudoers rule failed validation — not installed"
    run install -m 0440 -o root -g root "$tmp_sudoers" /etc/sudoers.d/trafficsim
  fi
fi

# ---- 9. enable + start ----------------------------------------------------
log "enabling and starting services"
run systemctl enable trafficsim.service
# restart (not just --now) so an upgrade actually picks up new code
run systemctl restart trafficsim.service
if (( WITH_NETWORK )); then
  run systemctl enable --now trafficsim-egress.service
fi

# ---- 10. health check -----------------------------------------------------
if (( DRYRUN )); then
  log "dry run complete — nothing was changed"
  exit 0
fi

log "waiting for the panel to come up"
up=0
for _ in $(seq 1 15); do
  if curl -sf "http://127.0.0.1:$PORT/api/status" >/dev/null 2>&1; then up=1; break; fi
  sleep 2
done
(( up )) || die "panel did not answer on port $PORT within 30 s — check: journalctl -u trafficsim -n 50"

if (( WITH_NETWORK )); then
  if ss -ltn 2>/dev/null | grep -q "127.0.0.1:$EGRESS_PORT"; then
    log "egress proxy is listening on 127.0.0.1:$EGRESS_PORT"
  else
    warn "egress proxy is not listening on 127.0.0.1:$EGRESS_PORT — check: journalctl -u trafficsim-egress -n 50"
  fi
fi

# ---- summary --------------------------------------------------------------
server_ip="$(hostname -I 2>/dev/null | awk '{print $1}')"
unit_list="trafficsim"
if (( WITH_NETWORK )); then unit_list="trafficsim + trafficsim-egress"; fi
cat <<EOF

Web Traffic Simulator is installed and running.

  panel:     http://${server_ip:-<server-ip>}:$PORT/
  app dir:   $INSTALL_DIR
  service:   systemctl status $unit_list
  logs:      journalctl -u trafficsim -f

To upgrade later: update the checkout (or --repo remote) and re-run this
script — it is safe to repeat.

Note: the REST API has no authentication. Keep the panel on a network
you trust (see DEPLOY.md).
EOF