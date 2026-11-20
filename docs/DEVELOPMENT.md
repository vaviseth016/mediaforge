# Development guide

MediaForge is a Python 3.10+ `src`-layout application. Windows is the primary desktop
target; code should retain platform-neutral paths and Qt behavior so macOS and Linux can
be validated separately.

## Prerequisites

- CPython 3.10 or newer (64-bit is recommended for desktop builds).
- A C/C++ compiler is not normally needed because the declared dependencies publish
  wheels for common supported Python/platform combinations.
- FFmpeg and ffprobe for real merge/conversion integration work.
- Node.js 22 or newer (or Deno) for complete current YouTube extraction. MediaForge
  automatically passes an installed supported runtime to yt-dlp; `yt-dlp-ejs` is a
  declared Python dependency.
- Git for normal source-control workflows.
- Internet access when installing dependencies and only when deliberately running live
  integration checks.

aria2c, a database server, and a system-wide Python package install are not required.
aria2c remains an optional direct-transfer accelerator. SQLite is part of CPython. Do not
use a real personal browser profile or cookie file in automated tests.

## Windows PowerShell setup

From the repository root:

```powershell
py -3.11 -m venv .venv
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -e ".[dev]"
```

Using Python 3.10, 3.12, or another version accepted by `pyproject.toml` is valid when
the corresponding PySide6 release supplies a wheel. Verify the active environment:

```powershell
python --version
python -m pip --version
python -c "import mediaforge; print(mediaforge.__file__)"
python -c "import PySide6, yt_dlp; print(PySide6.__version__, yt_dlp.version.__version__)"
ffmpeg -version
ffprobe -version
```

Run the application using the module entry point during development:

```powershell
python -m mediaforge
```

The editable install also exposes `mediaforge` and the console-free GUI entry point
`mediaforge-gui`. Module execution is preferred in bug reports because terminal output
can help diagnose startup problems after redaction.

The application language is selected under **Settings > General > Language**. Language
changes take effect after restarting the source application. English uses bundled Inter;
Khmer uses bundled Kantumruy Pro, with Noto Sans Khmer retained as a glyph fallback.
The optional Khmer Royal theme is stored as `khmer_royal`; its semantic palette and
royal-only stylesheet details live in `src/mediaforge/ui/theme.py`.

## macOS and Linux setup

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -e '.[dev]'
python -m mediaforge
```

Install FFmpeg from a trusted platform package source. Linux developers may need Qt's
distribution-specific X11/Wayland, xcb, font, and OpenGL runtime libraries. macOS UI
work should be checked on both Intel and Apple Silicon where the release claims both;
building on one architecture does not validate the other.

## Repository map

```text
src/mediaforge/      importable application package
tests/               unit, Qt, and explicit integration checks
docs/                architecture, policy, build, and QA documentation
packaging/           PyInstaller input and release resources
pyproject.toml       metadata, dependencies, entry points, and tool configuration
```

Because this is a `src` layout, do not add the repository root to `PYTHONPATH` as a
workaround. Install editable mode so tests exercise the package in the same shape used
by builds.

## Quality checks

Run all normal checks before handing off a change:

```powershell
python -m ruff check .
python -m mypy src
python -m pytest
```

Useful focused commands include:

```powershell
python -m pytest tests\test_url_extraction.py -q
python -m pytest -m "not integration"
python -m ruff check . --fix
python -m ruff format --check .
```

The first focused command is illustrative and applies when that test module exists.
`ruff --fix` should be followed by a diff review; fixes can change imports or syntax.
Formatting is not a substitute for linting or tests.

For Qt tests on a Windows CI worker without a display:

```powershell
$env:QT_QPA_PLATFORM = "offscreen"
python -m pytest -m ui
Remove-Item Env:QT_QPA_PLATFORM
```

An offscreen run exercises widget logic, not visual polish. Human review at normal and
high-DPI scaling is still required.

### Test categories

- **Unit tests** are the default. They use temporary directories/databases and mock
  yt-dlp, external tools, network calls, clocks, and OS integrations where relevant.
- **UI tests** are marked `ui` and can use `pytest-qt`. They assert behavior and signal
  delivery, not pixel-perfect appearance.
- **Integration tests** are marked `integration`. They may invoke FFmpeg or, only when
  explicitly designed to do so, access a stable public test URL. They are opt-in and
  must not download copyrighted test material or use developer cookies.
- **Manual/release QA** lives in [QA_CHECKLIST.md](QA_CHECKLIST.md).

Run opt-in integration tests only after reading them and understanding their external
effects:

```powershell
python -m pytest -m integration -vv
```

A passing unit suite does not prove current website compatibility or validate a frozen
executable.

## Development workflow

1. Inspect existing changes before editing; unrelated work may be present.
2. Keep a change within one layer when possible and add a narrow interface when it must
   cross layers.
3. Write or update a focused test for the behavior.
4. Run the focused test, then the normal lint, type, and test suite.
5. Launch the application for changes that affect startup, Qt wiring, configuration, or
   persistence.
6. Complete relevant manual QA for downloads, operating-system integration, or visuals.
7. Update documentation when public behavior, privacy, security, persistence, setup, or
   packaging changes.

Never conceal an unfinished feature behind a button that simulates success. Real
download progress must originate in yt-dlp hooks, and test fixtures must be identifiable
as fixtures.

## Coding conventions

- Use type hints on public and internal interfaces; the project enables strict mypy.
- Keep functions and classes focused. Queue scheduling, persistence, yt-dlp translation,
  and presentation belong in separate modules.
- Use domain enums and transition validation for job state. Do not infer state by
  comparing localized UI strings.
- Pass dependencies into coordinators/services so tests can replace yt-dlp, time, paths,
  and persistence.
- Prefer immutable event snapshots across thread boundaries.
- Use `pathlib.Path` and the central path service. Never derive a user-data path from the
  process's current directory.
- Use parameterized SQL and explicit transactions.
- Use logging fields rather than concatenating large raw third-party structures.
- Display a concise actionable error; retain only sanitized technical detail.
- Keep user-visible strings near the UI/translation boundary.
- Avoid unnecessary dependencies and avoid network activity during import.

Ruff's selected rule groups and the line-length policy are defined in
`pyproject.toml`. Do not scatter per-file suppressions without a specific reason.

## Threads and Qt

Only the Qt main thread may touch widgets or Qt item models. yt-dlp analysis/downloads,
FFmpeg work, thumbnail fetches, and slow database queries run outside it. Worker output
crosses back through queued signals or an equivalent dispatcher.

Progress hooks can be extremely frequent. Coalesce UI and persistence updates rather
than enqueueing every byte change. Cancellation must be cooperative and covered by a
test; terminating arbitrary Python threads is not an acceptable strategy.

## Working with yt-dlp

- Create a fresh option mapping and `YoutubeDL` instance per independent operation.
- Keep application options typed until the adapter translates them.
- Treat returned keys as optional unless yt-dlp guarantees them for the active code
  path.
- Do not parse human-formatted console output when a structured hook/value exists.
- Never set `nocheckcertificate` or an equivalent TLS bypass as a default.
- Never insert a URL into a shell command string.
- Redact cookie paths/content, authorization headers, proxy credentials, and sensitive
  query values from errors and command previews.
- Convert extractor-specific failures into stable application error categories without
  discarding sanitized technical detail.

Live extractors are not deterministic fixtures. Keep routine CI independent of them.

## Persistence and migrations

Tests should create a new database under pytest's temporary directory and close all
connections before teardown. Do not point a test at a developer's application-data
database.

When changing the schema:

1. Increment the schema version.
2. Add a forward migration inside a transaction.
3. Test initialization from an empty database.
4. Test upgrading from the preceding supported schema.
5. Test rollback behavior after a deliberately injected failure.
6. Verify that authentication values are not introduced into ordinary tables.

Do not rewrite or silently delete an incompatible user database. A recovery/export
path must be planned before removing support for a schema version.

## Security and privacy during development

- Use generated example URLs or deliberately public test media.
- Never commit cookies, database files, application logs, output media, tokens, proxy
  URLs containing passwords, private keys, or diagnostic archives.
- Inspect every new log and error path for secret leakage.
- Use a temporary, non-personal browser profile if browser-cookie integration genuinely
  requires a manual test.
- Do not upload failing databases/logs to a third-party service without reviewing and
  redacting them.
- Do not automatically execute downloaded media or dropped files.

See [SECURITY.md](SECURITY.md) and [PRIVACY.md](PRIVACY.md) before changing cookies,
networking, diagnostics, updates, or telemetry.

## Dependency policy

Runtime dependencies are intentionally small and declared with compatible ranges in
`pyproject.toml`. Update one concern at a time and rerun tests, startup checks, and a
representative mocked download flow. yt-dlp updates deserve extractor/error-mapping
review because they can change data shape and behavior.

The repository currently uses `pyproject.toml` as its source dependency declaration;
an exact cross-platform lock artifact is not implied. A release build must record the
resolved versions used for that artifact (for example in build provenance) and should
build from a controlled, reviewed constraints/lock process. `pip freeze` output from one
developer platform is diagnostic provenance, not automatically a portable lock for all
platforms.

## Build smoke check

Development installs and frozen builds take different import/resource paths. Before a
packaging change is handed off:

```powershell
python -m pip install -e ".[package]"
python -m PyInstaller --noconfirm --clean packaging\mediaforge.spec
```

Then follow [PACKAGING.md](PACKAGING.md) and the packaging section of the QA checklist.
Do not report a distributable build solely because PyInstaller returned exit code zero.
