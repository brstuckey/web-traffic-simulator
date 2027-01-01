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
"""Web traffic simulation engine.

Random-walk browsing with headless Chromium (Playwright):
  seed site -> click a random link -> wait a random delay -> repeat
  until stopped. The delay is drawn from a normal distribution
  (median + std dev), and the explore bias controls how often the
  walk stays on the current site vs. jumps to any linked site.

Sessions are isolated browser contexts inside a single Chromium instance,
so dozens can run concurrently. Per-session metrics: pages crawled and
wire bytes (via CDP Network domain), plus aggregate totals.
"""

from __future__ import annotations

import asyncio
import os
import random
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

import psutil

from playwright.async_api import async_playwright

_APP_DIR = Path(__file__).resolve().parent

# Seed sites for the random walk live in seeds.txt (one URL per line),
# editable without touching code. The file is read at service start;
# web-UI edits are runtime-only.
SEEDS_FILE = _APP_DIR / "seeds.txt"

# Writable state (the visit log) lives here. Override with TRAFFICSIM_DATA_DIR
# so a container can point it at a mounted volume instead of the app dir.
DATA_DIR = Path(os.environ.get("TRAFFICSIM_DATA_DIR", "").strip() or _APP_DIR)
LOG_PATH = DATA_DIR / "visits.log"
try:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
except Exception:
    pass

# Set TRAFFICSIM_NO_SANDBOX=1 in containers (or wherever unprivileged user
# namespaces are unavailable) to skip the sandboxed launch attempt entirely
# instead of discovering it by failing over.
_NO_SANDBOX = os.environ.get("TRAFFICSIM_NO_SANDBOX", "").strip().lower() in (
    "1", "true", "yes", "on",
)

FALLBACK_SEEDS = [
    "https://google.com/",
    "https://en.wikipedia.org/",
    "https://www.nytimes.com/",
]


def load_seeds() -> list[str]:
    """Read the seed-site list from seeds.txt; fall back to a few defaults."""
    try:
        seeds: list[str] = []
        for line in SEEDS_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith(("http://", "https://")) and line not in seeds:
                seeds.append(line)
        if seeds:
            return seeds
    except Exception:
        pass
    return list(FALLBACK_SEEDS)

# Default delay between clicks (seconds): normal distribution around the
# median, clamped at 0. Adjustable via the UI/API.
DEFAULT_DELAY_MEDIAN = 9.0
DEFAULT_DELAY_STD = 4.0

# Fallback Chrome major for the user agent; the real one is derived from
# the bundled browser at runtime.
DEFAULT_CHROME_MAJOR = "142"

# Never navigate directly to these (binary/doc/media links).
SKIP_EXTENSIONS = (
    ".pdf", ".zip", ".gz", ".tgz", ".bz2", ".7z", ".rar", ".exe", ".dmg",
    ".iso", ".deb", ".rpm", ".apk", ".msi", ".tar", ".mp3", ".wav", ".flac",
    ".ogg", ".aac", ".m4a", ".mp4", ".m4v", ".mov", ".avi", ".mkv", ".webm",
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".ico", ".woff",
    ".woff2", ".ttf", ".otf", ".eot", ".csv", ".doc", ".docx", ".xls",
    ".xlsx", ".ppt", ".pptx",
)
SKIP_SUBSTRINGS = ("logout", "signout", "sign_out", "log_out", "/delete")

MAX_VISITED = 5000

CGROUP_DIR = Path("/sys/fs/cgroup")


def _cgroup_v2() -> dict | None:
    """Container CPU/memory limits + usage from cgroup v2, or None when this
    isn't a cgroup-v2 container. Lets the charts report the container's own
    CPU/memory instead of the host's (psutil would show host values)."""
    try:
        quota_s, period_s = (CGROUP_DIR / "cpu.max").read_text().split()
        stats = dict(
            line.split()[:2]
            for line in (CGROUP_DIR / "cpu.stat").read_text().splitlines()
        )
        mem_max_s = (CGROUP_DIR / "memory.max").read_text().strip()
        return {
            "vcpus": None if quota_s == "max" else float(quota_s) / float(period_s),
            "cpu_usec": float(stats["usage_usec"]),
            "mem_used": int((CGROUP_DIR / "memory.current").read_text()),
            "mem_total": None if mem_max_s == "max" else int(mem_max_s),
        }
    except Exception:
        return None


class Session:
    """One simulated browser: an isolated context walking the web."""

    _next_id = 1

    def __init__(self) -> None:
        self.id = Session._next_id
        Session._next_id += 1
        self.state = "starting"  # starting / running / paused / stopped
        self.task: asyncio.Task | None = None
        self.context = None
        self.page = None
        self.pages = 0
        self.bytes = 0
        self.elapsed_s = 0.0
        self.url = ""
        self.last_error: str | None = None
        self.started_mono = time.monotonic()
        self.started_at = datetime.now(timezone.utc)
        self.visited: set[str] = set()
        self.rng = random.Random()  # independent random draws per session
        self.phase = random.uniform(0, 3)  # one-time de-sync offset

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "state": self.state,
            "url": self.url,
            "pages": self.pages,
            "bytes": self.bytes,
            "mb": round(self.bytes / 1048576, 2),
            "elapsed_s": round(self.elapsed_s, 1),
            "last_error": self.last_error,
            "started": self.started_at.isoformat(),
        }


class TrafficEngine:
    def __init__(self) -> None:
        self.paused = False
        self.target = 0
        self.seeds = load_seeds()
        self.delay_median = DEFAULT_DELAY_MEDIAN
        self.delay_std = DEFAULT_DELAY_STD
        self.explore_bias = 30.0  # 0 = stay on current site, 100 = explore
        self.playwright = None
        self.browser = None
        self._ua: str | None = None
        self.sessions: dict[int, Session] = {}
        self.total_pages = 0
        self.total_bytes = 0
        self.monotonic_start: float | None = None
        self.started_at: datetime | None = None
        self._stop = asyncio.Event()
        self._lock = asyncio.Lock()
        self.samples: deque = deque(maxlen=2000)  # ~66 min at 2 s samples
        self._metrics_task: asyncio.Task | None = None
        self._cpu_prev: tuple[float, float] | None = None  # cgroup CPU delta

    # ---- lifecycle -------------------------------------------------------
    async def ensure_browser(self) -> None:
        if self.browser is not None and self.browser.is_connected():
            return
        if self.playwright is None:
            self.playwright = await async_playwright().start()
        args = [
            "--disable-dev-shm-usage",
            "--disable-gpu",
            "--disable-blink-features=AutomationControlled",
            "--no-first-run",
        ]
        if _NO_SANDBOX:
            args.append("--no-sandbox")
        try:
            self.browser = await self.playwright.chromium.launch(headless=True, args=args)
        except Exception:
            # Some kernels restrict the Chromium sandbox (unprivileged userns).
            self.browser = await self.playwright.chromium.launch(
                headless=True, args=args + ["--no-sandbox"]
            )
        if self.monotonic_start is None:
            self.monotonic_start = time.monotonic()
            self.started_at = datetime.now(timezone.utc)

    async def shutdown(self) -> None:
        self._stop.set()
        if self._metrics_task is not None and not self._metrics_task.done():
            self._metrics_task.cancel()
            try:
                await self._metrics_task
            except (asyncio.CancelledError, Exception):
                pass
        async with self._lock:
            for s in list(self.sessions.values()):
                await self._teardown(s)
            if self.browser is not None:
                try:
                    await self.browser.close()
                except Exception:
                    pass
            if self.playwright is not None:
                try:
                    await self.playwright.stop()
                except Exception:
                    pass
        self.browser = None
        self.playwright = None

    def _user_agent(self) -> str:
        """Desktop Chrome UA; the Chrome major is derived from the
        bundled browser so it doesn't go stale."""
        if self._ua is None:
            major = DEFAULT_CHROME_MAJOR
            try:
                major = str(self.browser.version).split(".")[0] or major
            except Exception:
                pass
            self._ua = (
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                f"(KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"
            )
        return self._ua

    # ---- session management ----------------------------------------------
    async def set_target(self, n: int) -> None:
        """Raise or lower the number of active sessions to exactly n."""
        n = max(0, min(int(n), 200))
        async with self._lock:
            self.target = n
            active = [
                s for s in self.sessions.values()
                if s.state in ("starting", "running", "paused")
            ]
            if n < len(active):
                # stop the most recently started sessions first
                for s in sorted(active, key=lambda s: s.started_mono, reverse=True)[: len(active) - n]:
                    await self._teardown(s)
            elif n > len(active):
                for _ in range(n - len(active)):
                    await self._spawn()

    async def _spawn(self) -> None:
        await self.ensure_browser()
        s = Session()
        self.sessions[s.id] = s
        s.task = asyncio.create_task(self._session_loop(s))

    async def _teardown(self, s: Session) -> None:
        if s.task is not None and not s.task.done():
            s.task.cancel()
            try:
                await s.task
            except (asyncio.CancelledError, Exception):
                pass
        if s.context is not None:
            try:
                await s.context.close()
            except Exception:
                pass
        s.state = "stopped"
        self.sessions.pop(s.id, None)  # table shows live sessions only

    def pause(self) -> None:
        self.paused = True
        for s in self.sessions.values():
            if s.state in ("starting", "running"):
                s.state = "paused"

    def resume(self) -> None:
        self.paused = False
        for s in self.sessions.values():
            if s.state == "paused":
                s.state = "running"

    def _seed(self) -> str:
        """Random seed site for a fresh walk."""
        return random.choice(self.seeds) if self.seeds else "https://en.wikipedia.org/wiki/Main_Page"

    @staticmethod
    def _log_visit(s: Session, url: str) -> None:
        """Append one line per visited page to the downloadable log."""
        try:
            ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            with open(LOG_PATH, "a", encoding="utf-8") as f:
                f.write(f"{ts}  session={s.id}  {url}\n")
        except Exception:
            pass

    async def set_seeds(self, seeds: list[str]) -> None:
        """Replace the seed-site list (validated, de-duplicated)."""
        cleaned: list[str] = []
        for x in seeds:
            x = x.strip()
            if not x or not x.startswith(("http://", "https://")):
                continue
            if x not in cleaned:
                cleaned.append(x)
        if not cleaned:
            raise ValueError("need at least one valid http(s) seed site")
        self.seeds = cleaned

    async def set_speed(self, median_s: float, std_s: float) -> None:
        """Adjust the delay distribution between clicks (seconds)."""
        self.delay_median = max(0.0, min(float(median_s), 600.0))
        self.delay_std = max(0.0, min(float(std_s), 600.0))

    async def set_explore_bias(self, bias: float) -> None:
        """0 = always stay on the current site, 100 = always explore."""
        self.explore_bias = max(0.0, min(float(bias), 100.0))

    async def reset_stats(self) -> None:
        """Zero the cumulative counters and restart the uptime clock.

        Per-session counters reset too. The visit log is deliberately
        left alone — this resets the statistics, not the history.
        """
        async with self._lock:
            self.total_pages = 0
            self.total_bytes = 0
            self.monotonic_start = time.monotonic()
            self.started_at = datetime.now(timezone.utc)
            for s in self.sessions.values():
                s.pages = 0
                s.bytes = 0
                s.elapsed_s = 0.0

    # ---- the random walk ----------------------------------------------------
    async def _session_loop(self, s: Session) -> None:
        """Run the session's walk. If anything unexpected kills the walk,
        clean up, pick a new seed, and start over — sessions never die."""
        try:
            while not self._stop.is_set():
                try:
                    await self._walk(s)
                    break  # walk ended because the engine is stopping
                except asyncio.CancelledError:
                    raise
                except Exception as e:
                    s.last_error = f"recovered from {type(e).__name__}: {str(e)[:120]}"
                    try:
                        if s.context is not None:
                            await s.context.close()
                    except Exception:
                        pass
                    s.context = None
                    s.page = None
                    await asyncio.sleep(2)
        except asyncio.CancelledError:
            s.state = "stopped"
            raise
        finally:
            if s.context is not None:
                try:
                    await s.context.close()
                except Exception:
                    pass
            if s.state != "stopped":
                s.state = "stopped"

    async def _walk(self, s: Session) -> None:
        """One continuous random walk; returns when the engine is stopping."""
        url = self._seed()
        fails = 0
        first = True
        while not self._stop.is_set():
            if self.paused:
                s.state = "paused"
                await self._wait_resume()
                if self._stop.is_set():
                    return
                s.state = "running"
            t0 = time.monotonic()
            slept_paused = 0.0
            try:
                if first:
                    # one-time random phase so sessions spawned together
                    # don't navigate in lockstep
                    first = False
                    slept_paused += await self._pauseable_sleep(s.phase)
                await self.ensure_browser()
                if s.context is None or s.context.is_closed():
                    s.context = await self.browser.new_context(
                        user_agent=self._user_agent(),
                        viewport={"width": 1366, "height": 850},
                        locale="en-US",
                    )
                if s.page is None or s.page.is_closed():
                    await self._new_page(s)
                if s.state == "starting":
                    s.state = "running"
                await s.page.goto(url, wait_until="domcontentloaded", timeout=45_000)
                s.pages += 1
                self.total_pages += 1
                s.url = s.page.url
                self._log_visit(s, s.page.url)
                s.last_error = None
                fails = 0
                # the inter-click timer starts after the page has finished
                # loading (best-effort full-load wait, capped at 10 s)
                try:
                    await s.page.wait_for_load_state("load", timeout=10_000)
                except Exception:
                    pass
                links = await self._extract_links(s)
                delay = max(0.0, s.rng.gauss(self.delay_median, self.delay_std))
                slept_paused += await self._pauseable_sleep(delay)
                url = self._pick_link(s, links) or self._seed()
            except Exception as e:  # navigation/extraction failure -> keep walking
                fails += 1
                s.last_error = f"{type(e).__name__}: {str(e)[:140]}"
                if fails >= 3:
                    url = self._seed()  # new seed, start over
                    fails = 0
                else:
                    url = await self._next_link(s) or self._seed()
                slept_paused += await self._pauseable_sleep(s.rng.uniform(2, 6))
            finally:
                if not self.paused:
                    s.elapsed_s += max(0.0, (time.monotonic() - t0) - slept_paused)

    async def _new_page(self, s: Session) -> None:
        s.page = await s.context.new_page()
        cdp = await s.context.new_cdp_session(s.page)
        await cdp.send("Network.enable")
        cdp.on("Network.loadingFinished", lambda ev: self._account(s, ev))

    def _account(self, s: Session, ev: dict) -> None:
        """Accumulate wire bytes for finished network requests."""
        try:
            n = int(ev.get("encodedDataLength") or 0)
            s.bytes += n
            self.total_bytes += n
        except Exception:
            pass

    async def _wait_resume(self) -> None:
        while self.paused and not self._stop.is_set():
            await asyncio.sleep(0.2)

    async def _pauseable_sleep(self, seconds: float) -> float:
        """Sleep for `seconds`; returns wall time spent paused (excluded from activity)."""
        paused_total = 0.0
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if self.paused:
                p0 = time.monotonic()
                await self._wait_resume()
                if self._stop.is_set():
                    return paused_total
                paused_total += time.monotonic() - p0
                end += time.monotonic() - p0
            await asyncio.sleep(0.2)
        return paused_total

    @staticmethod
    def _browsable(h: str) -> bool:
        """http(s) link that isn't a binary/media/document file."""
        return h.startswith(("http://", "https://")) and not urlparse(h).path.lower().endswith(SKIP_EXTENSIONS)

    async def _page_hrefs(self, s: Session) -> list[str]:
        """All hrefs on the current page (empty if the page is unreadable)."""
        try:
            return await s.page.eval_on_selector_all(
                "a[href]", "els => els.map(e => e.href)"
            )
        except Exception:
            return []

    async def _extract_links(self, s: Session) -> list[str]:
        out: list[str] = []
        for h in await self._page_hrefs(s):
            if not self._browsable(h):
                continue
            low = h.lower()
            if any(bad in low for bad in SKIP_SUBSTRINGS):
                continue
            if h.rstrip("/") == s.url.rstrip("/"):
                continue
            out.append(h)
        return out

    async def _next_link(self, s: Session) -> str | None:
        """Fallback link picker used after a failed navigation."""
        cands = [h for h in await self._page_hrefs(s) if self._browsable(h)]
        return s.rng.choice(cands) if cands else None

    def _pick_link(self, s: Session, links: list[str]) -> str | None:
        if not links:
            return None
        # Prefer not-yet-visited links so the walk keeps discovering new pages.
        fresh = [l for l in links if l.rstrip("/") not in s.visited]
        pool = fresh or links
        cur_site = urlparse(s.url).netloc.lower().removeprefix("www.")
        same = [
            l for l in pool
            if urlparse(l).netloc.lower().removeprefix("www.") == cur_site
        ]
        # explore_bias: 0 = always stay on the current site, 100 = always explore
        p_same = 1.0 - self.explore_bias / 100.0
        if same and s.rng.random() < p_same:
            choice = s.rng.choice(same)
        else:
            choice = s.rng.choice(pool)
        key = choice.rstrip("/")
        if len(s.visited) < MAX_VISITED:
            s.visited.add(key)
        return choice

    # ---- system metrics ---------------------------------------------------
    def start_metrics(self) -> None:
        """Start the CPU/memory sampler (called once at service start)."""
        if self._metrics_task is None or self._metrics_task.done():
            psutil.cpu_percent(interval=None)  # prime the baseline
            self._metrics_task = asyncio.create_task(self._metrics_loop())

    async def _metrics_loop(self) -> None:
        while True:
            try:
                cg = _cgroup_v2()
                if cg is not None:
                    cpu = self._container_cpu_pct(cg)
                    mem_mb = cg["mem_used"] / 1048576
                else:
                    cpu = psutil.cpu_percent(interval=None)
                    mem_mb = psutil.virtual_memory().used / 1048576
                self.samples.append({
                    "t": time.time(),
                    "cpu": round(cpu, 1),
                    "mem": round(mem_mb, 1),
                })
            except Exception:
                pass  # a transient sampling error shouldn't kill the charts
            await asyncio.sleep(2)

    def _container_cpu_pct(self, cg: dict) -> float:
        """CPU % of the container's quota from a cgroup v2 snapshot, measured
        as a delta against the previous sample. 0.0 until the second lands."""
        vcpus = cg["vcpus"] or psutil.cpu_count()
        now = time.monotonic()
        pct = 0.0
        if self._cpu_prev is not None:
            d_wall = now - self._cpu_prev[0]
            d_cpu_s = cg["cpu_usec"] / 1e6 - self._cpu_prev[1]
            if d_wall > 0:
                pct = max(0.0, min(100.0, 100.0 * d_cpu_s / (d_wall * vcpus)))
        self._cpu_prev = (now, cg["cpu_usec"])
        return pct

    def metrics(self, window_min: int) -> dict:
        cutoff = time.time() - window_min * 60
        pts = [p for p in self.samples if p["t"] >= cutoff]
        cg = _cgroup_v2()
        if cg is not None:
            vcpus = cg["vcpus"] or psutil.cpu_count()
            mem_total = cg["mem_total"] if cg["mem_total"] is not None else psutil.virtual_memory().total
        else:
            vcpus = psutil.cpu_count()
            mem_total = psutil.virtual_memory().total
        return {
            "vcpus": vcpus,
            "mem_total_mb": round(mem_total / 1048576, 1),
            "window_min": window_min,
            "points": pts,
        }

    # ---- status ---------------------------------------------------------------
    def status(self) -> dict:
        uptime = (time.monotonic() - self.monotonic_start) if self.monotonic_start else 0.0
        return {
            "paused": self.paused,
            "seeds_count": len(self.seeds),
            "delay_median_s": self.delay_median,
            "delay_std_s": self.delay_std,
            "explore_bias": self.explore_bias,
            "browser": "running" if (self.browser is not None and self.browser.is_connected()) else "stopped",
            "engine_uptime_s": round(uptime, 1),
            "engine_started": self.started_at.isoformat() if self.started_at else None,
            "sessions": {
                "target": self.target,
                "active": len(self.sessions),
                "list": [s.to_dict() for s in sorted(self.sessions.values(), key=lambda s: s.id)],
            },
            "totals": {
                "pages": self.total_pages,
                "bytes": self.total_bytes,
                "mb": round(self.total_bytes / 1048576, 2),
            },
        }