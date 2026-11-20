# Manual QA checklist

This is an unexecuted release checklist. Every box is intentionally unchecked; the
document does not claim that a build has passed. Copy it into a dated test record,
record evidence and defects, and mark an item `N/A` only with a reason.

Use only media that is yours, explicitly licensed for the test, or intentionally
published as a downloader test fixture. Do not place personal cookies, private URLs, or
sensitive filenames in screenshots, issue trackers, or attached logs.

## Test record

| Field | Value |
|---|---|
| Application version | |
| Source revision/build number | |
| Artifact path and SHA-256 | |
| Tester/date | |
| Operating system/build | |
| Architecture | |
| Display scale/resolution | |
| Python (source runs only) | |
| PySide6 | |
| yt-dlp | |
| FFmpeg / ffprobe | |
| Packaging mode | source / one-dir / one-file / installer |
| Network notes | |
| Result | PASS / FAIL / BLOCKED |

## Automated preflight

- [ ] Create a clean virtual environment and install the declared development extras.
- [ ] `python -m ruff check .` passes.
- [ ] `python -m mypy src` passes.
- [ ] `python -m pytest -m "not integration"` passes.
- [ ] Relevant opt-in integration tests pass in an approved environment.
- [ ] Test output contains no cookie values, authorization headers, proxy credentials,
      private media URLs, or other secrets.
- [ ] The application imports and starts from `python -m mediaforge`.
- [ ] The `mediaforge` entry point starts the same application.
- [ ] The `mediaforge-gui` entry point starts the same application without an unwanted
      console in the packaged Windows build.

## Installation and first launch

- [ ] Install/run from a standard non-administrator user account.
- [ ] Launch on a machine/profile with no existing MediaForge data.
- [ ] The application creates only expected per-user data/config/cache/log locations.
- [ ] First-run folder selection accepts a valid writable directory.
- [ ] First-run folder selection explains a missing or unwritable directory.
- [ ] Tool detection reports the actual yt-dlp version.
- [ ] Tool detection reports the actual FFmpeg and ffprobe paths/versions.
- [ ] A missing FFmpeg/ffprobe state is understandable and does not crash startup.
- [ ] Startup remains responsive while tool/queue checks complete.
- [ ] Close and relaunch; window, theme, and intended settings persist.
- [ ] Select Khmer under Settings > General, restart, and confirm the navigation, Home,
      collection, queue, history, settings, and About screens use Khmer.
- [ ] In Khmer mode, Qt reports Kantumruy Pro as the application font and Khmer labels
      render without missing-glyph boxes, clipping, or broken combining marks.
- [ ] Switch back to English, restart, and confirm Inter is restored as the application font.
- [ ] Preview and save the Khmer Royal theme; confirm the deep indigo surfaces, gold primary
      controls/headings, warm text, and crimson accents remain readable in every major screen.
- [ ] Restart with Khmer Royal selected and confirm the theme persists without briefly falling
      back to the light palette after startup.
- [ ] No download starts merely because a link is on the clipboard.

## Home, URLs, and analysis

- [ ] The empty state explains the normal Paste, Analyze, and Quick Download paths.
- [ ] Paste a single HTTPS media URL; the input preserves it without executing it.
- [ ] Paste multiple newline-separated URLs; the batch review shows each candidate.
- [ ] Paste prose containing URLs; candidates are extracted without treating arbitrary
      words as URLs.
- [ ] Duplicate URLs are identified and can be removed/reviewed.
- [ ] Invalid, unsupported, non-HTTP, and extremely long input gets an actionable error.
- [ ] Drag-and-drop URL text behaves like paste, if drag-and-drop is enabled.
- [ ] Dropping an arbitrary executable/file never executes it.
- [ ] Start slow analysis; typing, resizing, navigation, and cancellation remain usable.
- [ ] Analysis shows a loading state and prevents accidental duplicate submissions.
- [ ] Missing optional metadata (thumbnail, views, date, size) shows a safe fallback.
- [ ] A broken/oversized thumbnail does not freeze or crash the application.
- [ ] Reanalyzing the same URL uses intentional caching/deduplication behavior.

## Single-media extractor coverage

For each service use a URL the tester is authorized to download. Website compatibility
changes; a service failure must be recorded with the yt-dlp version and sanitized error,
not silently reclassified as a product pass.

- [ ] YouTube: analyze a permitted normal video and verify title/uploader/duration.
- [ ] TikTok: analyze a currently supported permitted URL.
- [ ] Facebook: analyze a currently supported permitted URL.
- [ ] Another yt-dlp extractor: analyze and download a permitted small item.
- [ ] An audio-oriented extractor reports useful audio formats.
- [ ] A supported short/reel/post URL is classified sensibly when metadata permits.
- [ ] A removed item produces `CONTENT_UNAVAILABLE`-style guidance.
- [ ] A private/sign-in-required item produces authentication guidance without claiming
      that cookies guarantee access.
- [ ] An unsupported URL says compatibility depends on yt-dlp and offers technical detail.

## Single download

- [ ] Analyze, select a complete source format, choose a destination, and download.
- [ ] Progress percentage is based on real engine data.
- [ ] Downloaded bytes, total/estimate, speed, and ETA update when supplied.
- [ ] Unknown totals do not display a fabricated percentage or exact size.
- [ ] The current stage changes correctly through download and post-processing.
- [ ] Completion identifies the actual final path.
- [ ] Open file uses the operating system safely and never treats the filename as code.
- [ ] Open containing folder selects/opens the intended directory where supported.
- [ ] Copy source URL and copy output path copy only the requested value.
- [ ] A title containing quotes, shell metacharacters, emoji, and right-to-left text is
      handled as data and cannot execute a command.

## Formats and post-processing

- [ ] Best-quality selection chooses an available valid combination.
- [ ] 4K selection never claims 4K when the extractor does not return it.
- [ ] 1080p selection does not accidentally choose a stream above 1080p.
- [ ] 720p/480p/360p maximum selections honor their caps.
- [ ] Advanced format rows accurately show available format ID, codec, resolution, FPS,
      bitrate, audio codec, container, HDR information, and size when present.
- [ ] Audio-only does not download unnecessary video.
- [ ] Best Audio succeeds for a permitted fixture.
- [ ] MP3 conversion succeeds with FFmpeg and reports conversion as a stage.
- [ ] M4A/Opus conversion or remux follows the requested available output behavior.
- [ ] FLAC and WAV conversion either works with FFmpeg or is clearly unavailable.
- [ ] Separate video/audio formats merge into the requested compatible container.
- [ ] Missing FFmpeg produces an actionable `FFMPEG_MISSING`-style error before or during
      an operation that requires it.
- [ ] A complete source format that needs no FFmpeg remains usable when FFmpeg is absent.
- [ ] Requested manual subtitles download in an available language.
- [ ] Automatic-caption choice is distinguished from manual subtitles.
- [ ] External versus embedded subtitle behavior matches the selected options.
- [ ] Thumbnail/metadata/chapters embedding runs only when selected and supported.
- [ ] An unavailable requested format produces a clear error and permits re-analysis.

## Playlist, channel, and collection

- [ ] Analyze a small permitted playlist without automatically starting all downloads.
- [ ] Analyze a large permitted playlist/channel and monitor UI responsiveness/memory.
- [ ] List rows show stable selection, index, title, duration/date, status, and size state
      when metadata is available.
- [ ] Select All, Select None, and Invert Selection operate on the intended filtered set.
- [ ] Range selection works with keyboard modifiers where supported.
- [ ] Search and title keyword filtering are accurate and responsive.
- [ ] Date and duration filters handle missing metadata explicitly.
- [ ] Short-only and exclude-shorts filters behave correctly where classification data is
      available.
- [ ] Sort does not lose selections or associate a checkbox with the wrong item.
- [ ] Start/end index and maximum-item limits have clear inclusive/exclusive behavior.
- [ ] Download Selected queues only the visible/intended selections.
- [ ] One unavailable playlist entry is reported and remaining entries continue.
- [ ] A mixed-duration list displays/filters unknown and live durations safely.
- [ ] A collection containing duplicate IDs respects the configured duplicate behavior.
- [ ] Thumbnail loading is lazy/cached and failed images use a placeholder.
- [ ] Navigating away and back does not trigger uncontrolled duplicate metadata requests.

## Batch URLs

- [ ] Review 20 mixed valid/invalid/duplicate URL candidates.
- [ ] Remove invalid and duplicate candidates without altering valid URLs.
- [ ] Apply common output/format settings and verify they reach every intended item.
- [ ] Override one item's settings without mutating its peers.
- [ ] Analyze all with bounded concurrency; the UI remains responsive.
- [ ] Queue all and verify jobs have unique stable IDs.
- [ ] A failed analysis does not prevent unrelated candidates from being queued.

## Queue and state transitions

- [ ] Queue multiple downloads and confirm active jobs never exceed configured concurrency.
- [ ] Change concurrency within supported bounds; running jobs are not duplicated.
- [ ] Jobs move only through allowed state transitions.
- [ ] Stage text (merging/converting/finalizing) does not overwrite the canonical state.
- [ ] Cancel a queued job; it never starts.
- [ ] Cancel an active job; it reaches Cancelled without terminating peers.
- [ ] Retry a failed job; attempts/retry state are updated once and work is not duplicated.
- [ ] Automatic retry respects the configured count and delay.
- [ ] Cancel during retry delay prevents the next attempt.
- [ ] Clear completed removes queue records but never deletes downloaded media.
- [ ] Remove one queue item and verify unrelated job ordering is stable.
- [ ] Close during active work using the normal shutdown path; state is saved safely.
- [ ] Force-terminate a disposable test run; restart normalizes unfinished jobs to a safe
      resumable state rather than showing false active progress.
- [ ] Retry/restored download continues a `.part` file when yt-dlp/protocol supports it.
- [ ] Pause/resume either works for a supported case or the control is disabled/explained;
      unsupported protocols never show a false paused state.
- [ ] A postprocessor failure affects only its job and preserves useful diagnostics.

## History, archive, and duplicate handling

- [ ] Completed history records title, source, platform, final filename/path, timestamp,
      quality/format, status, and size when known.
- [ ] Failed/cancelled history behavior matches the documented product decision.
- [ ] Search, filter, and sort operate correctly with non-ASCII titles and many records.
- [ ] Re-download creates a deliberate new job using current settings.
- [ ] Copy URL, open file, and open directory target the selected row.
- [ ] Removing a history entry does not delete its local file.
- [ ] Any separate Delete Local File action names the exact path and requires explicit
      confirmation.
- [ ] Archive/skip-previously-downloaded prevents a known item from being queued again.
- [ ] Disabling archive skip permits an intentional re-download.
- [ ] Archive import rejects malformed/oversized input safely.
- [ ] Archive export contains identifiers needed for duplicate behavior and no cookies.
- [ ] Clearing history does not implicitly clear archive data unless separately chosen.

## Authentication and cookies

Use a disposable test account/profile with permission for the fixture. Treat every
cookie file and browser database as a credential.

- [ ] Import a valid Netscape-format `cookies.txt` from a controlled test location.
- [ ] Reject a malformed or inappropriate file with an actionable explanation.
- [ ] Application UI shows source/status but never cookie names/values unnecessarily.
- [ ] The imported credential copy/reference is stored only in the intended local private
      data area with the strongest practical user-only permissions.
- [ ] Analyze authorized content with the imported test cookies.
- [ ] Select each claimed browser-cookie mode/profile on its supported OS/browser.
- [ ] A locked browser database is explained without corruption or forced copying.
- [ ] Expired cookies produce authentication guidance without exposing their content.
- [ ] Test Authentication performs only the expected request and does not download media.
- [ ] Remove Imported Authentication deletes only managed authentication data after an
      explicit request; the user's original file/browser data is untouched.
- [ ] Logs, queue/history database, command preview, clipboard, notifications, and
      diagnostic export contain no raw cookie values.
- [ ] Browser-cookie mode never uploads the browser database to an application service.
- [ ] DRM/paywall/private content remains unavailable when the account lacks legitimate
      access; the UI does not advertise bypass behavior.

## Settings

- [ ] General, downloads, video, audio, subtitle, network, authentication, and advanced
      settings load with safe defaults.
- [ ] Theme preference persists and System follows a supported OS theme change.
- [ ] Default folder persists and handles a subsequently removed drive/folder.
- [ ] Default quality, format, concurrency, retry, timeout, and template persist.
- [ ] Out-of-range numeric settings are rejected or clamped with a clear indication.
- [ ] A corrupt setting value/database does not crash the entire startup sequence.
- [ ] Proxy password fields are masked and redacted from logs/diagnostics.
- [ ] TLS verification cannot be silently disabled by an ordinary preset.
- [ ] Custom yt-dlp arguments carry a warning and cannot inject a shell command.
- [ ] Resetting settings does not clear history/authentication/downloads without an
      additional explicit action.

## Filename and output-path safety

- [ ] Preview matches the resolved output-template behavior for common presets.
- [ ] Windows-illegal characters are sanitized.
- [ ] Windows reserved basenames such as `CON`, `NUL`, and `COM1` are handled safely.
- [ ] Trailing Windows dots/spaces are removed or safely transformed.
- [ ] POSIX separators and NUL-like invalid input cannot escape the output root.
- [ ] `..`, absolute paths, UNC paths, drive prefixes, and mixed separators from remote
      metadata cannot cause path traversal.
- [ ] Empty/all-invalid titles receive a deterministic fallback.
- [ ] Very long titles/templates are shortened without removing the unique identifier or
      extension needed by duplicate handling.
- [ ] Duplicate filenames follow the selected skip/rename/overwrite behavior.
- [ ] Overwrite requires the documented deliberate setting and never targets a directory.
- [ ] Unicode normalization and case-insensitive collisions behave safely on each target
      filesystem.
- [ ] Organization templates show a preview and remain inside the selected output root.

## File-size and disk protection

- [ ] A known extractor size is labelled Exact only when all selected components are exact.
- [ ] Approximate component/combined sizes are labelled Estimated.
- [ ] Missing information is labelled Unknown and does not become zero bytes.
- [ ] Combined video/audio estimate accounts for both selected streams.
- [ ] A target with obviously insufficient free space produces a warning before transfer.
- [ ] Unknown size does not block an otherwise valid download solely for being unknown.
- [ ] A drive becoming full during download maps to a useful disk-full error.
- [ ] Aggregate playlist estimation handles unknown members without a fake exact total.

## Network and source failures

- [ ] Disconnect during analysis; receive a network-oriented explanation and retry path.
- [ ] Disconnect during download; the job fails/retries without freezing peers or UI.
- [ ] Trigger/configure a timeout and verify configured retry policy.
- [ ] HTTP 403/access denied maps to guidance about updates or authorized cookies.
- [ ] HTTP 404/removed content maps to content unavailable.
- [ ] HTTP 429/rate limit maps to rate-limited guidance and does not aggressively retry.
- [ ] DNS/TLS failure retains verification and does not suggest disabling TLS.
- [ ] Proxy connection failure redacts credentials from user and technical detail.
- [ ] Geo-restricted content gives a factual availability message and does not advertise
      circumvention.
- [ ] A changed/broken extractor gives an update suggestion and sanitized details.
- [ ] Network recovery permits a deliberate retry.
- [ ] A configured bandwidth limit is respected, if rate limiting is exposed in the build.

## UI and accessibility

- [ ] Review every primary page in Light theme.
- [ ] Review every primary page in Dark theme.
- [ ] Review System theme on a platform where system theme detection is supported.
- [ ] Inspect empty, loading, error, disabled, hover, pressed, focus, active, and terminal
      states.
- [ ] Resize to the documented minimum size; controls remain reachable and text does not
      overlap.
- [ ] Resize to a large monitor; layout does not stretch into unreadable lines or gaps.
- [ ] Test 100%, 125%, 150%, and 200% Windows display scaling as available.
- [ ] Test Retina/high-DPI behavior on a claimed macOS build.
- [ ] Icons, thumbnails, borders, and typography remain sharp enough at high DPI.
- [ ] Long translated-style strings, long paths, and long titles elide/wrap with tooltips
      where appropriate rather than overlapping.
- [ ] Navigate primary actions using only keyboard.
- [ ] Tab order is logical and visible focus never disappears.
- [ ] Enter/Space activate the expected focused control; Escape closes only the intended
      dialog.
- [ ] Accessible names describe icon-only buttons and important progress controls.
- [ ] Queue status is conveyed through text/icon as well as color.
- [ ] Contrast remains readable in both themes, including disabled and error text.
- [ ] Screen reader identifies URL input, navigation, selection controls, status, and
      important error dialogs on at least the primary Windows target.
- [ ] Animations are subtle and do not block interaction.

## Clipboard, notifications, tray, and optional features

Only execute these sections if the build exposes the feature; otherwise mark each item
`N/A` with the release decision.

- [ ] Clipboard watching is off by default or follows an explicit first-run choice.
- [ ] Enabling it detects a newly copied candidate once and avoids duplicate prompts.
- [ ] Clipboard watching never downloads unless a separate explicit auto-download option
      exists and was enabled deliberately.
- [ ] Disabling it stops observation immediately.
- [ ] Notifications report important completion/failure without one message per minor event.
- [ ] Notification text does not reveal sensitive/private URLs or filenames on a lock screen.
- [ ] Tray Open/Paste/Pause/Resume/Exit target the correct running instance.
- [ ] Close behavior (ask/minimize/exit) matches the user's setting and is not ambiguous.
- [ ] aria2c is used only when explicitly enabled, installed, and compatible with the URL;
      a process failure preserves partial data and automatically retries with yt-dlp's
      native downloader.
- [ ] With Node.js 22+ or Deno installed, a YouTube video analysis does not report the
      missing JavaScript-runtime warning and returns current formats.
- [ ] Saved-source refresh is user initiated and does not become intrusive background
      scraping.

## Local persistence and recovery

- [ ] New SQLite schema initializes correctly.
- [ ] Upgrade from every supported earlier schema preserves expected data.
- [ ] An injected migration failure rolls back without leaving a half-upgraded schema.
- [ ] Foreign-key behavior and duplicate constraints match repository expectations.
- [ ] Rapid progress events do not create uncontrolled database growth or UI stalls.
- [ ] Two attempted application instances follow the documented database/instance policy.
- [ ] A temporarily locked database produces bounded retry or a useful error.
- [ ] A malformed/corrupt disposable database fails safely and retains recovery evidence.
- [ ] No cookie value, authorization header, or proxy password exists in ordinary tables.
- [ ] Removing application queue/history records never removes unrelated filesystem data.
- [ ] With a `portable.mode` marker beside a packaged test copy, all managed writable
      state and its portable default downloads route beneath `MediaForgeData/`.
- [ ] Portable mode does not also modify the normal per-user application-data locations.
- [ ] Removing the marker returns a new run to normal per-user paths without silently
      deleting or migrating portable data.
- [ ] Portable mode in an unwritable application directory fails with a useful error and
      does not fall back to an unintended location.

## Logs, diagnostics, security, and privacy

- [ ] Debug, Info, Warning, and Error records route to the intended local destination.
- [ ] Log rotation/retention prevents unbounded growth.
- [ ] Cookie values are redacted in normal and exceptional paths.
- [ ] Authorization headers, tokens, proxy credentials, and sensitive query parameters are
      redacted.
- [ ] Command/config preview is sanitized.
- [ ] Exported diagnostics use an allowlist and exclude authentication files/database
      content that is not essential.
- [ ] Clearing logs targets only managed log files after explicit action.
- [ ] Malicious URL/title/template strings cannot inject log lines that impersonate
      unrelated records without escaping/structure.
- [ ] HTTPS certificate verification remains enabled.
- [ ] No application analytics/telemetry request occurs in a default run.
- [ ] Network inspection shows only requests expected for extraction/download, remote
      thumbnails, and explicitly invoked update checks.
- [ ] Download history, URLs, filenames, settings, and browser data are not uploaded by
      MediaForge.
- [ ] Downloaded files are not automatically executed after completion.
- [ ] Removing history does not remove files; deleting a local file is separate and exact.
- [ ] Diagnostic/crash dialogs do not expose secrets on screen by default.

## Performance and endurance

Measure rather than relying on visual impression. Record peak memory, sustained CPU,
database size, and UI responsiveness where practical.

- [ ] Analyze one URL.
- [ ] Analyze a batch of 20 URLs with bounded concurrency.
- [ ] Review/import a batch of 100 URLs without multi-second UI stalls on each keystroke.
- [ ] Display/filter/sort a large playlist using a model/lazy strategy rather than one
      heavyweight widget per row.
- [ ] Scroll a thumbnail-heavy list while images load and fail.
- [ ] Run multiple downloads up to the configured safe limit.
- [ ] Change filters repeatedly; selections remain correct and memory stabilizes.
- [ ] Run for an extended download session; logs/cache/database stay bounded as designed.
- [ ] Restart with substantial queue/history data; startup remains responsive.
- [ ] Cancel all work and exit; no worker prevents normal process termination.

## Frozen build and installer

- [ ] Build with `packaging\mediaforge.spec` from a clean environment.
- [ ] Review PyInstaller warnings and account for every relevant missing import/library.
- [ ] Inspect artifact contents for developer files, user data, and secrets.
- [ ] Launch the exact artifact on a clean Windows VM with no Python installation.
- [ ] Verify both FFmpeg-absent and approved FFmpeg-present behavior.
- [ ] Verify there is no unwanted console window in the release GUI build.
- [ ] Application name, icon, version, architecture, and file properties are correct.
- [ ] Start Menu/Desktop shortcuts target the expected executable, if an installer exists.
- [ ] Upgrade installation preserves intended settings/history and does not duplicate data.
- [ ] Uninstall never deletes user downloads and handles application data according to an
      explicit documented choice.
- [ ] Installer and executables verify their production signatures, if this is a signed
      release.
- [ ] Published SHA-256 equals the exact tested artifact.
- [ ] Third-party notices and redistribution obligations match included components.
- [ ] Malware/security scanning has a reviewed result for the final artifact.

## Platform-specific pass

### Windows

- [ ] Test supported Windows versions with normal user permissions.
- [ ] Test spaces, Unicode, long-but-supported paths, a different drive, and a UNC path if
      the release claims UNC support.
- [ ] Theme detection, folder opening, taskbar behavior, and per-monitor DPI work.
- [ ] Application-data paths do not fall back into Program Files or the current directory.

### macOS (only for a claimed macOS release)

- [ ] `.app` starts through Finder and passes intended Gatekeeper/notarization checks.
- [ ] Retina, system theme, Application Support paths, Finder reveal, and keychain/browser
      cookie behavior work.
- [ ] Test each claimed Intel/Apple Silicon architecture.

### Linux (only for a claimed Linux release)

- [ ] Test each claimed distribution/baseline and package type.
- [ ] Exercise supported Wayland and/or X11 sessions.
- [ ] XDG locations, system theme, file-manager opening, desktop entry, and bundled/system
      FFmpeg policy work.

## Release sign-off

- [ ] All failures have linked defects and explicit release dispositions.
- [ ] Every `N/A` has a recorded reason.
- [ ] Known limitations in release notes match observed behavior.
- [ ] Security and privacy documents match the exact artifact.
- [ ] The tested artifact hash matches the candidate for publication.
- [ ] Product owner, engineering, QA, and security/release owners have recorded approval
      according to the project's actual governance.
