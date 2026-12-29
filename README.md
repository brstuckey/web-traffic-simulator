# Web Traffic Simulator

Simulates real HTTP/HTTPS browsing traffic with headless Chromium
(Playwright), plus a small web control panel to scale, monitor, and
pause/resume the simulation.

## How it works

- A single headless Chromium instance hosts one **browser context per
  session** (isolated cookies/storage), so dozens of sessions share one
  browser process.
- Each session performs a **random walk**: it loads a seed site
  (NY Times, Wikipedia, CNN, ESPN, BBC, …), extracts all links, clicks a
  random one (70% chance of staying on the same site, preferring
  not-yet-visited pages), waits a random **3–15 s**, and repeats until
  stopped or paused.
- Traffic is measured at the wire level via the Chrome DevTools Protocol
  (`Network.loadingFinished` → `encodedDataLength`), so images, scripts,
  and other subresources all count toward the MB totals.

## Control panel

Open `http://<host>:8080/` for:

- **Sessions** — set the number of active simulation sessions (−/+/Apply).
- **Pages crawled** — total successful page loads.
- **Traffic generated** — total MB/GB transferred and over what duration.
- **Pause all / Resume all** — freezes/resumes every session.
- **Speed** — the delay between clicks: median + standard deviation
  (normal distribution, clamped at 0).
- **Explore bias** — slider from staying on the current site (0) to
  exploring (100); applies to every session.
- **Seed sites** — edit the list of sites new walks start on.
- **Visit log** — download a txt file of every page visited.
- Per-session table: state, current URL, pages, traffic, elapsed, last error.

## API

| Endpoint | Method | Purpose |
|---|---|---|
| `/api/status` | GET | full status snapshot (UI polls every 2 s) |
| `/api/sessions` | POST `{"sessions": N}` | set target session count (0–200) |
| `/api/pause` | POST | pause all sessions |
| `/api/resume` | POST | resume all sessions |
| `/api/seeds` | POST `{"seeds": [...]}` | replace the seed-site list |
| `/api/speed` | POST `{"median_s": x, "std_s": y}` | adjust the delay distribution |
| `/api/bias` | POST `{"bias": 0-100}` | set the stay-vs-explore bias |
| `/api/log` | GET | download `visits.log` (every page visited) |

## Install / run

```bash
python3 -m venv venv
venv/bin/pip install -r requirements.txt
venv/bin/playwright install chromium
sudo venv/bin/playwright install-deps chromium   # system libraries
venv/bin/uvicorn main:app --host 0.0.0.0 --port 8080
```

A systemd unit lives in `deploy/trafficsim.service`.

## Sizing notes

- Each session is a full browser context rendering real pages; expect
  roughly 100–300 MB of RAM per active session depending on the sites.
- A 2 vCPU / 4 GB VM is comfortable up to ~10–15 sessions; for dozens,
  give the VM more RAM/vCPUs.
- Seed sites live in `seeds.txt` (one URL per line) — edit the file and
  restart the service; the web UI can also change them at runtime.

## Notes

- This intentionally generates real traffic to public sites; it does not
  bypass paywalls or log in. Some sites may serve CAPTCHAs to headless
  browsers — those pages still count as crawled traffic.
- The browser falls back to `--no-sandbox` on kernels that restrict
  unprivileged user namespaces.