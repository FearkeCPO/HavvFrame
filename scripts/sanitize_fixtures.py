#!/usr/bin/env python3
"""Reproducible anonymisation of HavvFrame test fixtures and public screenshots.

The private originals live in ``research/archive/fixtures_raw/`` (never committed).
This script rebuilds every public fixture from those originals, so the result is
deterministic and can be re-run after the originals change:

    .venv\\Scripts\\python.exe scripts\\sanitize_fixtures.py            # rebuild everything
    .venv\\Scripts\\python.exe scripts\\sanitize_fixtures.py --check    # audit only, no writes

What is sanitised
-----------------
``assets/fixtures/inventory_real_snapshot.json``
    Rebuilt from an explicit **allowlist** of inventory sections and row fields:

    * stack sections:     ``ItemType`` + ``ItemCount`` (counts preserved exactly);
    * equipment sections: ``ItemType``, ``ItemId`` (fake oid), ``XP``;
    * ``XPInfo``:          ``ItemType``, ``XP``;
    * ``PendingRecipes``: ``ItemType``, ``ItemId`` (fake oid), ``CompletionDate``;
    * ``Upgrades``:        ``ItemType``, ``ItemId`` (fake oid);
    * ``RawUpgrades``:     ``ItemType``, ``ItemCount``;
    * currencies + ``LastInventorySync`` (fake oid) + ``PlayerLevel`` + a fixed
      fake ``Created`` date.

    Everything else is dropped: ``GuildId``, ``EmailItems``, loadout presets and
    their names, custom item names (Railjack/pets/kuva weapons), mailbox, trades,
    clan/alliance, dialogue/Nemesis history, crew, settings, purchase history,
    account flags, etc.  Every ``$oid`` is replaced by
    ``f1 + sha256("havvframe-fixture-v1:" + old_oid)[:22]`` (24 hex chars, unique,
    deterministic, not reversible without the original).  The fake prefix makes
    the script idempotent: already-fake ids are kept as-is.

``assets/fixtures/reward_user_0324.png``, ``reward_live_R1.jpg``, ``reward_live_R2.jpg``
    Player nicknames are pixelated + blurred in the name band (y 648-825 at
    2560x1440, fully outside the OCR ROI y 540-622), in the left squad overlay
    (x 0-320, y 495-595) and in the bottom-left chat tabs (x 0-520, y 1400-1440).
    The reward-name rows are never touched, so OCR tests stay 4/4.

``docs/screenshots/`` (public README images)
    ``hud_demo.png``    from ``docs/dev/hud_demo_final.png`` with the three player
                        name boxes, the left overlay and the chat tabs blurred
                        (HUD plates/caption are left intact);
    ``hud_live.png``    from ``docs/dev/hud_live_0420_postfix.png`` (the live frame
                        has no visible nicknames: HUD covers the name row, the left
                        overlay and chat tabs are absent); re-encoded as real PNG;
    ``main_window.png`` crop of the HavvFrame window from ``docs/dev/ui_main_window.png``
                        (the rest of that desktop screenshot — chat, taskbar, other
                        apps — is NOT published).

Exit codes: 0 = ok, 1 = audit/rebuild problem.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any, Iterable

from PIL import Image, ImageFilter

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "assets" / "fixtures"
RAW_ARCHIVE = ROOT / "research" / "archive" / "fixtures_raw"
PUBLIC_SHOTS = ROOT / "docs" / "screenshots"
DEV = ROOT / "docs" / "dev"

INVENTORY_NAME = "inventory_real_snapshot.json"
REWARD_SHOTS = ("reward_user_0324.png", "reward_live_R1.jpg", "reward_live_R2.jpg")

# ---------------------------------------------------------------------------
# Inventory allowlist (keep in sync with src/havvframe/inventory/normalizer.py)
# ---------------------------------------------------------------------------
STACK_SECTIONS = (
    "MiscItems",
    "Recipes",
    "Consumables",
    "LevelKeys",
    "FlavourItems",
    "FusionTreasures",
    "CrewShipAmmo",
)
EQUIPMENT_SECTIONS = (
    "Suits",
    "LongGuns",
    "Pistols",
    "Melee",
    "Sentinels",
    "SentinelWeapons",
    "SpaceSuits",
    "SpaceGuns",
    "SpaceMelee",
    "MechSuits",
    "SpecialItems",
    "OperatorAmps",
    "OperatorSuits",
    "CrewShips",
    "CrewShipHarnesses",
    "CrewShipWeapons",
    "CrewShipSalvagedWeapons",
    "DataKnives",
    "DrifterMelee",
    "Horses",
    "KubrowPets",
    "MoaPets",
    "Scoops",
    "Ships",
    "Motorcycles",
)
CURRENCY_FIELDS = ("RegularCredits", "PremiumCredits", "PremiumCreditsFree")
SCALAR_META_FIELDS = ("PlayerLevel",)
#: Fixed replacement for the account-creation timestamp (2024-01-01T00:00:00Z).
FAKE_CREATED = {"$date": {"$numberLong": "1704067200000"}}
#: Keys that must never appear in the public fixture (audit guard).
FORBIDDEN_KEYS = (
    "GuildId", "EmailItems", "LoadOutPresets", "OperatorLoadOuts", "SpectreLoadouts",
    "PendingSpectreLoadouts", "KahlLoadOuts", "AdultOperatorLoadOuts", "Mailbox",
    "PendingTrades", "PurchaseHistory", "DialogueHistory", "NemesisHistory",
    "CrewMembers", "TauntHistory", "Settings", "CurrentLoadOutIds", "ItemName",
    "SubscribedToEmails", "SubscribedToEmailsPersonalized", "HWIDProtectEnabled",
    "LastRegionPlayed", "ActiveAvatarImageType", "TitleType", "StoryModeChoice",
)

OID_SALT = "havvframe-fixture-v1:"
FAKE_OID_PREFIX = "f1"
_OID_RE = re.compile(r"^[0-9a-f]{24}$")
_HEX24_RE = re.compile(r"(?<![0-9a-fA-F])[0-9a-fA-F]{24}(?![0-9a-fA-F])")


def is_fake_oid(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 24
        and value.startswith(FAKE_OID_PREFIX)
        and _OID_RE.match(value) is not None
    )


def fake_oid(oid: str, *, _seen: set[str] | None = None) -> str:
    """Deterministic non-reversible stand-in for a 24-hex Mongo object id."""
    if is_fake_oid(oid):
        return oid
    return FAKE_OID_PREFIX + hashlib.sha256((OID_SALT + oid).encode("utf-8")).hexdigest()[:22]


def _fake_oid_field(row: dict[str, Any]) -> dict[str, str] | None:
    value = row.get("ItemId")
    if isinstance(value, dict) and isinstance(value.get("$oid"), str) and value["$oid"]:
        return {"$oid": fake_oid(value["$oid"])}
    if isinstance(value, str) and value:
        return {"$oid": fake_oid(value)}
    return None


def _stack_row(row: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(row, dict) or not isinstance(row.get("ItemType"), str):
        return None
    out: dict[str, Any] = {"ItemType": row["ItemType"]}
    if "ItemCount" in row:
        out["ItemCount"] = row["ItemCount"]
    return out


def _equipment_row(row: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(row, dict) or not isinstance(row.get("ItemType"), str):
        return None
    out: dict[str, Any] = {"ItemType": row["ItemType"]}
    oid = _fake_oid_field(row)
    if oid is not None:
        out["ItemId"] = oid
    if "XP" in row:
        out["XP"] = row["XP"]
    return out


def _xp_row(row: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(row, dict) or not isinstance(row.get("ItemType"), str):
        return None
    return {"ItemType": row["ItemType"], "XP": row.get("XP", 0)}


def _pending_row(row: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(row, dict) or not isinstance(row.get("ItemType"), str):
        return None
    out: dict[str, Any] = {"ItemType": row["ItemType"]}
    oid = _fake_oid_field(row)
    if oid is not None:
        out["ItemId"] = oid
    if "CompletionDate" in row:
        out["CompletionDate"] = row["CompletionDate"]
    return out


def _upgrade_row(row: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(row, dict) or not isinstance(row.get("ItemType"), str):
        return None
    out: dict[str, Any] = {"ItemType": row["ItemType"]}
    oid = _fake_oid_field(row)
    if oid is not None:
        out["ItemId"] = oid
    return out


def _raw_upgrade_row(row: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(row, dict) or not isinstance(row.get("ItemType"), str):
        return None
    out: dict[str, Any] = {"ItemType": row["ItemType"]}
    if "ItemCount" in row:
        out["ItemCount"] = row["ItemCount"]
    return out


_ROW_BUILDERS = {
    **{name: _stack_row for name in STACK_SECTIONS},
    **{name: _equipment_row for name in EQUIPMENT_SECTIONS},
    "XPInfo": _xp_row,
    "PendingRecipes": _pending_row,
    "Upgrades": _upgrade_row,
    "RawUpgrades": _raw_upgrade_row,
}
#: Top-level key order of the sanitised output (stable, readable).
TOP_ORDER = (
    "LastInventorySync",
    "Created",
    "PlayerLevel",
    *CURRENCY_FIELDS,
    *STACK_SECTIONS,
    *EQUIPMENT_SECTIONS,
    "XPInfo",
    "PendingRecipes",
    "Upgrades",
    "RawUpgrades",
)


def _unwrap(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict) and "InventoryJson" in raw:
        inner = raw["InventoryJson"]
        if isinstance(inner, str):
            inner = json.loads(inner)
        if isinstance(inner, dict):
            return inner
    return raw


def sanitize_inventory(raw: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return ``(sanitised_payload, stats)``.  Never mutates *raw*."""
    raw = _unwrap(raw)
    if not isinstance(raw, dict):
        raise ValueError("inventory payload must be a JSON object")
    out: dict[str, Any] = {}
    dropped: list[str] = []
    for key in TOP_ORDER:
        if key not in raw:
            continue
        value = raw[key]
        if key == "LastInventorySync":
            oid = None
            if isinstance(value, dict) and isinstance(value.get("$oid"), str):
                oid = value["$oid"]
            elif isinstance(value, str):
                oid = value
            if oid:
                out[key] = {"$oid": fake_oid(oid)}
        elif key == "Created":
            out[key] = json.loads(json.dumps(FAKE_CREATED))
        elif key == "PlayerLevel" or key in CURRENCY_FIELDS:
            if isinstance(value, (int, float, bool)) or value is None:
                out[key] = value
        else:
            builder = _ROW_BUILDERS[key]
            rows_in = value if isinstance(value, list) else []
            rows_out = [r for r in (builder(r) for r in rows_in) if r is not None]
            out[key] = rows_out
    for key in raw:
        if key not in TOP_ORDER:
            dropped.append(key)
    stats = {
        "top_level_keys_raw": len(raw),
        "top_level_keys_public": len(out),
        "dropped_top_level_keys": len(dropped),
        "sections": {
            k: (len(v) if isinstance(v, list) else v)
            for k, v in out.items()
            if isinstance(v, list)
        },
        "currencies": {k: out.get(k) for k in ("RegularCredits", "PremiumCredits", "PremiumCreditsFree")},
        "last_sync_oid": (out.get("LastInventorySync") or {}).get("$oid"),
    }
    return out, stats


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# ---------------------------------------------------------------------------
# Screenshots
# ---------------------------------------------------------------------------
def blur_box(im: Image.Image, box: tuple[int, int, int, int], *, block: int = 12, radius: float = 9.0) -> None:
    """Irreversibly pixelate + blur one rectangle (in place).  Text must be unreadable."""
    x0, y0, x1, y1 = box
    region = im.crop((x0, y0, x1, y1))
    w, h = region.size
    small = region.resize((max(2, w // block), max(2, h // block)), Image.Resampling.BILINEAR)
    big = small.resize((w, h), Image.Resampling.BILINEAR).filter(ImageFilter.GaussianBlur(radius=radius))
    im.paste(big, (x0, y0))


#: Reward fixtures (2560x1440): full name band + squad overlay + chat tabs.
REWARD_BLUR_BOXES = (
    (0, 648, 2560, 825),   # reward columns' player names (incl. 4-player stack) - OCR ROI ends at y=622
    (0, 495, 320, 595),    # left squad overlay nicknames / clan tag
    (0, 1400, 520, 1440),  # bottom-left chat tab nicknames
)
#: docs/screenshots/hud_demo.png: trim the base screenshot's nicknames, keep HUD plates/caption.
HUD_DEMO_BLUR_BOXES = (
    (1008, 660, 1238, 730),  # 2nd column nicknames (incl. the second line above the plate)
    (1335, 660, 1552, 704),  # 3rd column nickname
    (1665, 660, 1892, 704),  # 4th column nickname
    (0, 495, 320, 595),      # left squad overlay
    (0, 1400, 520, 1440),    # bottom-left chat tabs
)
#: docs/dev/ui_main_window.png is a full desktop screenshot; publish only the app window.
MAIN_WINDOW_CROP = (970, 406, 1580, 956)


def _save_png(im: Image.Image, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path, format="PNG", optimize=True)


def _save_jpeg(im: Image.Image, path: Path, quality: int = 92) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path, format="JPEG", quality=quality, subsampling=0, optimize=True)


def ensure_raw_archive() -> list[Path]:
    """Copy the private originals into research/archive/fixtures_raw/ once."""
    RAW_ARCHIVE.mkdir(parents=True, exist_ok=True)
    names = [INVENTORY_NAME, *REWARD_SHOTS]
    out = []
    for name in names:
        src = FIXTURES / name
        dst = RAW_ARCHIVE / name
        if not dst.exists():
            if not src.exists():
                raise FileNotFoundError(f"neither raw backup nor asset exists: {src}")
            shutil.copy2(src, dst)
            print(f"[backup] {src.relative_to(ROOT)} -> {dst.relative_to(ROOT)}")
        out.append(dst)
    # checksum manifest of the private originals (never committed)
    lines = [f"{_sha256(p)}  {p.name}" for p in sorted(out)]
    (RAW_ARCHIVE / "SHA256SUMS.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out


def sanitize_inventory_file() -> dict[str, Any]:
    raw_path = RAW_ARCHIVE / INVENTORY_NAME
    if not raw_path.exists():
        raise FileNotFoundError(
            f"raw inventory is missing: {raw_path}. It is intentionally not in git; "
            "restore the private original into research/archive/fixtures_raw/ first."
        )
    raw = json.loads(raw_path.read_text(encoding="utf-8"))
    out, stats = sanitize_inventory(raw)
    text = json.dumps(out, ensure_ascii=False, separators=(", ", ": "))
    (FIXTURES / INVENTORY_NAME).write_text(text + "\n", encoding="utf-8")
    print(
        f"[inventory] {raw_path.name} -> assets/fixtures/{INVENTORY_NAME} "
        f"({len(text) + 1} bytes, {stats['top_level_keys_raw']} -> {stats['top_level_keys_public']} top-level keys)"
    )
    return stats


def sanitize_reward_screenshots() -> None:
    for name in REWARD_SHOTS:
        raw_path = RAW_ARCHIVE / name
        if not raw_path.exists():
            raise FileNotFoundError(f"raw screenshot is missing: {raw_path}")
        im = Image.open(raw_path).convert("RGB")
        for box in REWARD_BLUR_BOXES:
            blur_box(im, box)
        dst = FIXTURES / name
        if dst.suffix.lower() == ".png":
            _save_png(im, dst)
        else:
            _save_jpeg(im, dst)
        print(f"[screenshot] {name}: nicknames blurred, OCR ROI untouched ({im.size[0]}x{im.size[1]})")


def build_public_screenshots() -> None:
    PUBLIC_SHOTS.mkdir(parents=True, exist_ok=True)
    demo_src = DEV / "hud_demo_final.png"
    if demo_src.exists():
        im = Image.open(demo_src).convert("RGB")
        for box in HUD_DEMO_BLUR_BOXES:
            blur_box(im, box)
        _save_png(im, PUBLIC_SHOTS / "hud_demo.png")
        print("[public] docs/screenshots/hud_demo.png <- docs/dev/hud_demo_final.png (names blurred)")
    else:
        print(f"[warn] {demo_src.relative_to(ROOT)} missing; docs/screenshots/hud_demo.png left as-is")
    live_src = DEV / "hud_live_0420_postfix.png"
    if live_src.exists():
        im = Image.open(live_src).convert("RGB")
        _save_png(im, PUBLIC_SHOTS / "hud_live.png")
        print("[public] docs/screenshots/hud_live.png <- docs/dev/hud_live_0420_postfix.png (no visible nicknames)")
    else:
        print(f"[warn] {live_src.relative_to(ROOT)} missing; docs/screenshots/hud_live.png left as-is")
    ui_src = DEV / "ui_main_window.png"
    if ui_src.exists():
        im = Image.open(ui_src).convert("RGB").crop(MAIN_WINDOW_CROP)
        _save_png(im, PUBLIC_SHOTS / "main_window.png")
        print("[public] docs/screenshots/main_window.png <- app-window crop of docs/dev/ui_main_window.png")
    else:
        print(f"[warn] {ui_src.relative_to(ROOT)} missing; docs/screenshots/main_window.png left as-is")


# ---------------------------------------------------------------------------
# Audit
# ---------------------------------------------------------------------------
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
WINDOWS_USER_RE = re.compile(r"[A-Za-z]:\\Users\\[^\\\s\"']+", re.IGNORECASE)


def audit_inventory() -> list[str]:
    problems: list[str] = []
    path = FIXTURES / INVENTORY_NAME
    if not path.exists():
        return [f"{path.relative_to(ROOT)} is missing"]
    text = path.read_text(encoding="utf-8")
    try:
        data = json.loads(text)
    except ValueError as exc:
        return [f"inventory fixture is not valid JSON: {exc}"]
    if not isinstance(data, dict):
        return ["inventory fixture is not a JSON object"]
    for key in data:
        if key not in TOP_ORDER:
            problems.append(f"unexpected top-level key in public fixture: {key!r}")
    for key in FORBIDDEN_KEYS:
        if key in data:
            problems.append(f"forbidden PII key present: {key!r}")
    # every $oid must be a deterministic fake; no raw-looking 24-hex ids anywhere
    for match in re.finditer(r'"\$oid"\s*:\s*"([^"]*)"', text):
        if not is_fake_oid(match.group(1)):
            problems.append(f"non-fake $oid in public fixture: {match.group(1)[:8]}...")
    for match in _HEX24_RE.finditer(text):
        token = match.group(0)
        if not (token.startswith(FAKE_OID_PREFIX) and _OID_RE.match(token)):
            problems.append(f"raw-looking 24-hex token in public fixture: {token[:8]}...")
    if "ItemName" in text:
        problems.append("custom ItemName values present in public fixture")
    if EMAIL_RE.search(text):
        problems.append("email-like string in public fixture")
    if not data.get("LastInventorySync", {}).get("$oid"):
        problems.append("LastInventorySync.$oid missing")
    # counts must match what the raw original produces (if the private archive is present)
    raw_path = RAW_ARCHIVE / INVENTORY_NAME
    if raw_path.exists():
        raw = json.loads(raw_path.read_text(encoding="utf-8"))
        expected, stats = sanitize_inventory(raw)
        if expected != data:
            problems.append(
                "public fixture differs from a fresh sanitisation of research/archive/fixtures_raw "
                "(re-run scripts/sanitize_fixtures.py)"
            )
        raw_oids = set(re.findall(r'"\$oid"\s*:\s*"([^"]+)"', raw_path.read_text(encoding="utf-8")))
        leaked = [oid for oid in raw_oids if oid and oid in text]
        if leaked:
            problems.append(f"{len(leaked)} raw $oid value(s) still present in public fixture")
    return problems


def audit_images() -> list[str]:
    problems: list[str] = []
    for name in REWARD_SHOTS:
        p = FIXTURES / name
        if not p.exists():
            problems.append(f"missing reward fixture: {name}")
            continue
        try:
            with Image.open(p) as im:
                if im.size != (2560, 1440):
                    problems.append(f"{name}: unexpected size {im.size} (want 2560x1440)")
        except Exception as exc:  # noqa: BLE001
            problems.append(f"{name}: unreadable image ({exc})")
    for name in ("hud_demo.png", "hud_live.png", "main_window.png"):
        p = PUBLIC_SHOTS / name
        if not p.exists():
            problems.append(f"missing public screenshot: docs/screenshots/{name}")
            continue
        try:
            with Image.open(p) as im:
                if im.format != "PNG":
                    problems.append(f"docs/screenshots/{name}: format {im.format} != PNG")
        except Exception as exc:  # noqa: BLE001
            problems.append(f"docs/screenshots/{name}: unreadable ({exc})")
    # the raw archive must never be inside assets/docs
    for stray in ("inventory_real_snapshot.json", "reward_user_0324.png", "reward_live_R1.jpg", "reward_live_R2.jpg"):
        if (PUBLIC_SHOTS.parent / stray).exists():
            problems.append(f"raw fixture leaked into docs/: {stray}")
    return problems


def audit_text_files() -> list[str]:
    """Generic PII patterns in the files that are meant to be public."""
    problems: list[str] = []
    terms_file = ROOT / "research" / "archive" / "pii_terms.local.txt"
    local_terms: list[str] = []
    if terms_file.exists():
        local_terms = [
            line.strip()
            for line in terms_file.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.startswith("#")
        ]
    public_globs = [
        "README.md", "LICENSE", "CHANGELOG.md", "CREDITS.md", "THIRD_PARTY.md",
        "docs/PUBLISHING.md", "docs/SAFETY.md", "docs/architecture.md",
        "scripts/*.py", "scripts/*.ps1", "installer/*", ".github/workflows/*",
    ]
    for pattern in public_globs:
        for path in sorted(ROOT.glob(pattern)):
            if not path.is_file():
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            rel = path.relative_to(ROOT).as_posix()
            for term in local_terms:
                if term.lower() in text.lower():
                    problems.append(f"{rel}: local PII term {term[:3]}... found")
            if WINDOWS_USER_RE.search(text):
                problems.append(f"{rel}: Windows user path found ({WINDOWS_USER_RE.search(text).group(0)[:12]}...)")
            # emails are allowed only in LICENSE/CREDITS placeholders; none expected
            for m in EMAIL_RE.finditer(text):
                problems.append(f"{rel}: email-like string found ({m.group(0)[:4]}...)")
    return problems


def run_check() -> int:
    problems = audit_inventory() + audit_images() + audit_text_files()
    if problems:
        print("[FAIL] audit found problems:")
        for p in problems:
            print("  -", p)
        return 1
    print("[OK] fixture audit passed: inventory allowlisted + fake oids, screenshots present, public text clean")
    return 0


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="audit only; do not write anything")
    parser.add_argument("--inventory-only", action="store_true", help="only rebuild the inventory JSON")
    parser.add_argument("--screenshots-only", action="store_true", help="only rebuild public docs/screenshots")
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.check:
        return run_check()

    ensure_raw_archive()
    if not args.screenshots_only:
        sanitize_inventory_file()
        sanitize_reward_screenshots()
    if not args.inventory_only:
        build_public_screenshots()
    problems = audit_inventory() + audit_images()
    if problems:
        print("[FAIL] post-build audit:")
        for p in problems:
            print("  -", p)
        return 1
    print("[OK] fixtures sanitised; run: .venv\\Scripts\\python.exe -m pytest tests/core tests/vision -q")
    return 0


if __name__ == "__main__":
    sys.exit(main())
