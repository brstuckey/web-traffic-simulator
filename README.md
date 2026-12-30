# Web Traffic Simulator

Simulates real HTTP/HTTPS browsing traffic with headless Chromium
(Playwright), plus a small web control panel to scale, monitor, and
pause/resume the simulation.

![Web Traffic Simulator control panel](screenshot.png)

## Acceptable use

This tool generates **real HTTP/HTTPS traffic to real public websites**.
It is intended for legitimate purposes such as:

- Simulating realistic browsing traffic for load and performance testing
  of infrastructure you own or have permission to test.
- Benchmarking proxies, caches, CDNs, and analytics pipelines.
- Research and education about web traffic patterns.

It is **not** intended for, and you must not use it to:

- Conduct click fraud, ad fraud, or artificially inflate site metrics.
- Launch DDoS or otherwise disrupt websites or services.
- Impersonate users, bypass access controls, or violate any site's terms
  of service.

You are responsible for how you use this software and for ensuring your
use complies with the terms of service and laws applicable to the sites
you contact. The authors provide this software without any warranty.

## How it works

- A single headless Chromium instance hosts one **browser context per
  session** (isolated cookies/storage), so dozens of sessions share one
  browser process.
- Each session performs a **random walk**: it loads a seed site from the
  configurable seed list (`seeds.txt` — 999 of the most-visited websites
  by default), extracts all links, and clicks a random one, preferring
  not-yet-visited pages. The **explore bias** controls how often the walk
  stays on the current site (0) versus jumps to any linked site (100).
- After each page finishes loading, the session waits a random delay drawn
  from a **normal distribution** (median + standard deviation, default
  9 s ± 4 s, clamped at 0), then clicks again — until stopped or paused.
- Traffic is measured at the wire level via the Chrome DevTools Protocol
  (`Network.loadingFinished` → `encodedDataLength`), so images, scripts,
  and other subresources all count toward the MB totals.

## Control panel

Open `http://<host>:8080/` for:

- **Sessions** — set the number of active simulation sessions (−/+/type;
  changes apply in realtime).
- **Pages crawled** — total successful page loads.
- **Traffic generated** — total MB/GB transferred and the rate (GB/hour).
- **Pause all / Resume all** — in the header; freezes/resumes every session.
- **Reset stats** — in the header; clears the cumulative counters (pages,
  traffic) and restarts the duration clock; the visit log is kept.
- **Speed** — the delay between clicks: median + standard deviation.
- **Explore bias** — slider from staying on the current site (0) to
  exploring (100); applies to every session.
- **Seed sites** — collapsible editor for the list of sites new walks
  start on (runtime edits; `seeds.txt` is the persistent default).
- **System load** — CPU and memory charts with 1/5/30/60-minute windows.
- **Network** — collapsible (collapsed by default); which networks may reach
  the panel, and which NIC the crawler traffic egresses from (see
  [Network](#network)).
- **Visit log** — download a txt file of every page visited.
- Per-session table: state, current URL (clickable), pages, traffic,
  elapsed, last error.
- The footer shows the deployed commit and its date/time.

Interactive API docs (OpenAPI/Swagger) are served at `/docs`.

## API

| Endpoint | Method | Purpose |
|---|---|---|
| `/api/status` | GET | full status snapshot (UI polls every 2 s) |
| `/api/sessions` | POST `{"sessions": N}` | set target session count (0–200) |
| `/api/pause` | POST | pause all sessions |
| `/api/resume` | POST | resume all sessions |
| `/api/seeds` | GET / POST `{"seeds": [...]}` | read / replace the seed-site list |
| `/api/speed` | POST `{"median_s": x, "std_s": y}` | adjust the delay distribution |
| `/api/bias` | POST `{"bias": 0-100}` | set the stay-vs-explore bias |
| `/api/reset-stats` | POST | zero the cumulative counters (pages, traffic, duration, per-session); visit log kept |
| `/api/metrics` | GET `?window=1..60` | CPU/memory samples for the charts |
| `/api/log` | GET | download `visits.log` (every page visited) |
| `/api/network` | GET | detected interfaces + current web/egress config |
| `/api/network/web` | POST `{"web": [...]}` | set which networks may reach the panel |
| `/api/network/egress` | POST `{"egress": "..."}` | set the egress NIC ("" = direct) |

## Install / run

**Fresh Linux server (recommended):**

```bash
git clone https://github.com/brstuckey/web-traffic-simulator.git
cd web-traffic-simulator
sudo ./deploy/install.sh
```

A one-command, idempotent installer — there's also a no-clone one-liner;
see [DEPLOY.md](DEPLOY.md) for the full guide (options, upgrading,
uninstalling, troubleshooting).

**Manual:**

```bash
python3 -m venv venv
venv/bin/pip install -r requirements.txt
venv/bin/playwright install chromium
sudo venv/bin/playwright install-deps chromium   # system libraries
venv/bin/uvicorn main:app --host 0.0.0.0 --port 8080
```

A systemd unit template lives in `deploy/trafficsim.service` — adjust the
user and paths to your install location (the installer does this for you).

## Network

Two optional controls for where the panel and the crawler traffic live on
the network. Both are enforced by small root-owned helpers under
`/usr/libexec/trafficsim/` and configured from the panel's **Network** card.

- **Web interface** — which networks may reach the control panel (TCP/8080).
  Enforced by an nftables ruleset scoped to port 8080 (`netfirewall`);
  nothing other than 8080 is touched. At least one network is required, and
  the connection you're configuring from is always allowed so you can't lock
  yourself out.
- **Traffic egress** — which NIC the crawler traffic leaves from. A root
  forward proxy (`egress-proxy`, a systemd service) binds its upstream
  sockets to the chosen NIC with `SO_BINDTODEVICE`; Chromium is pointed at
  it via `--proxy-server`. "Direct" means normal routing (no proxy).

Deployment files live in `deploy/`:

| File | Purpose |
|---|---|
| `install.sh` | one-command installer/upgrader for a fresh server (see [DEPLOY.md](DEPLOY.md)) |
| `trafficsim.service` | the control panel / engine |
| `trafficsim-egress.service` | the root egress proxy |
| `egress-proxy` | the egress proxy script |
| `netfirewall` | the port-8080 firewall helper |
| `trafficsim.sudoers` | passwordless-sudo rule for `netfirewall` |

Install the units, the helpers, and the sudoers rule (adjusting the user to
match `trafficsim.service`), then restart the service. The egress proxy and
firewall helper are optional — the panel works without them (egress stays
"Direct" and the web restriction simply isn't applied).

## Sizing notes

- Each session is a full browser context rendering real pages; expect
  roughly 100–300 MB of RAM per active session depending on the sites.
- A 2 vCPU / 4 GB VM is comfortable up to ~10–15 sessions; for dozens,
  give the VM more RAM/vCPUs.

## Security

The control panel and REST API have **no authentication** and listen on
all interfaces (`0.0.0.0:8080`) by default. Anyone who can reach the port
can start/stop crawlers, edit the seed list, and generate traffic from
your machine.

Run it only on a network you trust. If you need it reachable beyond a
trusted LAN, put it behind a reverse proxy with TLS + auth, an SSH
tunnel, or a VPN (e.g., Tailscale) — or bind it to loopback:

```bash
venv/bin/uvicorn main:app --host 127.0.0.1 --port 8080
```

The panel speaks plain HTTP — don't type secrets into it.

## Development

Smoke tests stub the browser stack, so no Chromium is needed:

```bash
venv/bin/pip install -r requirements-dev.txt
venv/bin/pytest tests/
```

## Seed list attribution

The default `seeds.txt` is derived from ["List of top 1000
websites"](https://gist.github.com/bejaneps/ba8d8eed85b0c289a05c750b3d825f61)
by **bejaneps** (rankings compiled from webseotrends.com). It is
redistributed here, as-is, for traffic-simulation purposes. Edit or
replace `seeds.txt` freely.

## License

Copyright (C) 2026 Brian R. Stuckey

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, version 3 of the License.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
GNU General Public License for more details.

You should have received a copy of the GNU General Public License
along with this program.  If not, see <https://www.gnu.org/licenses/>.

See [LICENSE](LICENSE) for the full text. The seed list in `seeds.txt`
is third-party data attributed above; the GPL covers the project's code.

## Notes

- This intentionally generates real traffic to public sites; it does not
  bypass paywalls or log in. Some sites may serve CAPTCHAs to headless
  browsers — those pages still count as crawled traffic.
- The browser falls back to `--no-sandbox` on kernels that restrict
  unprivileged user namespaces.