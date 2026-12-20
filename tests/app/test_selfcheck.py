"""Readiness self-check (core/selfcheck.py): levels, hints, injection, PII safety."""
from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from havvframe.core.config import AppConfig
from havvframe.core import selfcheck as sc

ALL_IDS = [
    "catalog",
    "data_dir",
    "screen",
    "ocr",
    "game_path",
    "ee_log",
    "dbwin",
    "alecaframe",
    "market",
]
RESULT_KEYS = {"id", "title", "ok", "level", "detail", "hint"}


# ---------------------------------------------------------------------------
# Fakes / helpers
# ---------------------------------------------------------------------------
class _FakeDb:
    def __init__(self, items: int = 4009, rewards: int = 618, fail: bool = False) -> None:
        self.items = items
        self.rewards = rewards
        self.fail = fail

    def query_one(self, sql: str, params=()):
        if self.fail:
            raise RuntimeError("db is broken")
        if "is_reward" in sql:
            return {"n": self.rewards}
        return {"n": self.items}


class _FakeCatalog:
    def __init__(self, **kwargs) -> None:
        self.db = _FakeDb(**kwargs)


def _good_status() -> dict:
    return {
        "ee_log": {"running": True, "exists": True, "dbwin": True},
        "aleca": {"running": True, "exists": True},
        "overlay": {"enabled": True},
    }


def _good_run_kwargs(tmp_path: Path) -> dict:
    ee_log = tmp_path / "EE.log"
    ee_log.write_text("log line\n", encoding="utf-8")
    aleca = tmp_path / "lastData.dat"
    aleca.write_bytes(b"encrypted-bytes")
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    return {
        "config": AppConfig(overlay_enabled=True),
        "catalog": _FakeCatalog(),
        "status": _good_status(),
        "ee_log_file": ee_log,
        "aleca_file": aleca,
        "data_dir": data_dir,
        "screen_size": (2560, 1440),
        "ocr_languages": ["ru-RU"],
        "game_info": {"found": True, "source": "steam_library"},
        "market_probe": lambda: (True, "API отвечает (HTTP 200)"),
        "aleca_reader": lambda path: {"InventoryJson": "{}"},
    }


# ---------------------------------------------------------------------------
# Result shape / helpers
# ---------------------------------------------------------------------------
def test_result_shape_and_helpers():
    ok = sc._result("x", "Заголовок", sc.LEVEL_OK, "детали")
    assert set(ok) == RESULT_KEYS
    assert ok["ok"] is True and ok["level"] == "ok" and ok["hint"] == ""
    warn = sc._result("y", "T", sc.LEVEL_WARN, "d", "h")
    assert warn["ok"] is False and warn["hint"] == "h"
    with pytest.raises(ValueError):
        sc._result("z", "T", "bogus")


def test_overall_level_and_counts():
    def make(level):
        return sc._result("i", "T", level)

    assert sc.overall_level([make("ok"), make("ok")]) == "ok"
    assert sc.overall_level([make("ok"), make("warn")]) == "warn"
    assert sc.overall_level([make("ok"), make("warn"), make("fail")]) == "fail"
    assert sc.overall_level([]) == "warn"
    counts = sc.summary_counts([make("ok"), make("ok"), make("warn"), make("fail")])
    assert counts == {"ok": 2, "warn": 1, "fail": 1, "total": 4}


def test_format_checks_text_is_readable_and_marks_levels():
    checks = [
        sc._result("a", "Каталог", "ok", "предметов: 10"),
        sc._result("b", "Кэш", "warn", "не найден", "запусти AlecaFrame"),
        sc._result("c", "OCR", "fail", "нет языка", "установи русский"),
    ]
    text = sc.format_checks_text(checks)
    assert "✓ Каталог — предметов: 10" in text
    assert "⚠ Кэш — не найден" in text
    assert "подсказка: запусти AlecaFrame" in text
    assert "✗ OCR — нет языка" in text
    assert "подсказка: установи русский" in text


def test_error_result_has_no_exception_message():
    res = sc.error_result(ValueError("secret C:\\Users\\Alice\\file"))
    assert res["level"] == "fail"
    assert res["ok"] is False
    assert "ValueError" in res["detail"]
    assert "Alice" not in res["detail"] and "Alice" not in res["hint"]


# ---------------------------------------------------------------------------
# Full run
# ---------------------------------------------------------------------------
def test_run_selfcheck_all_ok(tmp_path):
    checks = sc.run_selfcheck(**_good_run_kwargs(tmp_path))
    assert [c["id"] for c in checks] == ALL_IDS
    for check in checks:
        assert set(check) == RESULT_KEYS
        assert check["level"] == "ok", check
        assert check["ok"] is True
        assert check["title"]
        assert check["detail"]
        assert check["hint"] == ""
    assert sc.overall_level(checks) == "ok"
    assert sc.summary_counts(checks)["total"] == 9


def test_run_selfcheck_degraded_scenario(tmp_path, monkeypatch):
    from havvframe.vision.screen import ScreenLayout

    # Force the unsupported-layout branch regardless of the current compat tuning.
    monkeypatch.setattr(
        ScreenLayout,
        "for_size",
        classmethod(
            lambda cls, w, h, **kw: SimpleNamespace(
                supported=False, warning="aspect 3440x1440 is not 16:9", is_reference=False
            )
        ),
    )
    not_a_dir = tmp_path / "file-not-dir"
    not_a_dir.write_text("x", encoding="utf-8")
    checks = sc.run_selfcheck(
        config=AppConfig(overlay_enabled=True),
        catalog=None,
        status={},
        ee_log_file=tmp_path / "missing-EE.log",
        aleca_file=tmp_path / "missing-lastData.dat",
        data_dir=not_a_dir,
        screen_size=(3440, 1440),
        ocr_languages=[],
        ocr_fallback_available=False,
        game_info={"found": False, "source": None},
        market_probe=lambda: (False, "таймаут 5 с"),
        check_market_enabled=True,
    )
    by_id = {c["id"]: c for c in checks}
    assert [c["id"] for c in checks] == ALL_IDS
    assert by_id["catalog"]["level"] == "fail"
    assert by_id["data_dir"]["level"] == "fail"
    assert "OSError" in by_id["data_dir"]["detail"] or "FileExistsError" in by_id["data_dir"]["detail"]
    assert by_id["screen"]["level"] == "warn"
    assert "16:9" in by_id["screen"]["detail"]
    assert "16:9" in by_id["screen"]["hint"]
    assert by_id["ocr"]["level"] == "fail"
    assert "ru-RU" in by_id["ocr"]["detail"]
    assert "Русский" in by_id["ocr"]["hint"]
    assert by_id["game_path"]["level"] == "warn"
    assert "Обзор" in by_id["game_path"]["hint"]
    assert by_id["ee_log"]["level"] == "warn"
    assert "EE.log" in by_id["ee_log"]["detail"]
    assert by_id["dbwin"]["level"] == "warn"
    assert "DBWIN" in by_id["dbwin"]["detail"]
    assert by_id["dbwin"]["hint"]
    assert by_id["alecaframe"]["level"] == "warn"
    assert "пометок" in by_id["alecaframe"]["detail"]
    assert by_id["market"]["level"] == "warn"
    assert "таймаут" in by_id["market"]["detail"]
    assert "интернет" in by_id["market"]["hint"].lower()
    assert sc.overall_level(checks) == "fail"
    counts = sc.summary_counts(checks)
    assert counts["fail"] == 3 and counts["warn"] == 6 and counts["ok"] == 0


def test_run_selfcheck_uses_app_snapshot_and_no_pii(tmp_path, monkeypatch):
    """``run_selfcheck(app)`` pulls config/catalog/status/paths from the app."""
    kwargs = _good_run_kwargs(tmp_path)

    class _App:
        config = kwargs["config"]
        catalog = kwargs["catalog"]
        _ee_log_file = kwargs["ee_log_file"]
        _aleca_file = kwargs["aleca_file"]

        def __init__(self):
            self.status_calls = 0

        def status(self):
            self.status_calls += 1
            return kwargs["status"]

    app = _App()
    # Avoid real launcher/OCR/network calls: pass explicit overrides.
    checks = sc.run_selfcheck(
        app,
        screen_size=(1920, 1080),
        ocr_languages=["ru-RU"],
        game_info={"found": True, "source": "config"},
        market_probe=lambda: (True, "API отвечает (HTTP 200)"),
        aleca_reader=lambda path: {"ok": 1},
        data_dir=kwargs["data_dir"],
    )
    assert app.status_calls == 1
    assert all(c["level"] == "ok" for c in checks), checks
    # No PII / user paths leaked into any rendered text.
    blob = "\n".join(f"{c['title']} {c['detail']} {c['hint']}" for c in checks)
    assert str(tmp_path) not in blob
    for env_key in ("USERNAME", "USER", "HOME", "USERPROFILE"):
        value = os.environ.get(env_key)
        if value and len(value) > 3 and value.lower() not in {"user", "root"}:
            assert value.lower() not in blob.lower(), env_key
    assert "http://" not in blob.lower() and "https://" not in blob.lower()
    assert "warframe.market/" not in blob.lower()


# ---------------------------------------------------------------------------
# Individual checks
# ---------------------------------------------------------------------------
def test_check_catalog():
    ok = sc.check_catalog(_FakeCatalog(items=4009, rewards=618))
    assert ok["level"] == "ok"
    assert "4009" in ok["detail"] and "618" in ok["detail"]
    assert sc.check_catalog(None)["level"] == "fail"
    assert sc.check_catalog(_FakeCatalog(items=0, rewards=0))["level"] == "fail"
    assert sc.check_catalog(_FakeCatalog(fail=True))["level"] == "fail"
    # Explicit counts override the DB.
    assert sc.check_catalog(None, counts=(10, 5))["level"] == "ok"
    assert sc.check_catalog(None, counts=(10, 0))["level"] == "fail"


def test_check_data_dir(tmp_path):
    ok = sc.check_data_dir(tmp_path / "new-data")
    assert ok["level"] == "ok"
    assert (tmp_path / "new-data").is_dir()
    assert (tmp_path / "new-data" / "logs").is_dir()
    bad = tmp_path / "a-file"
    bad.write_text("x", encoding="utf-8")
    res = sc.check_data_dir(bad)
    assert res["level"] == "fail"
    assert "запис" in res["detail"].lower() or "OSError" in res["detail"]
    assert str(tmp_path) not in res["detail"]


def test_check_screen_supported_reference_and_1080p():
    ref = sc.check_screen((2560, 1440))
    assert ref["level"] == "ok"
    assert "2560×1440" in ref["detail"] and "эталонное" in ref["detail"]
    hd = sc.check_screen((1920, 1080))
    assert hd["level"] == "ok"
    assert "1920×1080" in hd["detail"]
    # Unknown size → warn, never crash.
    for bad in ((0, 0), (-1, 5), "junk", (640,)):
        assert sc.check_screen(bad)["level"] == "warn"


def test_check_screen_unsupported_layout(monkeypatch):
    from havvframe.vision.screen import ScreenLayout

    monkeypatch.setattr(
        ScreenLayout,
        "for_size",
        classmethod(
            lambda cls, w, h, **kw: SimpleNamespace(
                supported=False, warning="aspect 3440x1440 is not 16:9", is_reference=False
            )
        ),
    )
    res = sc.check_screen((3440, 1440))
    assert res["level"] == "warn"
    assert res["ok"] is False
    assert "3440×1440" in res["detail"] and "16:9" in res["detail"]
    assert res["hint"]

    monkeypatch.setattr(
        ScreenLayout,
        "for_size",
        classmethod(lambda cls, w, h, **kw: (_ for _ in ()).throw(RuntimeError("boom"))),
    )
    res2 = sc.check_screen((2560, 1440))
    assert res2["level"] == "warn"
    assert "RuntimeError" in res2["detail"]


def test_check_ocr():
    assert sc.check_ocr(["ru-RU", "en-US"], tesseract_available=False)["level"] == "ok"
    assert sc.check_ocr(["ru"], tesseract_available=False)["level"] == "ok"
    assert sc.check_ocr(["en-US", "de-DE"], tesseract_available=False)["level"] == "fail"
    miss = sc.check_ocr([], tesseract_available=False)
    assert miss["level"] == "fail" and "нет" in miss["detail"]
    assert "Русский" in miss["hint"]
    # no Windows ru-RU OCR, but the bundled Tesseract fallback is usable
    fb = sc.check_ocr(["en-US"], tesseract_available=True)
    assert fb["level"] == "ok" and "Tesseract" in fb["detail"]


def test_check_game_path():
    ok = sc.check_game_path({"found": True, "source": "config", "game_dir": r"C:\Users\Alice\Warframe"})
    assert ok["level"] == "ok"
    assert "указана в настройках" in ok["detail"]
    assert "Alice" not in ok["detail"] and "Alice" not in ok["hint"]
    auto = sc.check_game_path({"found": True, "source": "steam_library"})
    assert auto["level"] == "ok" and "Steam" in auto["detail"]
    miss = sc.check_game_path({"found": False})
    assert miss["level"] == "warn" and "не найдена" in miss["detail"]

    import havvframe.launcher as launcher

    orig = launcher.find_warframe

    def boom(*a, **k):
        raise RuntimeError("registry exploded")

    launcher.find_warframe = boom
    try:
        res = sc.check_game_path(None, config=AppConfig(game_dir=r"D:\Warframe"))
        assert res["level"] == "warn"
        assert "RuntimeError" in res["detail"]
    finally:
        launcher.find_warframe = orig


def test_check_ee_log(tmp_path):
    present = tmp_path / "EE.log"
    present.write_text("x", encoding="utf-8")
    missing = tmp_path / "missing.log"
    cfg_on = AppConfig(overlay_enabled=True)
    cfg_off = AppConfig(overlay_enabled=False)

    ok = sc.check_ee_log(
        ee_log_file=present,
        status={"ee_log": {"running": True, "dbwin": True}},
        config=cfg_on,
    )
    assert ok["level"] == "ok"

    no_file = sc.check_ee_log(ee_log_file=missing, status={}, config=cfg_on)
    assert no_file["level"] == "warn" and "не найден" in no_file["detail"]
    assert "Повторить" in no_file["hint"]

    not_watched = sc.check_ee_log(
        ee_log_file=present, status={"ee_log": {"running": False}}, config=cfg_on
    )
    assert not_watched["level"] == "fail"
    assert "наблюдатель не запущен" in not_watched["detail"]
    assert "перезапусти" in not_watched["hint"].lower()

    off = sc.check_ee_log(ee_log_file=present, status={"ee_log": {"running": False}}, config=cfg_off)
    assert off["level"] == "warn" and "выключен" in off["detail"]

    running_no_file = sc.check_ee_log(
        ee_log_file=missing, status={"ee_log": {"running": True}}, config=cfg_on
    )
    assert running_no_file["level"] == "warn" and "ещё не создан" in running_no_file["detail"]


def test_check_dbwin():
    cfg_on = AppConfig(overlay_enabled=True)
    ok = sc.check_dbwin(status={"ee_log": {"dbwin": True}}, config=cfg_on)
    assert ok["level"] == "ok"
    warn = sc.check_dbwin(status={"ee_log": {"dbwin": False}}, config=cfg_on)
    assert warn["level"] == "warn"
    assert "EE.log" in warn["detail"]
    assert "DBWIN" in warn["hint"]
    off = sc.check_dbwin(status={}, config=AppConfig(overlay_enabled=False))
    assert off["level"] == "warn" and "выключен" in off["detail"]


def test_check_alecaframe(tmp_path):
    missing = sc.check_alecaframe(tmp_path / "lastData.dat", status={})
    assert missing["level"] == "warn"
    assert "пометок" in missing["detail"]
    assert "AlecaFrame" in missing["hint"]

    path = tmp_path / "lastData.dat"
    path.write_bytes(b"cipher")
    status_on = {"aleca": {"running": True}}
    status_off = {"aleca": {"running": False}}

    ok = sc.check_alecaframe(path, reader=lambda p: {"InventoryJson": "{}"}, status=status_on)
    assert ok["level"] == "ok"
    assert "пометки" in ok["detail"]

    not_watched = sc.check_alecaframe(path, reader=lambda p: {"x": 1}, status=status_off)
    assert not_watched["level"] == "warn" and "наблюдатель" in not_watched["detail"]

    def broken(p):
        raise ValueError("bad padding")

    bad = sc.check_alecaframe(path, reader=broken, status=status_on)
    assert bad["level"] == "warn"
    assert "ValueError" in bad["detail"] and "не читается" in bad["detail"]
    assert "пометок" in bad["detail"]

    empty = sc.check_alecaframe(path, reader=lambda p: {}, status=status_on)
    assert empty["level"] == "warn" and "пуст" in empty["detail"]

    # The real decryptor on a non-AlecaFrame file fails softly (never raises).
    real = sc.check_alecaframe(path, status=status_on)
    assert real["level"] == "warn"
    assert "lastData.dat" not in real["detail"]


def test_check_market_with_injected_probe():
    ok = sc.check_market(lambda: (True, "API отвечает (HTTP 200)"))
    assert ok["level"] == "ok" and "API" in ok["detail"]
    warn = sc.check_market(lambda: (False, "таймаут 5 с"))
    assert warn["level"] == "warn" and "таймаут" in warn["detail"]
    assert warn["hint"]

    def boom():
        raise RuntimeError("probe crashed")

    crashed = sc.check_market(boom)
    assert crashed["level"] == "warn" and "RuntimeError" in crashed["detail"]


class _FakeResponse:
    def __init__(self, status=200, payload=None, json_exc=None):
        self.status_code = status
        self._payload = payload
        self._json_exc = json_exc

    def json(self):
        if self._json_exc is not None:
            raise self._json_exc
        return self._payload


class _FakeSession:
    def __init__(self, response=None, exc=None):
        self.response = response
        self.exc = exc
        self.calls: list[dict] = []
        self.closed = False

    def get(self, url, headers=None, timeout=None):
        self.calls.append({"url": url, "headers": headers, "timeout": timeout})
        if self.exc is not None:
            raise self.exc
        return self.response

    def close(self):
        self.closed = True


def test_probe_market_success_and_errors():
    ok_payload = {"data": {"sell": [{"platinum": 2, "user": {"status": "online"}}]}}
    sess = _FakeSession(response=_FakeResponse(200, ok_payload))
    ok, detail = sc.probe_market(3.5, session=sess)
    assert ok is True and "HTTP 200" in detail
    assert sess.calls and "lex_prime_blueprint" in sess.calls[0]["url"]
    assert sess.calls[0]["timeout"] == 3.5
    assert sess.calls[0]["headers"]["Language"] == "ru"
    assert sess.calls[0]["headers"]["Platform"] == "pc"
    assert not sess.closed  # caller-owned session is not closed

    cases = [
        (_FakeResponse(200, {}, None), "неожиданный формат"),
        (_FakeResponse(200, None, ValueError("bad json")), "некорректный ответ"),
        (_FakeResponse(429, {}), "429"),
        (_FakeResponse(503, {}), "503"),
        (_FakeResponse(403, {}), "403"),
    ]
    for resp, expected in cases:
        ok, detail = sc.probe_market(1.0, session=_FakeSession(response=resp))
        assert ok is False and expected in detail, (expected, detail)
        assert "warframe.market" not in detail.lower() and "http://" not in detail.lower()

    class _Timeout(Exception):
        pass

    _Timeout.__name__ = "ReadTimeout"
    ok, detail = sc.probe_market(2, session=_FakeSession(exc=_Timeout("slow")))
    assert ok is False and "таймаут" in detail and "2" in detail

    ok, detail = sc.probe_market(2, session=_FakeSession(exc=ConnectionError("down")))
    assert ok is False and "нет соединения" in detail and "ConnectionError" in detail
    # Details never contain URLs.
    assert "warframe.market" not in detail


def test_market_probe_skipped_when_disabled(tmp_path):
    kwargs = _good_run_kwargs(tmp_path)
    kwargs["market_probe"] = None
    checks = sc.run_selfcheck(check_market_enabled=False, **kwargs)
    assert [c["id"] for c in checks] == ALL_IDS[:-1]
    assert "market" not in {c["id"] for c in checks}
