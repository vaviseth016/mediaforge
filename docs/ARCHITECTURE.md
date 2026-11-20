# Architecture

This document describes the architecture for the `0.1.x` MediaForge alpha. It is the
contract the implementation should preserve: Qt owns presentation, domain objects own
download decisions and state transitions, yt-dlp is behind an adapter, and SQLite owns
structured local persistence. A feature mentioned here is not automatically a release
claim; release validation is tracked in [QA_CHECKLIST.md](QA_CHECKLIST.md).

## Design priorities

In order: reliability, security, correctness, user experience, performance,
maintainability, then feature count. The practical consequences are:

- The Qt main thread never performs metadata extraction, download, post-processing,
  large database work, or blocking network I/O.
- Website metadata, filenames, URLs, and extractor errors are untrusted input.
- A failed job is isolated from other jobs.
- Persistent state is explicit and versioned; UI labels are not application state.
- Download concurrency is bounded and configurable rather than maximized.
- Optional integrations stay optional. The core path does not depend on aria2c, tray
  support, notifications, scheduling, or an update service.

## Source layout

The repository uses the conventional `src` layout:

```text
.
|-- src/mediaforge/
|   |-- __main__.py             application entry point
|   |-- bootstrap.py            dependency construction and startup/shutdown
|   |-- core/                   configuration, paths, logging, events, constants
|   |-- downloader/             domain models and yt-dlp integration
|   |-- database/               schema, migrations, repositories
|   |-- services/               clipboard, thumbnails, tools, diagnostics
|   `-- ui/                     Qt windows, pages, dialogs, widgets, item models
|-- tests/                      unit and opt-in integration/UI tests
|-- packaging/                  PyInstaller specification and release assets
|-- docs/
`-- pyproject.toml
```

Exact module filenames may evolve within these boundaries. Business logic must not move
into widget event handlers, and the downloader layer must not import UI classes.

## Runtime components and flow

```text
Qt widgets / Qt item models
           |
           | typed requests and user actions
           v
Application coordinators / queue service -----> SQLite repositories
           |                                         ^
           | jobs                                    | settings, jobs,
           v                                         | history, archive
Bounded worker execution                              |
           |                                         |
           v                                         |
yt-dlp adapter -----> source websites                |
     |                                                |
     `---------- progress/result events --------------+
                        |
                        v
                 queued Qt signals -> UI

FFmpeg/ffprobe are external tools invoked by yt-dlp for formats that need them.
```

The core data paths are:

1. **Analyze:** UI creates an analysis request; a worker calls the analyzer adapter;
   returned metadata is normalized into MediaForge domain models; the UI displays only
   normalized data.
2. **Queue:** The user selects media and options; the coordinator creates a job with a
   stable ID, validates its transition, and persists it before execution.
3. **Download:** A bounded worker creates an isolated yt-dlp session. Progress hooks
   translate third-party dictionaries into typed progress events. UI updates are queued
   onto the Qt thread.
4. **Finalize:** A successful result is recorded in history/archive and the terminal
   job state is persisted. A failure records a sanitized error without stopping peers.
5. **Restart:** Non-terminal persisted jobs are loaded and normalized to a safe
   resumable state. MediaForge does not pretend that an interrupted process is still
   actively downloading.

## Startup and shutdown

The intended startup order is:

1. Resolve application paths.
2. Load configuration that is safe before logging starts.
3. Initialize redacting local logging.
4. Open SQLite and apply versioned, forward-only schema initialization.
5. Detect yt-dlp, FFmpeg, and ffprobe versions/paths.
6. Load unfinished jobs and user preferences.
7. Construct coordinators and the main window.
8. Show the window; keep any slow checks asynchronous.

Shutdown first stops accepting new queue work, requests cancellation, persists stable
job snapshots, closes worker resources, then closes database resources. A forced
operating-system termination may skip graceful shutdown, so progress and state changes
must also be persisted during normal operation at sensible intervals.

## Domain model

The downloader boundary is expressed through focused models rather than raw yt-dlp
option dictionaries spread through the interface. Typical concepts are:

- `AnalysisRequest` / `DownloadRequest`
- `DownloadOptions`
- `MediaMetadata` and playlist/collection entries
- `FormatInfo`
- `DownloadJob`
- `ProgressEvent`
- `DownloadResult`
- `DownloaderEngine` and analyzer interfaces

Domain models contain plain, serializable values where practical. Raw extractor output
is allowed only at the adapter boundary or in an explicitly marked technical-details
field. The application should tolerate missing metadata because extractor fields are
not uniformly available.

### Job state machine

The canonical lifecycle is based on explicit values such as:

```text
CREATED -> ANALYZING -> QUEUED -> DOWNLOADING -> POST_PROCESSING -> COMPLETED
   |          |           |            |                |
   `----------+-----------+------------+----------------+-> FAILED/CANCELLED

FAILED -> QUEUED           (manual or policy-controlled retry)
PAUSED -> QUEUED           (only where resume semantics are supportable)
```

Actual code defines the allowed-transition table and tests it. Terminal states are
`COMPLETED` and `CANCELLED`; `FAILED` can be retried. Collection parents summarize
children but do not conceal an individual child's failure. A display stage such as
"Merging" or "Embedding metadata" is progress detail, not an ad-hoc replacement for
the canonical state.

Cancellation is cooperative. The progress hook observes a cancellation token and asks
yt-dlp to stop through a controlled exception/callback path. Existing final files are
never deleted merely because queue history is removed. Partial-file cleanup, if offered,
must be a distinct explicit action.

## yt-dlp adapter

yt-dlp is a volatile external boundary: extractor fields, error messages, and site
behavior can change without a MediaForge code change. The adapter is responsible for:

- constructing a fresh option set per operation;
- sanitizing and validating application options before translating them to yt-dlp;
- using progress and postprocessor hooks for real progress rather than simulated values;
- normalizing single and collection metadata;
- mapping known exceptions into stable application error categories;
- redacting sensitive values before logs or UI technical details are produced; and
- keeping custom/expert arguments isolated from safe defaults.

The UI never assembles a shell command from URL text. If a subprocess is needed, it is
started with an argument list and `shell=False`. The normal Python API integration also
executes in workers because it is blocking.

### Format selection

Presets compile to constrained yt-dlp format expressions. For example, a maximum 1080p
preset must cap height rather than simply prefer a label, and audio-only must avoid an
unnecessary video stream. Container, codec, HDR/SDR, and compatibility preferences are
applied only to formats returned by the extractor. When separate streams are selected,
the request records that FFmpeg merging will be required.

Size aggregation records provenance:

- **exact** when the extractor supplies reliable sizes for all selected components;
- **estimated** when any component uses an approximate size; and
- **unknown** when the available metadata is insufficient.

## Concurrency and event delivery

One queue coordinator owns scheduling and applies the configured job limit (a modest
default is preferred). Analysis and downloads run in worker threads or isolated worker
tasks, with one yt-dlp instance per operation. SQLite connections are not shared
unsafely across worker threads.

Workers publish immutable snapshots/events. A Qt signal or equivalent queued dispatch
crosses into the UI thread; workers never mutate widgets. Progress persistence is
coalesced so high-frequency hooks do not flood SQLite or the event loop. Queue decisions
are serialized by the coordinator to avoid starting the same job twice.

## Persistence

SQLite stores structured local application state such as:

- schema version;
- queued and terminal jobs;
- download history;
- archive/duplicate identifiers; and
- saved sources if that optional feature is enabled later.

Validated preferences are stored separately in an atomically replaced `settings.json`;
this keeps configuration human-inspectable while the database handles relational and
query-heavy data. Schema creation/migrations are versioned and applied transactionally. Foreign keys are
enabled, writes use parameterized SQL, and externally supplied strings are never
interpolated into SQL. Repository methods return domain records rather than SQLite rows
to UI code. Larger or rapidly changing binary data such as thumbnails is kept in a
bounded filesystem cache, not in normal log records.

Secrets should not be stored in ordinary settings or job rows. Imported authentication
files live in the application's private data area with restrictive permissions where
the operating system supports them. Browser-cookie selection records the source name or
profile reference, never exported cookie values.

Runtime locations are resolved with `platformdirs`:

- Windows uses the appropriate per-user application-data locations.
- macOS uses per-user Application Support/cache/log locations.
- Linux follows XDG data/config/cache/state conventions.

Code must use the path service rather than re-create these rules. If a `portable.mode`
marker exists beside the application (or portable mode is selected through the supported
environment/configuration boundary), writable state is routed beneath
`MediaForgeData/` beside the application. Portable mode can expose credentials and
history to anyone who can read the portable drive, so it is never a security boundary.

## Logging and diagnostics

Application log records are structured and local. Logging performs redaction before a
record reaches a file or UI sink. At minimum, redact cookie content, authorization and
proxy credentials, tokens, sensitive headers, and recognized secret-bearing URL query
parameters. The diagnostic exporter uses an allowlist of files/fields and must never
simply zip the complete data directory.

Errors are mapped into actionable categories such as authentication required, content
unavailable, network error, rate limited, format unavailable, FFmpeg missing, disk full,
output permission error, extractor error, and unknown error. A concise user explanation
can accompany sanitized technical details.

## UI architecture

Qt pages and dialogs consume coordinators/repositories through narrow APIs. Lists that
may contain thousands of playlist or history items use `QAbstractItemModel`-style data
models, proxy filtering/sorting, pagination, or lazy loading; creating one heavyweight
widget per item is avoided. Visible text is kept separate from internal enum/state
values. Theme and accessibility information are centralized rather than patched into
individual controls.

The UI is responsible for:

- collecting intent and showing validated models;
- presenting exact/estimated/unknown distinctions;
- confirming explicit destructive actions;
- showing empty, loading, disabled, failure, and terminal states; and
- maintaining accessible names, keyboard order, focus visibility, and non-color status
  cues.

It is not responsible for extractor option construction, SQL, file deletion, or
authentication-content inspection.

## Trust boundaries

The principal untrusted boundaries are source URLs, extractor metadata, remote
thumbnails, subtitle/media filenames, custom templates and expert arguments, proxy
configuration, imported cookie files, restored database content, and external tool
output. Controls include:

- parsing URLs rather than executing them;
- safe subprocess argument arrays and no unnecessary shell;
- output-root containment and filename sanitization;
- size limits/timeouts for remote assets;
- strict handling of cookie paths and redaction;
- parameterized SQL and versioned schema checks;
- no automatic execution of downloaded content; and
- TLS verification left enabled.

See [SECURITY.md](SECURITY.md) for the threat model and reporting guidance.

## Optional and future components

These extension points must not be mistaken for completed release behavior:

- saved sources can support explicit manual refresh without background scraping;
- notifications and tray integration can subscribe to queue events;
- a verified application updater may be introduced only with a trusted HTTPS release
  source, integrity/signature verification, and rollback planning;
- alternative downloader engines can implement the domain adapter without changing UI
  contracts; and
- platform packaging may add Windows installers, macOS bundles, or Linux AppImage/Flatpak
  artifacts after each is separately tested.

aria2c is an implemented optional transport for direct HTTP(S)/FTP(S) downloads. yt-dlp's
native downloader remains responsible for HLS/DASH fragments and is also the automatic
resume fallback after an aria2c process failure. Application-level worker concurrency is
separate from transport concurrency: queue workers process independent jobs, native
HLS/DASH downloads use bounded concurrent fragments, and aria2c may use up to 16
connections for one compatible direct stream.

## Architectural test strategy

Unit tests cover pure URL parsing, filename sanitization, format selection, state
transitions, duplicate/archive behavior, settings serialization, migrations/repository
operations, and queue scheduling. yt-dlp and time are mocked at those boundaries.
Qt-facing tests use the offscreen backend where suitable. Tests that execute FFmpeg,
contact a source website, read a real browser profile, or inspect a packaged artifact
are explicitly marked integration/manual and are never implied by a passing unit suite.
