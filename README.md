# MediaForge Downloader

[![Platform](https://img.shields.io/badge/Platform-Windows%2010%20%2F%2011%20(64--bit)-0078D4?logo=windows)](https://github.com/vaviseth016/mediaforge/releases/latest)
[![Release](https://img.shields.io/github/v/release/vaviseth016/mediaforge?label=Latest%20Release&color=107C10)](https://github.com/vaviseth016/mediaforge/releases/latest)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

**MediaForge Downloader** is a fast, local-first Windows desktop media & file downloader powered by **PySide6 (Fluent UI)**, **yt-dlp**, **gallery-dl**, **FFmpeg**, **aria2c**, and a companion **Browser Extension** for Chrome, Edge, Brave, Opera, and Firefox.

---

## Download for Windows

Download the latest ready-to-use installer from **[GitHub Releases](https://github.com/vaviseth016/mediaforge/releases/latest)** — no Python, FFmpeg, or extra codecs required!

| Package | Description | Download |
| :--- | :--- | :--- |
| **Windows Installer (`.exe`)** *(Recommended)* | All-in-one setup (`MediaForge-x.y.z-Setup.exe`) with bundled FFmpeg, ffprobe, aria2c, Node.js, Browser Extension (`v1.2.5`), and Start Menu / Desktop shortcuts. | **[Download Latest Installer](https://github.com/vaviseth016/mediaforge/releases/latest)** |
| **Portable Edition (`.zip`)** | Extract & run anywhere without installation (`MediaForge-Portable-Windows-x64.zip`). | **[Download Portable ZIP](https://github.com/vaviseth016/mediaforge/releases/latest)** |
| **Setup Guide (Khmer PDF)** | Step-by-step installation guide for new Windows PCs (`MediaForge-Setup-Guide-PC.pdf`). | **[Download Setup Guide](https://github.com/vaviseth016/mediaforge/releases/latest)** |

> **SmartScreen note:** Because `v0.1.0` is unsigned, Windows Defender SmartScreen may show *"Windows protected your PC"*. Click **More info → Run anyway**, and optionally verify the `SHA-256` hash listed in the Release Notes.

---

## Key Features

- **Modern 4-Theme Windows 11 Fluent UI** — Light, Dark, Windows Light, and Windows Dark themes with full **English & Khmer** interface support and crisp bundled Khmer typography.
- **IDM-Style Browser Extension (`v1.2.5`)** — Floating video download panel & toolbar popup for Chromium (Chrome, Edge, Brave, Opera, Vivaldi) and Firefox, featuring instant 0 ms YouTube quality detection, instant confirm popup, HLS/M3U8 episode switching, and automatic direct file / PDF takeover.
- **All-in-One Bundled Toolchain** — Includes `FFmpeg 9.0.1`, `ffprobe`, `aria2c`, and `Node.js v24` right out of the box, with automatic Windows-native **AAC audio** guarantee so downloaded videos always play with clear sound in stock Windows Media Player.
- **Smart Direct File & PDF Downloader** — Multi-connection acceleration, `#HttpOnly_` session cookie support, streaming `GET` fallback, and Chrome-impersonated (`curl_cffi`) fallback for strict servers.
- **Built-In Auto-Updaters** —
  - **Extraction Engines (`yt-dlp` & `gallery-dl`)**: One-click or automatic hot-swap updates directly from PyPI (with SHA-256 & Zip-Slip verification) even inside frozen `.exe` installations.
  - **Application Updates**: Check GitHub Releases (`About → Check for App Updates`) with HTTPS + SHA-256 verification and automatic UAC-safe in-place upgrade.
- **Privacy First** — 100% local-first with zero telemetry. Settings, SQLite history, and DPAPI-encrypted session cookies stay strictly on your machine.

---

## Browser Extension Setup

1. Install **MediaForge** (`Setup.exe`) or extract the Portable ZIP.
2. Open `chrome://extensions` (or `edge://extensions` / `brave://extensions`).
3. Turn on **Developer mode** (top-right).
4. Click **Load unpacked** and select:
   - Installed: `C:\Program Files\MediaForge\browser_extension`
   - Portable: `<Extracted Folder>\MediaForge\browser_extension`
5. *(Firefox)* Open `about:debugging#/runtime/this-firefox` → **Load Temporary Add-on** → select `browser_extension\firefox\manifest.json`.

---

## Development Setup (Run from Source)

Requires **Python 3.10+** (tested on Python 3.14 on Windows 10/11):

```powershell
git clone https://github.com/vaviseth016/mediaforge.git
cd mediaforge
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
python -m mediaforge
```

### Run Tests & Linter

```powershell
pytest -q
ruff check src tests
```

### Build Windows Portable ZIP & Installer (`.exe`)

Place `ffmpeg.exe`, `ffprobe.exe`, `aria2c.exe`, and `node.exe` in `packaging/tools/`, install `[package]` dependencies, and run:

```powershell
python scripts/build_portable_release.py
& "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe" packaging\installer.iss
```

Built release artifacts are written to `dist/`.

---

## Responsible Use

Use MediaForge only for content that you own, that is publicly downloadable, or that you have permission to access and download. MediaForge does not bypass DRM or paywalls. See [PRIVACY.md](docs/PRIVACY.md) and [SECURITY.md](docs/SECURITY.md) for details.

## License

Licensed under the [MIT License](LICENSE).
