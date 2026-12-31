# Deployment guide

How to put the Web Traffic Simulator on a fresh Linux server with one
command. The installer (`deploy/install.sh`) is idempotent — re-run it any
time to upgrade an existing install.

## Requirements

- **Ubuntu 22.04+ or Debian 12+** (apt-based). Other systemd distros mostly
  work, but `playwright install-deps` only supports apt, so you'd install the
  Chromium system libraries yourself.
- **root / sudo** on the server.
- **~1 GB free disk** (app + venv + headless Chromium) and internet access.

No need to copy the repo over by hand — the installer clones it itself (or
copies the checkout it was run from). To install a fork or an offline copy,
run the script from your own checkout instead.

## Quick start

On a fresh server:

```bash
sudo bash -c "$(curl -fsSL https://raw.githubusercontent.com/brstuckey/web-traffic-simulator/main/deploy/install.sh)"
```

Prefer to read the code first, or install from a clone?

```bash
git clone https://github.com/brstuckey/web-traffic-simulator.git
cd web-traffic-simulator
sudo ./deploy/install.sh
```

That's it. Open **http://\<server-ip\>:8080/** — the panel starts with the
session target at 0, so set a session count in the panel to begin generating
traffic.

## What the installer does

1. Installs system packages (`python3`, `python3-venv`, `git`, `rsync`, `curl`).
2. Creates a dedicated system user (`trafficsim` by default) to run the panel.
3. Brings the code into the install dir (default `/opt/trafficsim`): copies
   the checkout it was run from, or clones/updates the repo otherwise
   (`--repo` overrides). The `.git` directory is preserved so the panel's
   version footer keeps working.
4. Creates the Python venv and installs the pinned requirements.
5. Downloads headless Chromium (Playwright) into `<install-dir>/ms-playwright`
   and installs its system libraries (apt-based distros).
6. Installs and starts the systemd unit, then health-checks the panel.

What lands where:

| What | Where |
|---|---|
| App + venv + Chromium | `/opt/trafficsim` (default `--dir`) |
| Panel service | `/etc/systemd/system/trafficsim.service` |
| Logs | `journalctl -u trafficsim` |

## Options

| Flag | Default | Purpose |
|---|---|---|
| `--repo URL` | auto | install from this git URL instead of the checkout / public-repo default |
| `--dir PATH` | `/opt/trafficsim` | install location |
| `--user NAME` | `trafficsim` | user the panel runs as (created as a system user if missing) |
| `--dry-run` | off | print every action without changing anything |

Examples:

```bash
sudo ./deploy/install.sh --dry-run                  # preview
sudo ./deploy/install.sh --dir /srv/trafficsim      # custom location
sudo ./deploy/install.sh --repo git@github.com:you/repo.git
```

## Verify

```bash
systemctl status trafficsim
curl -s http://127.0.0.1:8080/api/status | head -c 200
```

Then open http://\<server-ip\>:8080/ in a browser and set a session count to
begin generating traffic.

## Upgrading

```bash
cd web-traffic-simulator
git pull                       # or re-copy / re-rsync the new tree
sudo ./deploy/install.sh
```

The script is safe to re-run: it refreshes the code and dependencies,
reinstalls the units, and **restarts** the services (running sessions are
interrupted by the restart).

## Uninstall

```bash
sudo systemctl disable --now trafficsim
sudo rm -f /etc/systemd/system/trafficsim.service
sudo systemctl daemon-reload
sudo userdel trafficsim                      # if the installer created it
sudo rm -rf /opt/trafficsim
```

## Troubleshooting

- **Panel won't start** — `journalctl -u trafficsim -n 50`. The most common
  cause is port 8080 already being used by another process (the installer
  refuses to install in that case).
- **Missing-library errors from Chromium** on non-apt distros — install the
  Chromium dependencies manually (e.g. the distro's `chromium` package
  dependencies); `playwright install-deps` only supports apt.
- **Empty version footer** — the install dir isn't a git repository (this
  happens if you copied the tree without `.git`). Cosmetic only.

## Security

The panel and REST API have **no authentication** and listen on all
interfaces. Run it only on a network you trust — or bind it to loopback / put
it behind a reverse proxy with TLS + auth (see the README's Security
section).