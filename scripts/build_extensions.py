"""Build and synchronize browser extensions for Chromium and Firefox.

Chromium (Brave, Chrome, Edge, Opera, Vivaldi, Arc):
  - Located in root `browser_extension/` using `manifest.json` (MV3 Service Worker).

Firefox (Mozilla Firefox, Zen, Waterfox, Floorp):
  - Located in `browser_extension/firefox/` using `manifest.firefox.json` (MV3 Scripts).
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EXT_DIR = ROOT / "browser_extension"
FIREFOX_DIR = EXT_DIR / "firefox"

SHARED_FILES = [
    "background.js",
    "content.js",
    "content.css",
    "page_sniffer.js",
    "popup.html",
    "popup.js",
    "popup.css",
]


def build_extensions() -> None:
    print(f"Building/Synchronizing browser extensions in {EXT_DIR}...")

    # 1. Verify Chromium manifest.json
    chrome_manifest_file = EXT_DIR / "manifest.json"
    if not chrome_manifest_file.exists():
        raise FileNotFoundError(f"Missing {chrome_manifest_file}")
    with chrome_manifest_file.open("r", encoding="utf-8") as f:
        chrome_manifest = json.load(f)
    print(f"  [Chromium] Manifest verified (version {chrome_manifest.get('version')})")

    # 2. Build Firefox extension folder
    FIREFOX_DIR.mkdir(parents=True, exist_ok=True)

    # Copy shared assets
    for filename in SHARED_FILES:
        src = EXT_DIR / filename
        dst = FIREFOX_DIR / filename
        if src.exists():
            shutil.copy2(src, dst)

    # Copy icons folder
    icons_src = EXT_DIR / "icons"
    icons_dst = FIREFOX_DIR / "icons"
    if icons_src.exists():
        if icons_dst.exists():
            shutil.rmtree(icons_dst)
        shutil.copytree(icons_src, icons_dst)

    # Copy manifest.firefox.json as manifest.json inside firefox/
    ff_manifest_src = EXT_DIR / "manifest.firefox.json"
    ff_manifest_dst = FIREFOX_DIR / "manifest.json"
    with ff_manifest_src.open("r", encoding="utf-8") as f:
        ff_manifest = json.load(f)

    # Keep versions in sync
    ff_manifest["version"] = chrome_manifest.get("version", "1.1.0")
    with ff_manifest_dst.open("w", encoding="utf-8") as f:
        json.dump(ff_manifest, f, indent=2)

    print(f"  [Firefox]  Extension ready at {FIREFOX_DIR} (version {ff_manifest.get('version')})")
    print("Done! Both Chromium and Firefox extensions are synchronized.")


if __name__ == "__main__":
    build_extensions()
