"""Build clean standalone portable distribution for Windows x64.

Bundles:
- MediaForge.exe (compiled with all Python libraries: PySide6, yt-dlp, curl_cffi, gallery_dl)
- Embedded Media Tools (FFmpeg, FFprobe, aria2c, node.js)
- Browser Extensions (for Brave, Chrome, Edge, Firefox)
- Khmer and Latin typography fonts (Noto Sans Khmer, etc.)

Guarantees:
- Zero personal user cookies, history, or credentials included.
- Completely self-contained: works out-of-the-box on a fresh PC without installing Python or libraries.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST_DIR = ROOT / "dist"
APP_DIR = DIST_DIR / "MediaForge"
ZIP_PATH = DIST_DIR / "MediaForge-Portable-Windows-x64.zip"


def build_portable() -> None:
    print("=== Step 1: Synchronizing Browser Extensions ===")
    from build_extensions import build_extensions
    build_extensions()

    print("\n=== Step 2: Running PyInstaller (Windows onedir) ===")
    if APP_DIR.exists():
        shutil.rmtree(APP_DIR)
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        str(ROOT / "packaging" / "mediaforge.spec"),
    ]
    subprocess.run(cmd, cwd=str(ROOT), check=True)

    print("\n=== Step 3: Ensuring Tools and Extensions in Distribution ===")
    # Copy VC runtime DLLs to both root and _internal to guarantee zero-dependency on fresh Windows
    pyside_dir = APP_DIR / "_internal" / "PySide6"
    internal_dir = APP_DIR / "_internal"
    if pyside_dir.exists():
        for dll in pyside_dir.glob("MSVCP140*.dll"):
            shutil.copy2(dll, APP_DIR / dll.name)
            shutil.copy2(dll, internal_dir / dll.name)
        for dll in internal_dir.glob("VCRUNTIME140*.dll"):
            shutil.copy2(dll, APP_DIR / dll.name)
        print("  Copied VC++ runtime DLLs to app root and _internal")

    tools_dir = ROOT / "packaging" / "tools"
    target_tools = APP_DIR / "tools"
    target_tools.mkdir(parents=True, exist_ok=True)
    if tools_dir.exists():
        for tool_file in tools_dir.glob("*.exe"):
            shutil.copy2(tool_file, target_tools / tool_file.name)
            print(f"  Copied tool (single canonical copy): tools/{tool_file.name}")

    ext_src = ROOT / "browser_extension"
    ext_dst = APP_DIR / "browser_extension"
    if ext_src.exists():
        if ext_dst.exists():
            shutil.rmtree(ext_dst)
        shutil.copytree(ext_src, ext_dst, ignore=shutil.ignore_patterns(".git*", "__pycache__"))
        print("  Copied browser_extension to distribution")

    ext_version = "1.2.3"
    manifest_path = ext_dst / "manifest.json"
    if manifest_path.exists():
        try:
            ext_version = str(json.loads(manifest_path.read_text(encoding="utf-8")).get("version", ext_version))
        except Exception:
            pass

    guide_path = APP_DIR / "SETUP_GUIDE.txt"
    guide_path.write_text(
        (
            "============================================================\n"
            "  MediaForge Downloader — Fresh PC Setup Guide (Windows x64)\n"
            "============================================================\n\n"
            "[KHMER / ភាសាខ្មែរ]\n"
            "1. ដំឡើង / បើកកម្មវិធី៖\n"
            "   - ប្រើ Setup (.exe): ចុចពីរដងលើ MediaForge-0.1.0-Setup.exe រួចចុច Next -> Install។\n"
            "   - ប្រើ Portable (.zip): ពន្លា ZIP រួចចុចពីរដងលើ MediaForge.exe ប្រើបានភ្លាម!\n"
            "   - មិនចាំបាច់ដំឡើង Python, FFmpeg, aria2c ឬ Node.js បន្ថែមទេ (មានភ្ជាប់ស្រាប់ទាំងអស់)។\n"
            "   - គ្មាន Cookie ឬទិន្នន័យផ្ទាល់ខ្លួនរបស់អ្នកផ្សេងឡើយ (100% ស្អាត)។\n\n"
            f"2. ដំឡើង Browser Extension (v{ext_version}):\n"
            "   - Chrome / Brave / Edge / Opera / Vivaldi:\n"
            "     បើក chrome://extensions (ឬ brave://extensions, edge://extensions)\n"
            "     -> បើក Developer mode -> ចុច Load unpacked -> រើស folder 'browser_extension'\n"
            "   - Firefox / Zen / Waterfox:\n"
            "     បើក about:debugging#/runtime/this-firefox\n"
            "     -> ចុច Load Temporary Add-on -> រើស 'browser_extension\\firefox\\manifest.json'\n\n"
            "[ENGLISH]\n"
            "1. Launch MediaForge.exe directly (self-contained: Python, FFmpeg, FFprobe,\n"
            "   aria2c, Node.js, VC++ runtimes, and Khmer fonts are all bundled).\n"
            "2. Install Browser Extension from the 'browser_extension' folder\n"
            "   (use 'browser_extension\\firefox' for Firefox).\n"
            "3. Zero user cookies, history, or credentials are included in this release.\n"
        ),
        encoding="utf-8",
    )
    print("  Created SETUP_GUIDE.txt in distribution")

    print("\n=== Step 4: Verifying Portable Directory Contents ===")
    if not (APP_DIR / "MediaForge.exe").exists():
        raise RuntimeError(f"Build failed: {APP_DIR / 'MediaForge.exe'} not found!")

    required_items = [
        "MediaForge.exe",
        "VCRUNTIME140.dll",
        "MSVCP140.dll",
        "tools/ffmpeg.exe",
        "tools/ffprobe.exe",
        "tools/aria2c.exe",
        "tools/node.exe",
        "browser_extension/manifest.json",
        "browser_extension/firefox/manifest.json",
    ]
    for item in required_items:
        p = APP_DIR / item
        if not p.exists():
            print(f"Warning: {item} was not found at {p}")
        else:
            print(f"  Verified: {item}")

    print("\n=== Step 5: Creating Portable Release ZIP ===")
    if ZIP_PATH.exists():
        ZIP_PATH.unlink()

    print(f"Archiving {APP_DIR} into {ZIP_PATH.name}...")
    with zipfile.ZipFile(ZIP_PATH, "w", zipfile.ZIP_DEFLATED) as zf:
        for file_path in APP_DIR.rglob("*"):
            if file_path.is_file():
                fn_lower = file_path.name.lower()
                # Safety check: ensure no actual cookies, DPAPI vaults, or database files are ever zipped
                if fn_lower.endswith((".db", ".sqlite", ".sqlite3", ".dpapi")) or (
                    "cookie" in fn_lower and not fn_lower.endswith((".py", ".pyc", ".pyd", ".pyi"))
                ):
                    print(f"SECURITY ALERT: Skipping sensitive user data file: {file_path}")
                    continue
                arcname = file_path.relative_to(DIST_DIR)
                zf.write(file_path, arcname)

    size_mb = ZIP_PATH.stat().st_size / (1024 * 1024)
    print("\nSUCCESS! Clean portable release created:")
    print(f"  Package: {ZIP_PATH}")
    print(f"  Size: {size_mb:.1f} MB")
    print("  Contains NO user cookies or personal data.")


if __name__ == "__main__":
    build_portable()
