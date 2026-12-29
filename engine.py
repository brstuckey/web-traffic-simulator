"""Web traffic simulation engine.

Random-walk browsing with headless Chromium (Playwright):
  seed site -> click a random link -> wait 3-15 s -> repeat until stopped.

Sessions are isolated browser contexts inside a single Chromium instance,
so dozens can run concurrently. Per-session metrics: pages crawled and
wire bytes (via CDP Network domain), plus aggregate totals.
"""

from __future__ import annotations

import asyncio
import random
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from playwright.async_api import async_playwright

# Seed sites for the random walk — "Most Visited Websites 2026" top 200
# (webseotrends.com/blog/most-visited-websites/). Edit freely.
SEED_SITES = [
    "https://google.com/", "https://youtube.com/", "https://facebook.com/",
    "https://instagram.com/", "https://chatgpt.com/", "https://reddit.com/",
    "https://wikipedia.org/", "https://x.com/", "https://pornhub.com/",
    "https://whatsapp.com/", "https://xvideos.com/", "https://yahoo.com/",
    "https://amazon.com/", "https://tiktok.com/", "https://duckduckgo.com/",
    "https://bing.com/", "https://yahoo.co.jp/", "https://linkedin.com/",
    "https://xhamster.com/", "https://microsoftonline.com/", "https://netflix.com/",
    "https://weather.com/", "https://gemini.google.com/", "https://yandex.ru/",
    "https://naver.com/", "https://temu.com/", "https://pinterest.com/",
    "https://live.com/", "https://dzen.ru/", "https://xnxx.com/",
    "https://office.com/", "https://bilibili.com/", "https://microsoft.com/",
    "https://baidu.com/", "https://canva.com/", "https://twitch.tv/",
    "https://claude.ai/", "https://fandom.com/", "https://vk.com/",
    "https://mail.ru/", "https://news.yahoo.co.jp/", "https://t.me/",
    "https://samsung.com/", "https://globo.com/", "https://github.com/",
    "https://nytimes.com/", "https://ebay.com/", "https://stripchat.com/",
    "https://zoom.us/", "https://discord.com/", "https://bet.br/",
    "https://cloud.microsoft/", "https://spotify.com/", "https://walmart.com/",
    "https://aliexpress.com/", "https://imdb.com/", "https://quora.com/",
    "https://apple.com/", "https://shopee.com/", "https://bbc.com/",
    "https://cnn.com/", "https://etsy.com/", "https://dropbox.com/",
    "https://indeed.com/", "https://adobe.com/", "https://google.com.br/",
    "https://google.de/", "https://google.co.in/", "https://google.co.uk/",
    "https://google.co.jp/", "https://espn.com/", "https://accuweather.com/",
    "https://google.fr/", "https://google.es/", "https://telegram.org/",
    "https://wikihow.com/", "https://bbc.co.uk/", "https://rakuten.co.jp/",
    "https://tradingview.com/", "https://wildberries.ru/", "https://ozon.ru/",
    "https://foxnews.com/", "https://bbcgoodfood.com/", "https://dailymail.co.uk/",
    "https://wordpress.com/", "https://wsj.com/", "https://imgur.com/",
    "https://stackoverflow.com/", "https://zillow.com/", "https://airbnb.com/",
    "https://flipkart.com/", "https://tumblr.com/", "https://nih.gov/",
    "https://weibo.com/", "https://qq.com/", "https://webmd.com/",
    "https://hindustantimes.com/", "https://usatoday.com/", "https://nbcnews.com/",
    "https://washingtonpost.com/", "https://cnbc.com/", "https://reuters.com/",
    "https://aol.com/", "https://hulu.com/", "https://disneyplus.com/",
    "https://primevideo.com/", "https://hbomax.com/", "https://max.com/",
    "https://paramountplus.com/", "https://peacocktv.com/", "https://yahoo.co.uk/",
    "https://google.it/", "https://google.com.mx/", "https://google.ca/",
    "https://google.com.au/", "https://uol.com.br/", "https://mercadolivre.com.br/",
    "https://livejasmin.com/", "https://chaturbate.com/", "https://onlyfans.com/",
    "https://huggingface.co/", "https://perplexity.ai/", "https://character.ai/",
    "https://cricbuzz.com/", "https://espncricinfo.com/", "https://flashscore.com/",
    "https://sofascore.com/", "https://livescore.com/", "https://bbc.co.uk/sport/",
    "https://nfl.com/", "https://nba.com/", "https://uefa.com/",
    "https://premierleague.com/", "https://bet365.com/", "https://draftkings.com/",
    "https://fanduel.com/", "https://hotstar.com/", "https://jiocinema.com/",
    "https://sonyliv.com/", "https://zee5.com/", "https://timesofindia.indiatimes.com/",
    "https://ndtv.com/", "https://indiatimes.com/", "https://aajtak.in/",
    "https://thehindu.com/", "https://rediff.com/", "https://moneycontrol.com/",
    "https://livehindustan.com/", "https://jagran.com/", "https://bhaskar.com/",
    "https://amazon.in/", "https://amazon.co.jp/", "https://amazon.de/",
    "https://amazon.co.uk/", "https://amazon.fr/", "https://amazon.it/",
    "https://amazon.es/", "https://amazon.ca/", "https://costco.com/",
    "https://target.com/", "https://bestbuy.com/", "https://homedepot.com/",
    "https://lowes.com/", "https://wayfair.com/", "https://shein.com/",
    "https://nike.com/", "https://adidas.com/", "https://hm.com/",
    "https://zara.com/", "https://uniqlo.com/", "https://sephora.com/",
    "https://ulta.com/", "https://macys.com/", "https://kohls.com/",
    "https://nordstrom.com/", "https://mercari.com/", "https://poshmark.com/",
    "https://depop.com/", "https://vinted.com/", "https://bookings.com/",
    "https://booking.com/", "https://expedia.com/", "https://tripadvisor.com/",
    "https://hotels.com/", "https://kayak.com/", "https://skyscanner.net/",
    "https://trivago.com/", "https://uber.com/", "https://lyft.com/",
    "https://doordash.com/", "https://ubereats.com/", "https://grubhub.com/",
    "https://instacart.com/", "https://duolingo.com/", "https://coursera.org/",
    "https://udemy.com/", "https://khanacademy.org/", "https://edx.org/",
    "https://quizlet.com/", "https://chegg.com/",
]

# Default delay between clicks (seconds); adjustable via the UI/API.
DEFAULT_DELAY_MIN = 3.0
DEFAULT_DELAY_MAX = 15.0

# Append-only log of every page visited (downloadable via /api/log).
LOG_PATH = Path(__file__).resolve().parent / "visits.log"

USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36"
)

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
        self.seeds = list(SEED_SITES)
        self.delay_min = DEFAULT_DELAY_MIN
        self.delay_max = DEFAULT_DELAY_MAX
        self.playwright = None
        self.browser = None
        self.sessions: dict[int, Session] = {}
        self.monotonic_start: float | None = None
        self.started_at: datetime | None = None
        self._stop = asyncio.Event()
        self._lock = asyncio.Lock()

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

    async def pause(self) -> None:
        self.paused = True
        for s in self.sessions.values():
            if s.state in ("starting", "running"):
                s.state = "paused"

    async def resume(self) -> None:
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

    async def set_speed(self, min_s: float, max_s: float) -> None:
        """Adjust the random delay between clicks (seconds)."""
        lo = max(0.0, min(float(min_s), 600.0))
        hi = max(0.0, min(float(max_s), 600.0))
        if hi < lo:
            lo, hi = hi, lo
        self.delay_min, self.delay_max = lo, hi

    # ---- the random walk ----------------------------------------------------
    async def _session_loop(self, s: Session) -> None:
        try:
            url = self._seed()
            fails = 0
            while not self._stop.is_set():
                if self.paused:
                    s.state = "paused"
                    await self._wait_resume()
                    if self._stop.is_set():
                        break
                    s.state = "running"
                t0 = time.monotonic()
                slept_paused = 0.0
                try:
                    await self.ensure_browser()
                    if s.context is None or s.context.is_closed():
                        s.context = await self.browser.new_context(
                            user_agent=USER_AGENT,
                            viewport={"width": 1366, "height": 850},
                            locale="en-US",
                        )
                    if s.page is None or s.page.is_closed():
                        await self._new_page(s)
                    if s.state == "starting":
                        s.state = "running"
                    await s.page.goto(url, wait_until="domcontentloaded", timeout=45_000)
                    s.pages += 1
                    s.url = s.page.url
                    self._log_visit(s, s.page.url)
                    s.last_error = None
                    fails = 0
                    links = await self._extract_links(s)
                    slept_paused = await self._pauseable_sleep(random.uniform(self.delay_min, self.delay_max))
                    url = self._pick_link(s, links) or self._seed()
                except Exception as e:  # navigation/extraction failure -> keep walking
                    fails += 1
                    s.last_error = f"{type(e).__name__}: {str(e)[:140]}"
                    if fails >= 3:
                        url = self._seed()
                        fails = 0
                    else:
                        url = await self._next_link(s) or random.choice(SEED_SITES)
                    slept_paused = await self._pauseable_sleep(random.uniform(2, 6))
                finally:
                    if not self.paused:
                        s.elapsed_s += max(0.0, (time.monotonic() - t0) - slept_paused)
            s.state = "stopped"
        except asyncio.CancelledError:
            s.state = "stopped"
            raise
        except Exception as e:
            s.state = "stopped"
            s.last_error = f"fatal: {type(e).__name__}: {e}"
        finally:
            if s.context is not None:
                try:
                    await s.context.close()
                except Exception:
                    pass

    async def _new_page(self, s: Session) -> None:
        s.page = await s.context.new_page()
        cdp = await s.context.new_cdp_session(s.page)
        await cdp.send("Network.enable")
        cdp.on("Network.loadingFinished", lambda ev: self._account(s, ev))

    @staticmethod
    def _account(s: Session, ev: dict) -> None:
        """Accumulate wire bytes for finished network requests."""
        try:
            s.bytes += int(ev.get("encodedDataLength") or 0)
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

    async def _extract_links(self, s: Session) -> list[str]:
        try:
            hrefs = await s.page.eval_on_selector_all(
                "a[href]", "els => els.map(e => e.href)"
            )
        except Exception:
            return []
        out: list[str] = []
        for h in hrefs:
            if not h.startswith(("http://", "https://")):
                continue
            low = h.lower()
            if urlparse(h).path.lower().endswith(SKIP_EXTENSIONS):
                continue
            if any(bad in low for bad in SKIP_SUBSTRINGS):
                continue
            if h.rstrip("/") == s.url.rstrip("/"):
                continue
            out.append(h)
        return out

    async def _next_link(self, s: Session) -> str | None:
        """Fallback link picker used after a failed navigation."""
        try:
            hrefs = await s.page.eval_on_selector_all(
                "a[href]", "els => els.map(e => e.href)"
            )
        except Exception:
            return None
        cands = [
            h for h in hrefs
            if h.startswith(("http://", "https://"))
            and not urlparse(h).path.lower().endswith(SKIP_EXTENSIONS)
        ]
        return random.choice(cands) if cands else None

    @staticmethod
    def _pick_link(s: Session, links: list[str]) -> str | None:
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
        if same and random.random() < 0.7:
            choice = random.choice(same)
        else:
            choice = random.choice(pool)
        key = choice.rstrip("/")
        if len(s.visited) < MAX_VISITED:
            s.visited.add(key)
        return choice

    # ---- status ---------------------------------------------------------------
    def status(self) -> dict:
        active = [
            s for s in self.sessions.values()
            if s.state in ("starting", "running", "paused")
        ]
        pages = sum(s.pages for s in self.sessions.values())
        byts = sum(s.bytes for s in self.sessions.values())
        uptime = (time.monotonic() - self.monotonic_start) if self.monotonic_start else 0.0
        return {
            "paused": self.paused,
            "seeds": self.seeds,
            "delay_min_s": self.delay_min,
            "delay_max_s": self.delay_max,
            "browser": "running" if (self.browser is not None and self.browser.is_connected()) else "stopped",
            "engine_uptime_s": round(uptime, 1),
            "engine_started": self.started_at.isoformat() if self.started_at else None,
            "sessions": {
                "target": self.target,
                "active": len(active),
                "list": [s.to_dict() for s in sorted(self.sessions.values(), key=lambda s: s.id)],
            },
            "totals": {"pages": pages, "bytes": byts, "mb": round(byts / 1048576, 2)},
        }