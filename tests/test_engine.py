"""Smoke tests for the traffic engine.

The browser stack (playwright, psutil) is stubbed, so these run anywhere
with just pytest — no Chromium required.
"""

from __future__ import annotations

import asyncio
import sys
import types

import pytest

# Stub heavy/optional deps before importing the engine.
for _name, _attrs in {
    "playwright": {},
    "playwright.async_api": {"async_playwright": lambda: None},
    "psutil": {},
}.items():
    if _name not in sys.modules:
        _mod = types.ModuleType(_name)
        for _k, _v in _attrs.items():
            setattr(_mod, _k, _v)
        sys.modules[_name] = _mod

import engine  # noqa: E402


def _run(coro):
    return asyncio.run(coro)


def test_load_seeds_from_file():
    seeds = engine.load_seeds()
    assert seeds, "expected the shipped seeds.txt to load"
    assert all(s.startswith(("http://", "https://")) for s in seeds)
    assert len(seeds) == len(set(seeds)), "seeds should be de-duplicated"


def test_load_seeds_fallback(monkeypatch, tmp_path):
    missing = tmp_path / "no-such-seeds.txt"
    monkeypatch.setattr(engine, "SEEDS_FILE", missing)
    assert engine.load_seeds() == engine.FALLBACK_SEEDS


def test_set_seeds_validation():
    eng = engine.TrafficEngine()
    with pytest.raises(ValueError):
        _run(eng.set_seeds(["   ", "not a url"]))
    _run(eng.set_seeds([
        " https://Example.com ",
        "https://Example.com",
        "https://a.com/",
    ]))
    assert eng.seeds == ["https://Example.com", "https://a.com/"]


def test_set_speed_clamping():
    eng = engine.TrafficEngine()
    _run(eng.set_speed(-5, 9999))
    assert eng.delay_median == 0.0
    assert eng.delay_std == 600.0
    _run(eng.set_speed(9, 4))
    assert (eng.delay_median, eng.delay_std) == (9.0, 4.0)


def test_set_explore_bias_clamping():
    eng = engine.TrafficEngine()
    _run(eng.set_explore_bias(-10))
    assert eng.explore_bias == 0.0
    _run(eng.set_explore_bias(150))
    assert eng.explore_bias == 100.0


def test_reset_stats():
    eng = engine.TrafficEngine()
    s = engine.Session()
    eng.sessions[s.id] = s
    eng.total_pages = 42
    eng.total_bytes = 5 * 1024 * 1024
    eng.monotonic_start = 1.0
    eng.started_at = None
    s.pages = 7
    s.bytes = 1024
    s.elapsed_s = 99.0
    _run(eng.reset_stats())
    assert eng.status()["totals"] == {"pages": 0, "bytes": 0, "mb": 0.0}
    assert (s.pages, s.bytes, s.elapsed_s) == (0, 0, 0.0)
    assert eng.started_at is not None
    assert eng.status()["engine_uptime_s"] < 5  # the clock restarted


def test_pick_link_bias():
    eng = engine.TrafficEngine()
    s = engine.Session()
    s.url = "https://example.com/page"
    links = [
        "https://example.com/other",
        "https://other.com/x",
        "https://www.example.com/third",  # same site (www stripped)
    ]
    eng.explore_bias = 0  # always stay on the current site
    for _ in range(20):
        s.visited.clear()
        assert "example.com" in eng._pick_link(s, links)
    eng.explore_bias = 100  # never biased toward the current site
    s.visited.clear()
    choices = {eng._pick_link(s, links) for _ in range(50)}
    assert any("other.com" in c for c in choices)