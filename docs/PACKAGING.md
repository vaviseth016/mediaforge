# Packaging and release guide

Windows is the first packaging target. The repository contains a PyInstaller
specification at `packaging/mediaforge.spec`; it is the authoritative frozen-build
configuration. This guide is a release procedure, not a statement that an installer,
signed binary, or clean-machine build has already passed validation.

## Packaging policy

- Build in a fresh, isolated environment from a reviewed source revision.
- Record Python, dependency, PyInstaller, FFmpeg, operating-system, and source revision
  information as build provenance.
- Do not run `pip` or yt-dlp self-update inside a frozen installation.
- Do not silently fetch FFmpeg or other executables at runtime.
- Do not bundle cookies, user databases, logs, downloads, `.part` files, or developer
  configuration.
- Keep release/build scripts separate from application business logic.
- Scan and manually smoke-test the exact artifact that will be published.
- Settle the project's distribution license and all third-party notice obligations
  before public distribution. Project metadata alone is not a substitute for a complete
  licensing review.

## Windows build environment

Use a supported 64-bit CPython on the oldest Windows version the release intends to
support. A build made on a development machine does not validate other Windows versions
or architectures.

From a clean PowerShell session at the repository root:

```powershell
py -3.11 -m venv .venv-package
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv-package\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e ".[dev,package]"
python -m ruff check .
python -m mypy src
python -m pytest -m "not integration"
python -m PyInstaller --noconfirm --clean packaging\mediaforge.spec
```

The specification controls whether the result is one-directory or one-file, its GUI
subsystem setting, icons/version resources, Qt plug-ins, and hidden imports. Inspect the
current specification rather than assuming a fixed artifact path; output is placed
under `dist\` by PyInstaller.

For Python package artifacts used by developers or build automation:

```powershell
python -m build
```

An sdist/wheel is not the Windows desktop deliverable and does not include FFmpeg merely
because the application can call it.

## What the PyInstaller specification must cover

- Entry point: `mediaforge.__main__:main` through a script file suitable for PyInstaller.
- GUI/console choice: release GUI builds use the Windows GUI subsystem so a console does
  not flash; diagnostic builds may deliberately retain a console.
- MediaForge icons, application/version metadata, and any Qt/resource files actually
  referenced by the source.
- PySide6 platform, image-format, style, and TLS plug-ins required by tested features,
  without indiscriminately collecting unrelated Qt components.
- yt-dlp extractor modules and runtime data needed by the installed yt-dlp version.
- Python standard-library SQLite support.
- A deterministic application name and version matching project metadata.
- Exclusion of tests, caches, build metadata that is not needed at runtime, developer
  secrets, and user data.

After changing imports or resources, build from clean state and inspect PyInstaller's
warning file. Do not suppress every warning globally; distinguish harmless optional
imports from missing code used by a real workflow.

## FFmpeg/ffprobe strategy

The alpha assumes trusted external FFmpeg and ffprobe executables are installed or
explicitly configured. The application should detect and report their paths/versions.
This keeps the Python artifact smaller and avoids silently redistributing a binary with
unreviewed licensing or provenance.

A later release may bundle FFmpeg only after all of the following are decided:

- a trusted upstream/build provider and integrity verification;
- LGPL/GPL configuration and corresponding license/source obligations;
- patent and distribution considerations for target jurisdictions/codecs;
- whether both `ffmpeg` and `ffprobe` are included;
- per-platform/per-architecture artifacts;
- updater and vulnerability-response ownership; and
- PyInstaller path discovery that never prefers an untrusted executable in a writable
  location.

If FFmpeg is external, the first-run and missing-tool messages must say which features
need it and how the user can verify a trusted installation. MediaForge must not imply
that all downloads require FFmpeg when a selected source format is already complete.

## yt-dlp update strategy

Editable/source installations can update yt-dlp through the environment's package
manager, followed by regression tests:

```powershell
python -m pip install --upgrade yt-dlp
python -m pytest
```

A frozen release must never mutate its embedded Python environment with `pip` or invoke
yt-dlp's self-updater. Ship a new complete, tested application release. A future
application updater requires HTTPS, a trusted release origin, cryptographic authenticity
verification where feasible, safe staging, rollback planning, and explicit user-facing
version information.

## Versioning and provenance

Use semantic application versions from `pyproject.toml`. Before a release, ensure the
same public version appears in the package, About dialog, file-version resource, and
installer metadata. A CI/build number can be recorded separately and must not silently
change the semantic version.

Capture at least:

```powershell
python --version
python -m pip --version
python -m pip freeze
python -c "import PySide6, yt_dlp; print(PySide6.__version__, yt_dlp.version.__version__)"
python -m PyInstaller --version
ffmpeg -version
ffprobe -version
```

Store provenance in the release system or reviewed release notes. Examine it for local
paths, credentials, private indexes, or proxy URLs before publishing. `pip freeze` is a
record of one environment, not a universally portable lock file.

## Artifact inspection

Inspect the contents beneath `dist\` before launching them:

- no `cookies.txt`, browser databases, `.env`, tokens, private keys, log files, SQLite
  user databases, downloaded media, or absolute developer paths;
- only intended PySide6 plug-ins and libraries;
- expected yt-dlp modules/extractors;
- correct application icon, product name, company/publisher fields when established,
  semantic version, and GUI subsystem;
- third-party license/notice material required by the actual artifact; and
- no stale output from a different source revision.

Run malware/security scanning on the final unsigned artifact and again after signing or
installer creation. Investigate scanner findings; do not label every frozen-Python alert
as a false positive without analysis.

## Clean-machine validation

Test the exact artifact in a clean VM/snapshot representative of the supported Windows
versions. Do not rely on the build environment's Python, Qt, PATH, application-data
database, or cached DLLs.

At minimum verify:

1. Launch without Python installed.
2. First-run data directories are created only under the intended per-user locations.
3. Missing FFmpeg is explained and a complete source format can still be selected when
   one is available.
4. An installed/trusted FFmpeg is detected and merge/conversion works.
5. Analyze and download a deliberately permitted small media item.
6. Exercise progress, cancellation, retry, output opening, and application restart.
7. Verify light/dark/system theme, scaling, keyboard navigation, and a non-ASCII path.
8. Verify no console window flashes in the release GUI build.
9. Confirm logs and diagnostic export redact secrets.
10. Uninstall/delete the application and confirm user downloads are not removed.

Record the result in a copy of [QA_CHECKLIST.md](QA_CHECKLIST.md). Unchecked items are
not implied to have passed.

## Installer (future release task)

Inno Setup is a reasonable Windows installer candidate, but no installer is implied by
the PyInstaller build alone. A production installer should provide:

- per-user installation by default unless machine-wide installation is justified;
- Start Menu shortcut and optional Desktop shortcut;
- correct Add/Remove Programs metadata and uninstall support;
- atomic replacement of application files;
- preservation of user downloads and, by default, local application data;
- an explicit separate choice if the user wants to remove application data;
- code signing for both installer and principal executable; and
- upgrade/downgrade behavior tested across supported release versions.

Never require unnecessary administrator permission. Never make an uninstall operation
delete an arbitrary configured download folder.

## Code signing and publication

Production Windows releases should be signed with an organization-controlled code-
signing identity and a trusted timestamp. Publish checksums over HTTPS from the official
release channel. Restrict signing credentials to the release system; do not place a
certificate/private key or its password in the repository or build logs.

Before publication confirm:

- source revision and change log are approved;
- dependency and license review is complete;
- artifact checksum matches the tested artifact;
- signing verification succeeds on a clean machine;
- privacy/security documentation matches runtime behavior; and
- a rollback path and responsible contact exist.

## macOS strategy

Build on macOS for the target architecture; a Windows PyInstaller artifact cannot be
cross-packaged into a valid `.app`. Use a macOS-specific PyInstaller spec or compatible
packaging tool, provide an application bundle with icons and metadata, and validate Qt
on Retina displays. Production distribution normally requires Developer ID signing,
hardened runtime decisions, notarization, and Gatekeeper checks.

Decide whether to publish separate Intel/Apple Silicon builds or a tested universal
artifact. FFmpeg must follow the same provenance/licensing policy for each architecture.
Test Application Support/cache/log paths and browser-cookie/keychain behavior on macOS.

## Linux strategy

Build on a compatible Linux baseline for each supported architecture. Possible outputs
include an AppImage or distribution package; Flatpak adds a permission/sandbox model
that must be reconciled with arbitrary output folders, browser-cookie access, FFmpeg,
and opening containing folders.

Validate at least one declared X11 and one declared Wayland environment if both are
claimed. Document system library and FFmpeg expectations instead of assuming the build
machine's libraries exist on a user system. Linux binary compatibility must be tested;
it is not established by PyInstaller completing on one distribution.

## Release gate

Do not call an artifact production-ready until all required packaging and representative
functional checks in [QA_CHECKLIST.md](QA_CHECKLIST.md) have recorded results. At the
time this guide is written, it does not assert that such a release has been produced.
