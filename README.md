# MediaForge Downloader

MediaForge Downloader is a local-first desktop interface for downloading publicly
accessible media, or media that the user is authorized to access, through
[yt-dlp](https://github.com/yt-dlp/yt-dlp). It uses PySide6 for the desktop interface,
FFmpeg/ffprobe for media merging and conversion, and SQLite for local application state.

> **Project status:** `0.1.0` is an alpha development milestone. The source implements
> the core analyze, select, queue, download, history, settings, and authentication
> workflow. Website behavior changes frequently, and not every extractor or advanced
> product feature has been validated on every operating system. See
> [QA_CHECKLIST.md](docs/QA_CHECKLIST.md) for the checks that releases should complete.

## Responsible use

Use MediaForge only for content that you own, that is publicly downloadable, or that
you have permission to access and download. You are responsible for complying with
copyright law, website terms, privacy rules, and any applicable contract or policy.
MediaForge does not remove DRM, defeat paywalls, bypass technical access controls, or
grant access to private media. Cookies may authenticate an already-authorized user;
they do not create permission.

## Screenshots

Screenshots will be added after the visual release gate has been completed for the
supported Windows build. The absence of screenshots is intentional and avoids showing
an interface that may differ from this alpha.

## Current feature scope

- Modern PySide6 desktop interface with light, dark, system, and Khmer Royal themes.
- English and Khmer application languages, with bundled Inter typography for English and
  Kantumruy Pro for Khmer (plus Noto Sans Khmer as a fallback).
- URL extraction from a single link, multiple lines, or surrounding text.
- Asynchronous yt-dlp metadata analysis so network and extractor work stays off the Qt
  UI thread.
- Single-media and playlist/collection analysis, with item review and selection before
  a collection is queued.
- Automatic YouTube profile-tab handling: bare channel/profile links load Videos,
  Shorts, and Live as distinct collections after a two-stage selection review.
- Quality and format choices based on metadata returned by the active yt-dlp extractor.
- Real yt-dlp downloads with progress, speed, ETA, post-processing stages, cancellation,
  and retry controls.
- A bounded download queue; individual failures do not terminate unrelated jobs.
- Throttled collection-progress persistence and rendering, eight-way HLS/DASH fragment
  downloading by default, and optional aria2c acceleration with up to 16 connections for
  compatible direct files. If aria2c fails, MediaForge automatically resumes with yt-dlp's
  native downloader instead of abandoning the request.
- Automatic detection of supported JavaScript runtimes for current YouTube extraction;
  Node.js is enabled explicitly when it is installed.
- Atomic local JSON persistence for settings, plus SQLite-backed queue restoration,
  history, and archive-style duplicate tracking.
- Authorized Netscape `cookies.txt` and yt-dlp browser-cookie modes without displaying
  cookie contents.
- Local structured logging with secret redaction.
- Filename sanitization and output-path checks intended for Windows, macOS, and Linux.
- Explicit portable data routing when `portable.mode` is placed beside the application;
  normal installations use per-user platform data locations.

Some behavior is necessarily conditional:

- A site is usable only while it is supported by the installed yt-dlp version and while
  the requested media remains available to the user.
- FFmpeg is required when separate audio/video streams must be merged and for most
  conversions, embedding, and post-processing operations.
- Pause/resume depends on the underlying protocol and extractor. Cancellation preserves
  yt-dlp `.part` files where possible so a later retry can continue, but seamless pause
  cannot be promised for every source.
- Browser-cookie access depends on the browser, operating system, profile encryption,
  and whether the browser database can be read safely.
- File-size values can be exact, estimated, or unknown. MediaForge does not present an
  estimate as an exact value.

The following are intentionally deferred or optional rather than promised by the alpha:

- watched profiles/subscriptions and scheduled refresh
- system-tray behavior and native desktop notifications
- automatic application updates
- installers, code signing, and clean-machine release certification
- intrusive background scraping or unattended downloads

## Supported sites

MediaForge uses the extractors included in the installed yt-dlp package. That means it
can support hundreds of websites, including many common video, audio, social, and
playlist services, but it does **not** mean every website or every URL is supported.
Compatibility can change when a website changes. The installed yt-dlp version, the
specific URL, regional availability, authentication, and format availability all
matter.

When a previously working site fails, update yt-dlp in the development environment or
install a newer MediaForge release. Do not run `pip` self-updates inside a frozen
application; packaged builds must be updated as a whole.

## Requirements

- Windows 10/11 is the primary development target. macOS and Linux are supported by Qt
  and the architecture, but require platform-specific QA and packaging.
- CPython 3.10 or newer.
- FFmpeg and ffprobe on `PATH`, or an explicitly configured FFmpeg location, for merging
  and conversion. Simple formats that need no post-processing may work without it.
- Internet access to the requested website.
- Adequate write permission and free disk space in the selected output folder.

Python dependencies declared in `pyproject.toml` include PySide6, yt-dlp, and
platformdirs. SQLite is provided by Python's standard library.

## Install and run on Windows

The following commands are for PowerShell, from the repository root:

```powershell
py -3.11 -m venv .venv
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e .
python -m mediaforge
```

Python 3.10 or any newer supported CPython may be substituted for 3.11. The installed
entry points are also available while the environment is active:

```powershell
mediaforge
mediaforge-gui
```

Install FFmpeg from a trusted operating-system package source or from the FFmpeg
project's linked builds, then start a new terminal and verify both tools:

```powershell
ffmpeg -version
ffprobe -version
```

Do not download an arbitrary executable merely because a website labels it FFmpeg.

### macOS and Linux notes

Create and activate a virtual environment with the platform's Python command:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e .
python -m mediaforge
```

On macOS, a common trusted installation route is `brew install ffmpeg`. On Debian or
Ubuntu, use `sudo apt install ffmpeg`; use the equivalent official package for other
distributions. Linux Qt installations may also need the distribution's X11/Wayland and
OpenGL runtime libraries. Packaging, signing, and native integration remain
platform-specific; see [PACKAGING.md](docs/PACKAGING.md).

## Development

Install the development extra, then run the quality checks:

```powershell
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
python -m ruff check .
python -m mypy src
python -m pytest
```

Tests marked `integration` may use external tools or networks and are opt-in. Ordinary
unit tests should remain deterministic and should mock yt-dlp rather than repeatedly
contacting live websites. Detailed setup and conventions are in
[DEVELOPMENT.md](docs/DEVELOPMENT.md).

## Build

Install the packaging extra and invoke the checked-in PyInstaller specification:

```powershell
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[package]"
python -m PyInstaller --noconfirm --clean packaging\mediaforge.spec
```

Build output is expected beneath `dist\`. A successful local PyInstaller run is not by
itself a release qualification: exercise the manual checklist on a clean machine,
confirm FFmpeg strategy and third-party notices, scan the artifact, and sign it when a
production signing identity is available. See [PACKAGING.md](docs/PACKAGING.md).

## Local data and privacy

MediaForge is local-first. It does not need an application analytics or telemetry
service. URLs, history, filenames, settings, and authentication material are not meant
to be uploaded by MediaForge. Network requests necessary to analyze or download media
go to the source site and related hosts used by yt-dlp/FFmpeg.

Runtime paths are resolved through `platformdirs`, rather than assumed to be inside the
source checkout. Authentication files are sensitive: use the in-app removal action when
they are no longer needed and do not attach them to bug reports. See
[PRIVACY.md](docs/PRIVACY.md) and [SECURITY.md](docs/SECURITY.md).

### Portable mode

For a packaged copy on a user-writable drive, placing an empty `portable.mode` marker
beside the application routes settings, database, logs, cache, temporary data, managed
authentication data, and the portable default download folder beneath
`MediaForgeData/` beside it. Use portable mode only in a directory the user can write;
it is unsuitable for a protected installation such as `Program Files`. A portable drive
is not encrypted by MediaForge, so protect it if it contains private history or
authentication data.

## Common issues

### `ffmpeg` or `ffprobe` is not found

Install both tools, restart the terminal/application so `PATH` is refreshed, and verify
them with `ffmpeg -version` and `ffprobe -version`. If supported by the running build,
set the trusted executable directory in Settings instead.

### A site reports access denied, sign-in required, or HTTP 403

First update yt-dlp or the whole packaged application. If the media is available to an
account you are authorized to use, select an authorized browser-cookie source or import
a Netscape-format cookie file. Expired cookies must be replaced. Do not use cookies to
circumvent access restrictions.

### No requested resolution is available

Formats come from the site. Re-analyze the URL and choose one of the listed formats or a
compatible preset. Some high-resolution formats require separate video/audio streams
and therefore FFmpeg.

### Download stops or leaves a `.part` file

Keep the partial file and retry; yt-dlp can often continue it. Check network access,
free disk space, destination permissions, and whether the media is still available.

### YouTube reports that no JavaScript runtime is available

Install Node.js 22 or newer (or Deno), restart MediaForge, and confirm the runtime appears
on the About page. Source installations also include the `yt-dlp-ejs` Python package from
the declared project dependencies. This package and a supported runtime are needed for
complete extraction of current YouTube formats.

### aria2c exits with code 1

MediaForge gives aria2c bounded connection retries and then automatically resumes the
request through yt-dlp's native downloader. Keep the `.part` and `.aria2` files until the
request finishes. `CN:16` in aria2 output already means 16 active connections; increasing
application job concurrency beyond the capacity of the network or source can reduce speed.

### Browser cookies cannot be read

Close the browser if its cookie database is locked, verify the selected browser/profile,
and check operating-system keychain access. Import an authorized `cookies.txt` as an
alternative. Never send the cookie file with a diagnostic report.

### The GUI does not start on Linux

Run `python -m mediaforge` from a terminal to see the sanitized error and install the Qt
runtime libraries appropriate for the current X11 or Wayland distribution. This is
different from installing the Python PySide6 package, which is already a project
dependency.

## Documentation

- [Architecture](docs/ARCHITECTURE.md)
- [Development guide](docs/DEVELOPMENT.md)
- [Packaging guide](docs/PACKAGING.md)
- [Manual QA checklist](docs/QA_CHECKLIST.md)
- [Security model](docs/SECURITY.md)
- [Privacy statement](docs/PRIVACY.md)

MediaForge is a replaceable working name. Product naming, licensing, signing, and
distribution terms must be settled before a public commercial release.
