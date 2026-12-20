"""v0.1.1 config additions: HUD offset fields + tolerant loading/round-trip."""
from __future__ import annotations

import json

from havvframe.core.config import (
    HUD_OFFSET_MAX,
    HUD_OFFSET_MIN,
    AppConfig,
    clamp_hud_offset,
    load_config,
    save_config,
)


def test_hud_offset_defaults_are_zero():
    cfg = AppConfig()
    assert cfg.hud_offset_x == 0
    assert cfg.hud_offset_y == 0


def test_new_fields_roundtrip(tmp_path):
    path = tmp_path / "config.json"
    cfg = AppConfig(
        crossplay=True,
        overlay_enabled=False,
        game_dir=r"D:\Games\Warframe",
        hud_offset_x=40,
        hud_offset_y=-25,
    )
    save_config(cfg, path)
    loaded = load_config(path)
    assert loaded == cfg
    assert loaded.hud_offset_x == 40
    assert loaded.hud_offset_y == -25
    assert loaded.game_dir == r"D:\Games\Warframe"


def test_old_config_without_hud_fields_loads_defaults(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "crossplay": True,
                "overlay_enabled": True,
                "launch_mode": "direct",
                "inventory_source": "auto",
                "market_ttl_seconds": 45,
                "game_dir": "",
                "ee_log_path": "",
                "auto_launch": False,
                "demo_on_start": False,
            }
        ),
        encoding="utf-8",
    )
    cfg = load_config(path)
    assert cfg.crossplay is True
    assert cfg.hud_offset_x == 0
    assert cfg.hud_offset_y == 0


def test_hud_offsets_are_coerced_and_clamped(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps({"hud_offset_x": "15", "hud_offset_y": 99999, "crossplay": "true"}),
        encoding="utf-8",
    )
    cfg = load_config(path)
    assert cfg.hud_offset_x == 15
    assert cfg.hud_offset_y == HUD_OFFSET_MAX
    assert cfg.crossplay is True

    path.write_text(json.dumps({"hud_offset_x": -99999, "hud_offset_y": "oops"}), encoding="utf-8")
    cfg = load_config(path)
    assert cfg.hud_offset_x == HUD_OFFSET_MIN
    assert cfg.hud_offset_y == 0


def test_garbage_config_never_raises(tmp_path):
    path = tmp_path / "config.json"
    for raw in ("not json at all", "[]", '"str"', "null", '{"hud_offset_x": null}'):
        path.write_text(raw, encoding="utf-8")
        cfg = load_config(path)
        assert isinstance(cfg, AppConfig)
        assert cfg.hud_offset_x == 0
    # Missing file → defaults.
    assert load_config(tmp_path / "nope.json") == AppConfig()


def test_unknown_keys_ignored_and_types_kept_safe(tmp_path):
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps(
            {
                "unknown_setting": 1,
                "game_dir": r"  D:\Warframe  ",
                "market_ttl_seconds": "60",
                "launch_mode": 123,
                "crossplay": {"bad": "type"},
                "hud_offset_x": True,
            }
        ),
        encoding="utf-8",
    )
    cfg = load_config(path)
    assert not hasattr(cfg, "unknown_setting")
    assert cfg.game_dir == r"D:\Warframe"  # stripped
    assert cfg.market_ttl_seconds == 60
    assert cfg.launch_mode == "direct"  # invalid type → default
    assert cfg.crossplay is False  # invalid type → default
    assert cfg.hud_offset_x == 0  # bool is not a valid offset


def test_clamp_hud_offset():
    assert clamp_hud_offset(0) == 0
    assert clamp_hud_offset("12") == 12
    assert clamp_hud_offset(-12.9) == -12
    assert clamp_hud_offset(99999) == HUD_OFFSET_MAX
    assert clamp_hud_offset(-99999) == HUD_OFFSET_MIN
    assert clamp_hud_offset("bad", 7) == 7
    assert clamp_hud_offset(None, 7) == 7
    assert clamp_hud_offset(True, 7) == 7
