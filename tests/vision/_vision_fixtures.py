"""Shared fixtures for tests/vision (EE.log markers, OCR/matcher, HUD)."""
from __future__ import annotations

import os
import re
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

# Keep the core Database (copied catalog copy) out of the real %LOCALAPPDATA%.
# NOTE: the offscreen Qt platform is set only inside test_hud.py (and restored after
# that module) so that a full `pytest tests` run is not forced offscreen for other
# test suites.
os.environ.setdefault("HAVVFRAME_DATA_DIR", tempfile.mkdtemp(prefix="havvframe_tests_"))
# Pin the UI scale for deterministic geometry on any developer machine (the
# shipped code reads Flash.FlashDrawScale from EE.cfg; tests exercise that
# explicitly via read_ui_scale(cfg_path=...)/monkeypatch, not the live config).
# Forced (not setdefault) so a HAVVFRAME_UI_SCALE left in the shell cannot break
# the geometry tests; tests that need another value use monkeypatch.setenv.
os.environ["HAVVFRAME_UI_SCALE"] = "1.0"
# Never write debug captures into a user's HAVVFRAME_CAPTURE_DIR during tests
# (capture tests set it explicitly with monkeypatch/tmp_path).
os.environ.pop("HAVVFRAME_CAPTURE_DIR", None)
os.environ.pop("HAVVFRAME_CAPTURE_FORMAT", None)

FIXTURES_DIR = ROOT / "assets" / "fixtures"
LIVE_LOG = ROOT / "research" / "vision" / "live" / "ee-live.log"

#: Ground truth for the three reference frames (market RU names, as in the catalog).
FIXTURE_GT: dict[str, list[str]] = {
    "reward_user_0324.png": [
        "Джайра Прайм: Система (Чертеж)",
        "Бёрстон Прайм (Чертеж)",
        "Акбронко Прайм (Чертеж)",
        "Джайра Прайм: Система (Чертеж)",
    ],
    "reward_live_R1.jpg": [
        "Джайра Прайм: Система (Чертеж)",
        "Чертёж: Форма",
        "Воруна Прайм: Каркас (Чертеж)",
        "Клыки Прайм (Чертеж)",
    ],
    "reward_live_R2.jpg": [
        "Коринф Прайм: Приёмник",
        "Венато Прайм: Лезвие",
        "Чертёж: Форма",
        "Брэйтон Прайм (Чертеж)",
    ],
}

_TS_RE = re.compile(r"^!?(\d+(?:\.\d+)?)\s+")


def event_time(text: str, default: float = 0.0) -> float:
    """EE timestamp of a raw log line (used as the state machine's fake clock)."""
    m = _TS_RE.match(text or "")
    return float(m.group(1)) if m else default


@pytest.fixture(scope="session")
def fixtures_dir() -> Path:
    return FIXTURES_DIR


@pytest.fixture(scope="session")
def live_log() -> Path:
    if not LIVE_LOG.exists():
        pytest.skip(f"live EE.log fixture missing: {LIVE_LOG}")
    return LIVE_LOG


@pytest.fixture(scope="session")
def fallback_components():
    """Bundled read-only catalog + matcher (independent of dev-core)."""
    from havvframe.vision.fallback import create_components

    comp = create_components("fallback")
    yield comp
    comp.close()


@pytest.fixture(scope="session")
def core_components():
    """dev-core Catalog + RewardMatcher, if the core package is available."""
    from havvframe.vision.fallback import create_components

    try:
        comp = create_components("core")
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"core components unavailable: {type(exc).__name__}: {exc}")
    yield comp
    comp.close()


@pytest.fixture(scope="session")
def fallback_recognizer():
    """Bundled-catalog recognizer (self-contained: no fixture-to-fixture deps)."""
    from havvframe.vision.fallback import create_components
    from havvframe.vision.reward_parser import RewardRecognizer

    comp = create_components("fallback")
    yield RewardRecognizer(comp.catalog, comp.matcher)
    comp.close()


@pytest.fixture(scope="session")
def live_events():
    """All marker events parsed from the live EE.log (read-only)."""
    from havvframe.game.ee_log import read_events

    if not LIVE_LOG.exists():
        pytest.skip(f"live EE.log fixture missing: {LIVE_LOG}")
    return read_events(LIVE_LOG, start_at_end=False)


@pytest.fixture(scope="session")
def live_screens():
    """Feed the live events through the state machine with the EE timestamps as clock.

    Returns a dict with pools, local rewards, and callback counters.
    """
    from havvframe.game.ee_log import read_events
    from havvframe.game.state_machine import RewardStateMachine

    if not LIVE_LOG.exists():
        pytest.skip(f"live EE.log fixture missing: {LIVE_LOG}")
    events = read_events(LIVE_LOG, start_at_end=False)
    pools: list[list[str]] = []
    locals_: list[str | None] = []
    shows: list[float] = []
    hides: list[float] = []
    closes: list[float] = []

    def on_ready(pool, local):
        pools.append(list(pool))
        locals_.append(local)

    sm = RewardStateMachine(
        on_ready=on_ready,
        on_show=lambda: shows.append(1),
        on_hide=lambda: hides.append(1),
        on_close=lambda: closes.append(1),
    )
    for ev in events:
        sm.handle_event(ev, now=event_time(ev.text))
    return {
        "pools": pools,
        "locals": locals_,
        "shows": len(shows),
        "hides": len(hides),
        "closes": len(closes),
        "final_state": sm.state,
    }
