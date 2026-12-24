#!/usr/bin/env python3
"""Pre-release audit for the public HavvFrame repository / a staged build.

Checks:
  * the public inventory fixture is allowlisted, all ``$oid`` are deterministic
    fakes, and it matches a fresh sanitisation of the private raw backup;
  * required public files exist and the public screenshots are valid PNGs;
  * if this is a git repo: no private/build paths are tracked, required files are
    tracked, and tracked text files contain no local PII patterns;
  * if the local denylist ``research/archive/pii_terms.local.txt`` exists (it is
    private / not in git) its terms must not appear in public text files;
  * ``--scan-dir PATH``: audit a staged release folder (portable zip source) for
    banned paths and PII text before it is zipped / compiled into the installer.

Usage:
    .venv\\Scripts\\python.exe scripts\\check_release.py
    .venv\\Scripts\\python.exe scripts\\check_release.py --scan-dir build\\release_stage\\HavvFrame

Exit code 0 = clean, 1 = problems found. Warnings do not fail the release.
"""
from __future__ import annotations

import argparse
import fnmatch
import re
import subprocess
import sys
from pathlib import Path
from typing import Iterable

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import sanitize_fixtures as sf  # noqa: E402

# --- what must never be tracked / staged ------------------------------------
BANNED_PREFIXES = (
    "research/", "live/", "dist/", "build/", ".venv/", "docs/dev/", "docs/research/",
    "tests/_tmp/", "installer/Output/", "secrets/", "logs/",
)
BANNED_EXACT = {"docs/NEXT.md", "research/archive/fixtures_raw/inventory_real_snapshot.json"}
BANNED_GLOBS = ("*.exe", "*.msi", "*.zip", "*.7z", "*.log", "*.local.*", "*.pem", "*.key",
                "*.pfx", "*.p12", "*.cer", "*.crt", "*.kdbx")

REQUIRED = (
    "README.md", "LICENSE", "CREDITS.md", "THIRD_PARTY.md", "CHANGELOG.md", ".gitignore",
    "docs/PUBLISHING.md", "docs/SAFETY.md", "docs/architecture.md", "docs/ACCEPTANCE.md",
    "docs/screenshots/hud_demo.png", "docs/screenshots/hud_live.png", "docs/screenshots/main_window.png",
    "assets/fixtures/inventory_real_snapshot.json", "assets/fixtures/reward_user_0324.png",
    "assets/fixtures/reward_live_R1.jpg", "assets/fixtures/reward_live_R2.jpg",
    "assets/fixtures/ocr_live_ref_cells.json",
    "assets/havvframe_catalog.sqlite", "assets/havvframe_game_items.json.gz", "assets/havvframe.ico",
    "requirements.txt", "requirements-dev.txt", "pyproject.toml", "HavvFrame.spec", "build.ps1",
    "scripts/release.ps1", "scripts/sanitize_fixtures.py", "scripts/check_release.py",
    "scripts/install.ps1", "scripts/license_report.py", "installer/HavvFrame.iss",
    ".github/workflows/ci.yml",
)

TEXT_EXTS = {".md", ".txt", ".py", ".ps1", ".iss", ".yml", ".yaml", ".cmd", ".toml", ".json",
             ".spec", ".cfg", ".ini", ".bat", ".sh", ".gitignore", ".gitattributes"}
BINARY_EXTS = {".png", ".jpg", ".jpeg", ".ico", ".sqlite", ".exe", ".dll", ".pyd", ".zip", ".whl", ".gz"}

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+" + "@" + r"[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
WINDOWS_USER_RE = re.compile(r"[A-Za-z]:\\Users\\" + r"[^\\\s\"']+")
DRIVE_PATH_RE = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]:\\[^\s\"'`<>|]+")
ALLOWED_USER_NAMES = {"Alice", "Public", "Default", "<user>", "user", "username"}
#: Public copyright contacts in the bundled OFL font licences — licence text, not user PII.
#: (собираем без литерального «@», чтобы этот файл не флажил сам себя в PII-скане)
_AT = chr(64)
ALLOWED_EMAILS = {"oleg" + _AT + "pospelov.com", "lemonad" + _AT + "jovanny.ru",
                  "denis.masharov" + _AT + "gmail.com"}  # OFL-Forum
#: Synthetic / documented drive paths allowed in tests/docs. Everything else is a warning.
#: Written with forward slashes then normalised, so this audit file does not flag itself.
ALLOWED_DRIVE_PREFIXES = tuple(p.replace("/", "\\") for p in (
    "C:/Python311", "C:/Program", "C:/Windows", "C:/Users/Alice", "C:/Users/Public",
    "D:/Games", "D:/Warframe", "D:/Manual", "D:/caps",
))


def _read_text(path: Path) -> str | None:
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if b"\x00" in data[:4096]:
        return None
    return data.decode("utf-8", errors="replace")


def load_local_terms() -> list[str]:
    path = ROOT / "research" / "archive" / "pii_terms.local.txt"
    if not path.exists():
        return []
    return [line.strip() for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.startswith("#")]


def _scan_text(rel: str, text: str, terms: list[str], errors: list[str], warnings: list[str]) -> None:
    for term in terms:
        if term and term.lower() in text.lower():
            errors.append(f"{rel}: local PII term found ({term[:2]}…, len={len(term)})")
    for m in EMAIL_RE.finditer(text):
        # RFC 2606 / reserved documentation domains are synthetic test markers, not PII
        # (e.g. the PII_MARKER_EMAIL test strings in tests/core use the reserved .invalid TLD).
        domain = m.group(0).rsplit("@", 1)[-1].lower()
        if m.group(0).lower() in {e.lower() for e in ALLOWED_EMAILS}:
            continue  # 0.7.0: контакты авторов шрифтов в OFL-лицензиях (публичные, не PII)
        if domain.endswith(".invalid") or domain.endswith(".example") or domain in {
            "example.com", "example.org", "example.net",
        }:
            continue
        errors.append(f"{rel}: email-like string found ({m.group(0)[:3]}…)")
    for m in WINDOWS_USER_RE.finditer(text):
        user = m.group(0).split("\\")[-1]
        if user not in ALLOWED_USER_NAMES:
            errors.append(f"{rel}: Windows user path found ({m.group(0)[:12]}…)")
    for m in DRIVE_PATH_RE.finditer(text):
        value = m.group(0)
        if value.startswith(ALLOWED_DRIVE_PREFIXES) or "\\Users\\Alice" in value:
            continue
        warnings.append(f"{rel}: hardcoded drive path ({value[:24]})")


def _git(args: list[str]) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True,
                              encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        return None


def _is_banned(rel: str) -> bool:
    if rel in BANNED_EXACT:
        return True
    if any(rel.startswith(prefix) for prefix in BANNED_PREFIXES):
        return True
    return any(fnmatch.fnmatch(rel, pattern) for pattern in BANNED_GLOBS)


def audit_repo(errors: list[str], warnings: list[str]) -> None:
    terms = load_local_terms()
    is_git = (ROOT / ".git").exists()
    if is_git:
        listed = _git(["ls-files", "-z"])
        if listed is None or listed.returncode != 0:
            errors.append("git ls-files failed; cannot audit the index")
            tracked: list[str] = []
        else:
            tracked = [p for p in listed.stdout.split("\0") if p]
        for rel in tracked:
            if _is_banned(rel):
                errors.append(f"tracked private/build file: {rel}")
        missing = [rel for rel in REQUIRED if rel not in tracked]
        for rel in missing:
            errors.append(f"required public file is NOT tracked: {rel}")
        scan_files = [ROOT / rel for rel in tracked]
    else:
        warnings.append("not a git repository: tracked-file audit skipped (run after `git init` + `git add`)")
        for rel in REQUIRED:
            if not (ROOT / rel).exists():
                errors.append(f"required public file is missing: {rel}")
        scan_files = [ROOT / rel for rel in REQUIRED if (ROOT / rel).is_file()]
        scan_files += sorted(p for p in (ROOT / "scripts").glob("*") if p.is_file())
        scan_files += sorted(p for p in (ROOT / ".github" / "workflows").glob("*") if p.is_file())
    scanned = 0
    for path in scan_files:
        if not path.is_file():
            continue
        rel = path.relative_to(ROOT).as_posix()
        if _is_banned(rel):
            continue
        if path.suffix.lower() in BINARY_EXTS or path.name in BINARY_EXTS:
            continue
        text = _read_text(path)
        if text is None:
            continue
        scanned += 1
        _scan_text(rel, text, terms, errors, warnings)
    errors.extend(sf.audit_inventory())
    errors.extend(sf.audit_images())
    print(f"[check] repo: {'git index' if is_git else 'working tree'}, {scanned} text files scanned, "
          f"{len(terms)} local PII terms loaded")


def audit_stage(stage: Path, errors: list[str], warnings: list[str]) -> None:
    terms = load_local_terms()
    if not stage.is_dir():
        errors.append(f"stage dir does not exist: {stage}")
        return
    scanned = 0
    files = 0
    for path in sorted(stage.rglob("*")):
        if not path.is_file():
            continue
        files += 1
        rel = path.relative_to(stage).as_posix()
        lowered = "/" + rel.lower() + "/"
        for marker in ("/docs/dev/", "/research/", "/live/", "/tests/", "/docs/research/", "/.venv/", "/secrets/"):
            if marker in lowered:
                errors.append(f"stage: private folder leaked into release: {rel}")
                break
        if rel.startswith("_internal/"):
            # Third-party runtime (PyInstaller onedir): binaries, CA bundle, dist-info licenses
            # with upstream e-mail addresses. Not our text; embedded project assets are
            # hash-checked against the sanitised repo assets below instead.
            continue
        if re.search(r"\.local\.|\.pem$|\.key$|\.pfx$|\.p12$|\.crt$|\.kdbx$", rel, re.I):
            errors.append(f"stage: secret-like file leaked into release: {rel}")
        if path.suffix.lower() in BINARY_EXTS or path.suffix.lower() in {".jpg", ".jpeg", ".png", ".ico"}:
            continue
        text = _read_text(path)
        if text is None:
            continue
        scanned += 1
        _scan_text("stage/" + rel, text, terms, errors, warnings)
    # the staged docs must be the public ones
    for rel in ("README.md", "LICENSE", "CHANGELOG.md", "CREDITS.md", "THIRD_PARTY.md",
                "docs/SAFETY.md", "docs/ACCEPTANCE.md", "docs/PUBLISHING.md",
                "docs/screenshots/hud_demo.png", "docs/screenshots/hud_live.png",
                "docs/screenshots/main_window.png"):
        if not (stage / rel).is_file():
            errors.append(f"stage: public doc missing: {rel}")
    for rel in ("docs/dev/hud_demo_final.png", "docs/dev/hud_live_0420_postfix.png",
                "docs/dev/hud_selftest.json", "docs/NEXT.md"):
        if (stage / rel).exists():
            errors.append(f"stage: raw/internal doc must not be shipped: {rel}")
    # Embedded assets in the onedir bundle must be the sanitised/public repo copies
    # (a stale build could otherwise carry the unblurred demo screenshot).
    embedded = {
        "_internal/assets/fixtures/reward_user_0324.png": "assets/fixtures/reward_user_0324.png",
        "_internal/assets/havvframe_catalog.sqlite": "assets/havvframe_catalog.sqlite",
        "_internal/assets/havvframe_game_items.json.gz": "assets/havvframe_game_items.json.gz",
    }
    # 0.3.6: original currency icons (Platinum/Credits/Ducats/Endo) are bundled.
    for _cur in ("platinum", "credits", "ducats", "endo"):
        embedded[f"_internal/assets/ui/currency/{_cur}.png"] = f"assets/ui/currency/{_cur}.png"
    # 0.4.1: Warframe.Market logo mark (inventory highlight / sidebar / Market page).
    embedded["_internal/assets/ui/wfm_logo.png"] = "assets/ui/wfm_logo.png"
    # 0.6.3: рецепты крафта для LedgerX (craft inference).
    embedded["_internal/assets/recipes.json"] = "assets/recipes.json"
    # 0.8.0: шрифты OFL (Fira Sans / Exo 2 / Forum / Golos fallback) + иконки темы.
    for _extra in ("check.png", "chevron.png"):
        embedded[f"_internal/assets/ui/{_extra}"] = f"assets/ui/{_extra}"
    for _fp in sorted((ROOT / "assets" / "fonts").glob("*")):
        if _fp.is_file():
            embedded[f"_internal/assets/fonts/{_fp.name}"] = f"assets/fonts/{_fp.name}"
    # 0.4.10: WFCD relic tier art (Intact / Exceptional / Flawless / Radiant per era).
    for _era in ("Axi", "Lith", "Meso", "Neo", "Immortal"):
        for _letter in ("A", "B", "C", "D"):
            _name = f"Relic{_era}{_letter}.png"
            embedded[f"_internal/assets/ui/relics/{_name}"] = f"assets/ui/relics/{_name}"
    for rel, repo_rel in embedded.items():
        staged = stage / rel
        repo_file = ROOT / repo_rel
        if not staged.is_file():
            errors.append(f"stage: embedded asset missing: {rel}")
            continue
        if sf._sha256(staged) != sf._sha256(repo_file):
            errors.append(f"stage: embedded asset differs from sanitised repo copy: {rel} (rebuild / re-run release.ps1)")
    assets_dir = stage / "_internal" / "assets"
    if assets_dir.is_dir():
        for path in assets_dir.rglob("*"):
            if path.is_file() and path.suffix.lower() in {".png", ".jpg", ".jpeg"}:
                rel = path.relative_to(stage).as_posix()
                if rel not in embedded:
                    errors.append(f"stage: unexpected image embedded in bundle: {rel}")
    print(f"[check] stage {stage}: {files} files, {scanned} text files scanned")


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="HavvFrame pre-release audit")
    parser.add_argument("--scan-dir", type=Path, default=None, help="also audit a staged release folder")
    args = parser.parse_args(list(argv) if argv is not None else None)
    errors: list[str] = []
    warnings: list[str] = []
    audit_repo(errors, warnings)
    if args.scan_dir is not None:
        audit_stage(args.scan_dir.resolve(), errors, warnings)
    for w in warnings:
        print("  [warn]", w)
    if errors:
        print(f"[FAIL] {len(errors)} problem(s):")
        for e in errors:
            print("  -", e)
        return 1
    print("[OK] release audit passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
