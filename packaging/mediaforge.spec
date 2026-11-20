# PyInstaller build definition for the Windows onedir distribution.

from pathlib import Path

from PyInstaller.utils.hooks import collect_all


project_root = Path(SPECPATH).parent.resolve()
source_root = project_root / "src"
resource_root = source_root / "mediaforge" / "resources"

ytdlp_datas, ytdlp_binaries, ytdlp_hiddenimports = collect_all("yt_dlp")
qtawesome_datas, qtawesome_binaries, qtawesome_hiddenimports = collect_all("qtawesome")
gallerydl_datas, gallerydl_binaries, gallerydl_hiddenimports = collect_all("gallery_dl")
curlcffi_datas, curlcffi_binaries, curlcffi_hiddenimports = collect_all("curl_cffi")
app_datas = [
    (str(resource_root / "mediaforge.ico"), "mediaforge/resources"),
    (str(resource_root / "mediaforge-icon.png"), "mediaforge/resources"),
    (str(resource_root / "kisskh_signer.js"), "mediaforge/resources"),
    (str(resource_root / "mediaforge.ico"), "."),
    (str(resource_root / "mediaforge-icon.png"), "."),
]
# Note: External CLI tools (ffmpeg, ffprobe, aria2c, node) and browser_extension
# are staged ONCE at dist/MediaForge/tools/ and dist/MediaForge/browser_extension/
# by scripts/build_portable_release.py so they are never duplicated inside _internal/.

app_datas.extend(
    (str(path), "mediaforge/resources/fonts")
    for path in (resource_root / "fonts").iterdir()
    if path.is_file()
)
app_datas.extend(
    (str(path), "mediaforge/resources/icons")
    for path in (resource_root / "icons").iterdir()
    if path.is_file()
)

analysis = Analysis(
    [str(source_root / "mediaforge" / "__main__.py")],
    pathex=[str(source_root)],
    binaries=ytdlp_binaries + qtawesome_binaries + gallerydl_binaries + curlcffi_binaries,
    datas=[*ytdlp_datas, *qtawesome_datas, *gallerydl_datas, *curlcffi_datas, *app_datas],
    hiddenimports=ytdlp_hiddenimports + qtawesome_hiddenimports + gallerydl_hiddenimports + curlcffi_hiddenimports + [
        "yt_dlp_ejs",
        "PySide6.QtWebSockets",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["mypy", "pytest", "ruff", "tkinter", "playwright"],
    noarchive=False,
    optimize=1,
)
pyz = PYZ(analysis.pure)

executable = EXE(
    pyz,
    analysis.scripts,
    [],
    exclude_binaries=True,
    name="MediaForge",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(resource_root / "mediaforge.ico"),
    version=str(project_root / "packaging" / "windows_version_info.txt"),
)

distribution = COLLECT(
    executable,
    analysis.binaries,
    analysis.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="MediaForge",
)
