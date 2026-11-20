You are a Principal Software Architect, Senior Python Engineer, Desktop Application Engineer, UI/UX Designer, DevOps Engineer, Security Engineer, and QA Engineer.

Your mission is to design and build a production-quality desktop application for downloading publicly accessible or user-authorized media from supported websites.

The application must be professional enough to distribute as a commercial-grade desktop product.

Working name:

**MediaForge Downloader**

The name must be easy to replace later.

---

# 0. IMPORTANT — DO NOT START CODING IMMEDIATELY

Before creating, deleting, installing, or modifying anything, analyze the current computer and development environment.

Run safe read-only diagnostics first.

Detect and report:

- Operating system
- OS version
- CPU architecture
- CPU model if available
- Number of CPU cores
- Available RAM
- Available disk space
- GPU if relevant
- Current shell
- Current working directory
- Python installations
- Python version
- pip version
- Existing virtual environments
- PATH configuration
- Git installation/version
- FFmpeg installation/version/path
- ffprobe installation/version/path
- yt-dlp installation/version/path
- Node.js installation if present
- package managers available:
  - pip
  - uv
  - winget
  - Chocolatey
  - Homebrew
  - apt
  - etc.
- aria2 / aria2c availability
- existing project files
- write permissions
- internet/network availability if safe to test
- whether the environment is Windows, macOS, or Linux

Do NOT expose passwords, authentication tokens, browser secrets, cookies, or private keys.

After analyzing the machine, print a concise:

## Environment Analysis

Include:

1. What is already installed
2. What is missing
3. What should be installed
4. Recommended technology choices for this specific computer
5. Potential compatibility problems
6. Proposed project directory
7. Proposed implementation plan

Prefer using existing compatible tools instead of unnecessarily installing duplicates.

After the analysis, continue automatically unless a truly destructive or security-sensitive action requires user approval.

---

# 1. PRODUCT GOAL

Build an extremely polished desktop media downloader using:

- Python
- yt-dlp as the primary extraction/downloading engine
- FFmpeg / ffprobe
- PySide6 / Qt for the desktop UI
- optional aria2c acceleration when appropriate
- SQLite for local structured data where appropriate

The application should support URLs handled by yt-dlp and compatible extractors, including platforms such as:

- YouTube
- TikTok
- Facebook
- Instagram
- X / Twitter
- Vimeo
- Reddit
- Twitch
- SoundCloud
- Dailymotion
- Pinterest
- Tumblr
- Bilibili
- and other services supported by the installed yt-dlp version

Do not falsely claim that literally every website is supported.

The UI should say something such as:

“Supports hundreds of websites through the yt-dlp extraction engine.”

Respect website terms, copyright, authentication requirements, and applicable laws. The software must be designed for content that the user is authorized to access or download.

---

# 2. SUPPORTED DOWNLOAD MODES

The application should intelligently recognize URLs representing:

- Single video
- Audio
- Playlist
- Channel
- Creator/profile
- User uploads
- Album
- Collection
- Shorts
- Reels
- Posts
- Stories where technically supported and authorized
- livestreams where supported
- clips
- multiple URLs pasted simultaneously

When a URL is pasted, asynchronously analyze it and determine its likely type.

Never freeze the GUI during metadata extraction.

---

# 3. PROFESSIONAL UI/UX

Create a beautiful modern application.

Primary inspiration:

- modern Windows 11 apps
- macOS-quality polish
- Spotify
- Linear
- Arc
- modern download managers

Do not create a basic Tkinter-looking utility.

Use PySide6.

Design requirements:

- elegant spacing
- modern typography
- responsive layout
- rounded cards
- subtle borders
- professional iconography
- clear hierarchy
- keyboard accessibility
- tooltips
- rich empty states
- skeleton/loading states
- progress animations
- tasteful micro-interactions
- dark mode
- light mode
- system theme
- persistent theme preference
- high-DPI support
- scalable interface

Avoid excessive animation.

Suggested main layout:

LEFT SIDEBAR

- Home
- Downloads
- Completed
- Queue
- History
- Subscriptions / Profiles
- Browser / Supported Sites
- Settings
- About

MAIN HOME PAGE

Large URL input:

“Paste video, playlist, channel, profile, or supported media URL…”

Buttons:

- Paste
- Analyze
- Download

Support drag-and-drop URLs/text where possible.

Under the URL bar show:

- recent URLs
- clipboard detection option
- smart quick actions

Once analyzed, show a professional media card containing:

- thumbnail
- title
- uploader/channel
- platform
- duration
- upload date if available
- views if available
- media type
- playlist count if applicable
- approximate size when calculable

---

# 4. DOWNLOAD CONFIGURATION PANEL

Provide understandable presets.

Video presets:

- Best Quality
- 2160p / 4K
- 1440p
- 1080p
- 720p
- 480p
- 360p

Audio presets:

- Best Audio
- MP3
- M4A
- Opus
- FLAC when conversion is appropriate
- WAV

Allow quality selection based on formats actually available for the URL.

Advanced format selection should display:

- format ID
- codec
- resolution
- FPS
- bitrate
- audio codec
- file size estimate
- container
- HDR if detectable

Containers:

- MP4
- MKV
- WebM
- source/original where possible

Audio conversion:

- MP3
- M4A
- AAC
- Opus
- FLAC
- WAV

---

# 5. PLAYLIST / CHANNEL / PROFILE EXPERIENCE

For playlist/channel/profile URLs, do NOT blindly start downloading everything.

Analyze metadata first.

Display a selectable table/grid.

Columns may include:

- checkbox
- #
- thumbnail
- title
- duration
- date
- status
- estimated size

Features:

- Select All
- Select None
- Invert Selection
- select range
- search
- filter
- sort
- download selected
- exclude Shorts
- include only Shorts
- date range filtering
- duration filtering
- title keyword filtering
- max item count
- start index
- end index
- skip previously downloaded items

For large channels/playlists, use pagination, lazy loading, virtualized widgets, or another memory-efficient mechanism.

The UI must remain responsive with thousands of entries.

---

# 6. DOWNLOAD QUEUE

Implement a robust queue system.

Every download job should display:

- thumbnail
- title
- source platform
- progress %
- downloaded bytes
- total bytes
- transfer speed
- ETA
- current stage
- destination path

Stages could include:

- Waiting
- Analyzing
- Downloading Video
- Downloading Audio
- Merging
- Converting
- Embedding Metadata
- Finalizing
- Completed
- Paused
- Retrying
- Failed
- Cancelled

Controls:

- Pause when technically supported
- Resume
- Cancel
- Retry
- Restart
- Open file
- Open containing folder
- Copy source URL
- Remove from queue
- Clear completed

Support configurable simultaneous downloads.

Default concurrency should be safe, perhaps 2–4 jobs depending on the machine.

Do not blindly maximize concurrency.

---

# 7. PERFORMANCE ARCHITECTURE

Speed is extremely important, but reliability matters more than reckless concurrency.

The GUI thread must never perform blocking extraction/download work.

Use a proper job architecture.

Possible design:

- Qt main thread = UI only
- worker thread pool / subprocess jobs = download engine
- asynchronous event communication
- thread-safe event/state updates

yt-dlp can be integrated through Python APIs where practical.

For isolation and stability, subprocess execution may also be used selectively.

Choose the architecture deliberately and document the reason.

Implement:

- configurable concurrent downloads
- chunking where supported
- fragment concurrency where appropriate
- retry policies
- exponential retry delay
- HTTP timeout settings
- graceful cancellation
- download continuation
- `.part` files
- crash recovery
- persistent queue
- duplicate detection

Optionally support aria2c when it actually improves compatible downloads.

Do NOT claim impossible “unlimited” speed.

Download performance is constrained by:

- origin server
- ISP
- CDN
- selected protocol
- platform throttling
- CPU/disk performance

---

# 8. COOKIES AND AUTHENTICATION

Provide a professional Cookies section.

Support:

1. Import Netscape-format cookies.txt
2. Use cookies from supported locally installed browsers through yt-dlp when technically available
3. Select browser where appropriate
4. Remove imported cookies
5. Display cookie source/status
6. Test authentication against a URL without exposing cookie contents

Security requirements:

- never display sensitive cookie values
- never write cookie values to normal application logs
- never upload cookies anywhere
- keep authentication data local
- use restrictive local file permissions where supported
- warn users to protect cookie files
- provide a one-click option to remove imported authentication data

Do not attempt to bypass DRM, paid-access restrictions, or other technical access controls.

---

# 9. SMART CLIPBOARD

Optional setting:

“Watch clipboard for supported media links.”

When enabled:

- detect newly copied URLs
- validate them
- avoid duplicates
- show a subtle notification/card

Do NOT automatically download unless the user explicitly enables such a setting.

Add:

- Paste & Analyze
- Paste & Quick Download

---

# 10. BATCH URL SUPPORT

Allow users to paste:

- one URL
- multiple lines of URLs
- text containing URLs

Extract valid candidate URLs.

Provide a batch review dialog.

Allow:

- remove invalid URLs
- remove duplicates
- analyze all
- download all
- assign common settings
- override settings per item

---

# 11. DOWNLOAD HISTORY

Store history locally.

Fields:

- title
- source URL
- platform
- downloaded filename
- output path
- timestamp
- quality
- format
- status
- size

Features:

- search
- filters
- sort
- re-download
- copy URL
- open file
- open directory
- remove history entry
- clear history

Important:

Removing history must not delete files unless the user explicitly chooses a separate “Delete local file” action.

---

# 12. DOWNLOAD ARCHIVE

Use yt-dlp archive functionality or a robust equivalent.

Prevent duplicates in:

- playlists
- channels
- profiles
- recurring jobs

Allow:

“Skip media downloaded previously.”

Provide archive import/export.

---

# 13. SUBSCRIPTIONS / WATCHED PROFILES

Optional advanced feature.

Allow saving channels/profiles/playlists for later manual refresh.

Users can:

- save source
- rename it
- refresh
- see new items
- download new items

Do not implement intrusive background scraping.

If scheduled checks are eventually implemented, make the behavior explicit and user controlled.

---

# 14. FILENAME TEMPLATE SYSTEM

Provide friendly presets:

- Title
- Title + ID
- Uploader - Title
- Date - Title
- Playlist Index - Title

Advanced users can customize yt-dlp output templates.

Show a live filename preview.

Safely sanitize filenames for:

- Windows
- macOS
- Linux

Handle:

- illegal characters
- reserved filenames
- path length problems
- duplicate filenames

---

# 15. ORGANIZATION RULES

Optional folder organization:

- Platform / Title
- Creator / Title
- Playlist / Index - Title
- Year / Month
- custom template

Show preview before download.

---

# 16. METADATA OPTIONS

Checkboxes:

- Embed thumbnail
- Write thumbnail
- Embed metadata
- Write metadata JSON
- Write description
- Download subtitles
- Embed subtitles
- Download automatic captions
- Download chapters
- Embed chapters
- Preserve timestamps
- Download comments where supported and explicitly requested

Subtitle controls:

- language
- manually created
- auto-generated
- subtitle format
- embed versus external file

---

# 17. THUMBNAILS

Display thumbnails efficiently.

Use caching.

Do not repeatedly redownload identical images.

Cache rules should include:

- maximum disk cache size
- clear cache action
- graceful handling of broken images

Use a placeholder when thumbnail retrieval fails.

---

# 18. FILE SIZE ESTIMATION

When metadata allows, show expected download size.

Clearly distinguish:

- Exact
- Estimated
- Unknown

For merged video/audio formats calculate combined estimates where possible.

Never present an estimate as exact when it is not.

---

# 19. DISK SPACE PROTECTION

Before large downloads:

- check target drive free space
- compare to known/estimated required size
- warn when disk space appears insufficient

For playlists/channels, estimate aggregate size when feasible.

Do not block downloads solely because size is unknown.

---

# 20. NETWORK RELIABILITY

Handle:

- temporary disconnection
- timeout
- throttling
- HTTP errors
- rate limits
- unavailable media
- private media
- sign-in-required media
- removed media
- geo restrictions
- invalid URLs

Errors shown to users must be understandable.

Bad:

“ERROR 403 extractor failed”

Better:

“Access was denied by the website. Try updating yt-dlp or using authorized browser cookies.”

Also provide a collapsible technical detail section.

---

# 21. FAILURE RECOVERY

A single failed item must never crash the entire queue.

Add:

- automatic retries
- manual retry
- retry failed jobs
- continue playlist after individual errors
- preserve unfinished state
- restore queue after restart

---

# 22. LOGGING

Implement structured local logs.

Levels:

- Debug
- Info
- Warning
- Error

Features:

- log viewer
- copy log
- export diagnostic log
- clear logs

Redact:

- cookies
- tokens
- authorization headers
- secrets
- sensitive query parameters where applicable

Provide a diagnostic bundle that avoids exporting private authentication data.

---

# 23. SETTINGS PAGE

Sections:

## General

- language
- theme
- launch behavior
- remember window position
- clipboard detection
- notification preferences

## Downloads

- default folder
- default quality
- default format
- concurrent jobs
- retries
- rate limits
- filename template
- overwrite behavior
- duplicate behavior

## Video

- preferred codecs
- HDR preference
- format priority

Possible preferences:

- AV1
- VP9
- H.264

## Audio

- preferred format
- bitrate
- metadata
- artwork

## Subtitles

- languages
- auto captions
- embed

## Network

- proxy configuration
- timeout
- retry delay
- rate limit
- optional aria2 integration

Do not build features intended to circumvent access restrictions.

## Authentication

- cookies.txt
- browser cookies
- clear authentication data

## Advanced

- yt-dlp arguments
- FFmpeg path
- yt-dlp path
- temporary directory
- fragment concurrency
- debugging

Warn users that custom arguments can cause failures.

---

# 24. DEPENDENCY MANAGEMENT

Create an isolated Python environment.

Prefer a modern, reproducible dependency workflow.

Create:

- `pyproject.toml`
- dependency lock strategy where appropriate
- clear development instructions

Core dependencies should be kept minimal.

Potential libraries:

- PySide6
- yt-dlp
- platformdirs
- requests/httpx only if genuinely required
- SQLite through Python standard library or carefully chosen ORM if justified

Avoid adding libraries merely for convenience.

---

# 25. FFMPEG MANAGEMENT

Detect FFmpeg automatically.

If unavailable:

- explain why it is needed
- provide platform-appropriate installation guidance
- optionally support bundled binaries later if licensing/distribution strategy permits

Do not silently download arbitrary executables from untrusted locations.

Show paths/version under:

Settings → Advanced → Tools

Example:

yt-dlp: 202x.xx.xx  
FFmpeg: x.x.x  
ffprobe: x.x.x

---

# 26. YT-DLP UPDATE SYSTEM

Because extractors change frequently, make updating yt-dlp easy.

Provide:

“Check yt-dlp update”

If packaged in a way where direct self-update is unsafe, clearly explain the correct updater mechanism instead.

Do not corrupt the packaged application by blindly running pip updates inside a frozen binary.

Architect the distribution/update strategy correctly.

---

# 27. APPLICATION UPDATE ARCHITECTURE

Design application versioning from the beginning.

Include:

- semantic version
- build version
- About page
- changelog capability

Do not implement insecure arbitrary-code remote updating.

If auto-update is implemented later, require:

- HTTPS
- trusted release source
- cryptographic verification/signatures when feasible
- rollback considerations

---

# 28. DATABASE

Use SQLite where structured persistence is useful.

Suggested tables:

- downloads
- jobs
- history
- settings
- saved_sources
- archives

Use migrations or versioned schema initialization.

Do not store secrets in plain database fields when unnecessary.

---

# 29. PROJECT ARCHITECTURE

Use clean separation of concerns.

Possible structure:

```text
mediaforge/
│
├── app/
│   ├── main.py
│   ├── bootstrap.py
│   │
│   ├── core/
│   │   ├── config.py
│   │   ├── paths.py
│   │   ├── logging.py
│   │   ├── events.py
│   │   └── constants.py
│   │
│   ├── downloader/
│   │   ├── engine.py
│   │   ├── analyzer.py
│   │   ├── formats.py
│   │   ├── queue.py
│   │   ├── jobs.py
│   │   ├── archive.py
│   │   ├── cookies.py
│   │   └── progress.py
│   │
│   ├── database/
│   │   ├── database.py
│   │   ├── models.py
│   │   └── migrations.py
│   │
│   ├── services/
│   │   ├── clipboard.py
│   │   ├── thumbnails.py
│   │   ├── notifications.py
│   │   ├── updates.py
│   │   └── diagnostics.py
│   │
│   ├── ui/
│   │   ├── main_window.py
│   │   ├── theme.py
│   │   ├── pages/
│   │   ├── dialogs/
│   │   ├── widgets/
│   │   └── models/
│   │
│   └── resources/
│       ├── icons/
│       └── translations/
│
├── tests/
│
├── scripts/
│
├── docs/
│
├── pyproject.toml
├── README.md
├── LICENSE
└── .gitignore
```

Modify this structure if a better architecture becomes evident.

Do not put the entire application into one Python file.

---

# 30. STATE MANAGEMENT

Use explicit job models.

Each job should have an ID and state machine.

Possible states:

```text
CREATED
ANALYZING
QUEUED
DOWNLOADING
POST_PROCESSING
PAUSED
COMPLETED
FAILED
CANCELLED
```

State transitions must be controlled and testable.

Avoid fragile UI code that infers application state from text labels.

---

# 31. DOWNLOAD ENGINE ABSTRACTION

Create an abstraction layer around yt-dlp.

The UI should not directly construct giant yt-dlp dictionaries everywhere.

Example conceptual design:

```python
DownloadRequest
DownloadOptions
MediaMetadata
FormatInfo
DownloadJob
ProgressEvent
DownloadResult
DownloaderEngine
```

This will allow future support for alternative engines without rewriting the UI.

---

# 32. FORMAT SELECTION ENGINE

Build robust format-selection logic.

Examples:

Best quality:

```text
bestvideo*+bestaudio/best
```

But choose container/codec intelligently.

1080p preference should not accidentally select 4K.

Audio-only should not download unnecessary video.

When FFmpeg merging is required, communicate that stage in the UI.

Prefer compatible combinations where practical.

---

# 33. ADVANCED VIDEO FEATURES

Where supported:

- resolution filtering
- FPS preference
- HDR preference
- SDR preference
- codec priority
- container preference
- filesize limits

Example:

“Maximum resolution: 1080p”

Allow:

“Prefer smaller efficient codec”

or

“Prefer maximum compatibility”

Maximum compatibility might prioritize:

- MP4
- H.264
- AAC

while efficiency could prefer:

- AV1
- VP9
- Opus

depending on actual available formats.

---

# 34. QUICK DOWNLOAD MODE

Provide a one-click workflow.

User pastes URL.

The application applies saved defaults and downloads.

Optional button:

“Quick Download”

Normal:

“Analyze”

This lets beginners avoid advanced configuration.

---

# 35. EXPERT MODE

Provide an optional Advanced/Expert interface.

Expose:

- yt-dlp format expression
- custom output template
- extra arguments
- postprocessor configuration
- extractor arguments
- concurrent fragments
- proxy
- custom headers where appropriate

Never expose insecure options by default.

Clearly warn about unsupported arguments.

---

# 36. SEARCH AND FILTERING

Across large lists support:

- search by title
- uploader
- platform
- status
- date
- resolution

Use efficient filtering.

Do not rebuild thousands of widgets on every keystroke.

---

# 37. NOTIFICATIONS

Optional desktop notifications:

- download completed
- playlist completed
- all downloads complete
- important failure

Do not spam a notification for every small operation.

---

# 38. SYSTEM TRAY

Optional system tray functionality.

Actions:

- Open MediaForge
- Paste & Analyze
- Pause Queue
- Resume Queue
- Show Active Downloads
- Exit

Closing behavior should be configurable:

- minimize to tray
- exit application
- ask

---

# 39. DRAG AND DROP

Support dropping:

- URL text
- `.txt` URL lists
- cookie files in the Cookies settings screen where safe

Validate files before processing.

Never execute dropped files.

---

# 40. ACCESSIBILITY

Support:

- keyboard navigation
- visible focus indicators
- readable contrast
- screen-reader-friendly accessible names where possible
- text scaling
- logical tab order

Do not rely solely on color for job state.

---

# 41. INTERNATIONALIZATION

Architect UI strings for translation.

Do not hardcode every visible string deep inside business logic.

English can be the first language.

Make future localization straightforward.

---

# 42. SECURITY

Security is mandatory.

Do not:

- execute URLs
- use shell=True unnecessarily
- interpolate untrusted URL text into shell commands
- log cookies
- log authorization headers
- execute filenames
- blindly trust metadata filenames
- silently disable TLS verification
- download executables from arbitrary URLs

Use safe subprocess argument arrays.

Validate filesystem paths.

Handle malicious media titles safely.

Treat metadata from websites as untrusted input.

---

# 43. PRIVACY

Application should operate locally by default.

No analytics or telemetry unless separately implemented as explicit opt-in.

Do not upload:

- download history
- URLs
- cookies
- browser data
- filenames

Include a privacy statement in the application/About documentation.

---

# 44. TESTING

Create meaningful automated tests.

At minimum test:

- filename sanitization
- format selection
- state transitions
- settings persistence
- database operations
- queue logic
- URL extraction
- duplicate detection
- archive behavior

Avoid tests that repeatedly hit live websites unless categorized as explicit integration tests.

Mock yt-dlp when appropriate.

---

# 45. MANUAL QA CHECKLIST

Create `docs/QA_CHECKLIST.md`.

Include tests for:

Single media:

- YouTube
- supported TikTok URL
- supported Facebook URL
- other supported extractor

Playlist:

- small playlist
- large playlist
- unavailable item
- mixed-duration list

Authentication:

- cookies.txt
- browser-cookie mode
- expired cookies

Formats:

- 4K
- 1080p
- audio-only
- subtitles
- merged audio/video

Queue:

- multiple downloads
- cancel
- retry
- restart recovery

UI:

- dark mode
- light mode
- resizing
- high DPI
- keyboard navigation

Network:

- disconnect
- timeout
- HTTP error

Storage:

- unavailable output directory
- low disk space
- duplicate filename

---

# 46. PACKAGING

Make the project distributable.

For Windows prioritize:

- PyInstaller or Nuitka after evaluating tradeoffs
- proper application icon
- version metadata
- clean output directory

Eventually support:

```text
MediaForge.exe
```

Prefer a GUI executable that does not flash a console window.

Also consider:

- installer
- Start Menu shortcut
- Desktop shortcut option
- uninstall support

Potential installer:

- Inno Setup

But keep packaging scripts isolated from core application code.

For macOS/Linux, document packaging strategy even if Windows is the first target.

---

# 47. PORTABLE MODE

Consider optional portable mode.

Example:

If a marker file exists:

```text
portable.mode
```

store:

- settings
- database
- logs
- cache

beside the application instead of the standard OS application-data folder.

Only implement if it does not complicate the first stable release excessively.

---

# 48. CRASH HANDLING

Unexpected errors should:

- not silently disappear
- create a sanitized crash log
- show an understandable error dialog
- offer “Copy diagnostic information”
- protect cookies/secrets from the report

Restore the previous queue when safe.

---

# 49. STARTUP SEQUENCE

Target flow:

```text
Start application
↓
Load configuration
↓
Initialize logging
↓
Open database
↓
Check schema
↓
Detect yt-dlp
↓
Detect FFmpeg
↓
Restore unfinished queue
↓
Show main window
```

Heavy checks should happen asynchronously after the window becomes responsive when possible.

---

# 50. FIRST-RUN EXPERIENCE

On first launch, use a compact onboarding flow.

Step 1:

Welcome to MediaForge

Step 2:

Select default download folder

Step 3:

Check tools

- yt-dlp
- FFmpeg

Step 4:

Choose default mode

- Best Video
- 1080p
- Best Audio

Step 5:

Finish

Do not overwhelm new users.

Advanced options belong in Settings.

---

# 51. HOME SCREEN EMPTY STATE

Create a polished empty state.

Example:

“Paste a media URL to get started.”

Secondary text:

“Download videos, audio, playlists, channels, and creator collections from supported sites.”

Actions:

- Paste Link
- Open Batch List
- View Supported Sites

---

# 52. SUPPORTED SITES PAGE

Do not manually maintain a fake static list of “all websites.”

Query yt-dlp extractor information where practical.

Allow:

- search supported extractors
- platform name
- extractor name

Explain:

“Website compatibility can change when platforms update.”

---

# 53. COMMAND PREVIEW

Expert option:

“Show generated command/configuration”

Provide a sanitized preview useful for debugging.

Never show:

- raw cookie values
- authorization headers
- sensitive tokens

---

# 54. PROXY SUPPORT

Allow legitimate proxy configuration.

Possible settings:

- None
- HTTP
- HTTPS
- SOCKS

Do not advertise this as a way to bypass access restrictions.

Hide proxy passwords in the UI.

Redact them from logs.

---

# 55. RATE LIMITS

Allow users to intentionally limit bandwidth.

Examples:

- Unlimited
- 1 MB/s
- 5 MB/s
- 10 MB/s
- Custom

Useful when sharing a connection.

---

# 56. POST-DOWNLOAD ACTIONS

Optional settings:

- open folder
- notification
- copy output path

Do not automatically execute downloaded media.

---

# 57. CONTEXT MENU

For download items:

- Pause
- Resume
- Retry
- Cancel
- Open File
- Open Folder
- Copy URL
- Copy File Path
- Show Details
- Remove

For failed jobs:

- View Error
- Retry
- Retry with Cookies
- Re-analyze

---

# 58. DETAILS DIALOG

Each job should have a detailed view.

Sections:

- General
- Media
- Download
- Source
- Technical
- Log

Display:

- ID
- URL
- extractor
- title
- uploader
- duration
- selected format
- output path
- bytes
- speed
- ETA
- created time
- completion time
- retries

---

# 59. ERROR DESIGN

Map technical failures into useful categories.

Examples:

```text
AUTHENTICATION_REQUIRED
CONTENT_UNAVAILABLE
NETWORK_ERROR
RATE_LIMITED
FORMAT_UNAVAILABLE
FFMPEG_MISSING
DISK_FULL
OUTPUT_PERMISSION_ERROR
EXTRACTOR_ERROR
UNKNOWN_ERROR
```

The UI should provide actionable suggestions based on the category.

---

# 60. DEVELOPMENT QUALITY RULES

Required standards:

- type hints
- docstrings where useful
- small focused functions
- no huge god classes
- no circular imports
- consistent naming
- structured logging
- exception hierarchy
- central configuration
- deterministic paths
- unit tests
- linting
- formatting

Recommended:

- Ruff
- mypy or Pyright where practical
- pytest

Do not overengineer simple functionality.

---

# 61. DOCUMENTATION

Create:

```text
README.md
docs/ARCHITECTURE.md
docs/DEVELOPMENT.md
docs/PACKAGING.md
docs/QA_CHECKLIST.md
docs/SECURITY.md
docs/PRIVACY.md
```

README should include:

- overview
- screenshots placeholder
- features
- requirements
- installation
- development
- build
- common issues
- supported platform explanation
- legal/responsible-use note

---

# 62. GIT

Initialize Git if appropriate and not already initialized.

Create a strong `.gitignore`.

Do not commit:

- `.venv`
- cookies
- tokens
- build artifacts
- logs
- temporary downloads
- user database
- user settings
- secrets

Recommended initial commits could follow logical milestones, but do not create remote repositories unless explicitly requested.

---

# 63. DEVELOPMENT EXECUTION STRATEGY

Do not attempt to produce thousands of lines blindly.

Build in working milestones.

## Phase 1 — Environment

- analyze machine
- determine dependencies
- initialize project
- create virtual environment
- install minimum dependencies
- verify yt-dlp
- verify FFmpeg

## Phase 2 — Skeleton

- package architecture
- configuration
- logging
- database
- main application window
- theme system

## Phase 3 — Media Analysis

- URL input
- metadata extraction
- thumbnail
- available formats
- media card

## Phase 4 — Single Download

- queue
- progress reporting
- cancel
- completion
- error handling

## Phase 5 — Playlist / Channel

- item extraction
- large-list model
- selection
- filters
- batch download

## Phase 6 — Advanced Downloading

- audio conversion
- subtitles
- metadata
- archive
- cookies
- concurrency

## Phase 7 — History / Settings

- history
- preferences
- file templates
- network controls
- diagnostics

## Phase 8 — Polish

- responsive layout
- themes
- keyboard support
- icons
- animations
- accessibility
- empty/error/loading states

## Phase 9 — Testing

- unit tests
- integration checks
- failure simulation
- QA checklist

## Phase 10 — Packaging

- frozen build
- assets
- version metadata
- installer
- clean-machine validation

At the end of every phase:

1. Run the application/tests.
2. Fix errors.
3. Verify existing functionality still works.
4. Summarize what was completed.
5. Continue to the next phase.

Do not leave knowingly broken code and move on.

---

# 64. DO NOT FAKE IMPLEMENTATION

Never use placeholders such as:

```python
def download():
    # TODO implement
    pass
```

for required core functionality while claiming that feature is complete.

If something is unfinished, explicitly mark it as unfinished.

Do not simulate download progress.

Progress must come from the real engine.

Do not fabricate metadata.

---

# 65. SELF-DEBUGGING REQUIREMENT

After writing each significant component:

- run static checks
- run relevant tests
- launch/import the application
- inspect the traceback
- fix the actual problem
- rerun

Do not ask the user to debug routine errors that you can diagnose yourself.

---

# 66. DO NOT DESTROY USER DATA

Never:

- wipe an existing project
- delete Downloads
- overwrite unrelated files
- clear cookies automatically
- remove user configuration without permission

Before modifying an existing project, inspect it first.

Back up a file before large destructive migrations where appropriate.

---

# 67. PLATFORM-SPECIFIC OPTIMIZATION

Because you analyzed the computer first, adapt decisions accordingly.

For Windows:

- correct path handling
- AppData directories
- long-path awareness
- console-free release executable
- Windows notifications
- system theme detection

For macOS:

- application support directories
- `.app` packaging
- Retina scaling
- sandbox/signing considerations

For Linux:

- XDG directories
- Wayland/X11 considerations
- AppImage/Flatpak considerations

Do not assume Windows unless detection confirms it.

---

# 68. FINAL PRODUCT STANDARD

The finished application should feel like a real consumer product, not a programming tutorial.

The user should be able to:

1. Launch the app.
2. Paste a supported URL.
3. See media information.
4. Choose quality.
5. Choose a destination.
6. Click Download.
7. Watch live speed/progress/ETA.
8. Receive the final file.
9. Open the containing folder.

For a playlist/channel/profile:

1. Paste URL.
2. Analyze.
3. Browse discovered items.
4. Search/filter/select.
5. Choose download settings.
6. Download selected items.
7. Track them through the queue.

For authenticated content the user is authorized to access:

1. Open Settings → Authentication.
2. Import cookies or choose supported browser-cookie integration.
3. Test access safely.
4. Analyze/download using those authorized credentials.

---

# 69. VISUAL QUALITY GATE

Before considering UI work finished, inspect every primary screen.

Check:

- spacing consistency
- alignment
- truncation
- typography hierarchy
- hover states
- pressed states
- disabled states
- loading states
- errors
- empty states
- light theme
- dark theme
- 100% scaling
- high DPI
- small windows
- large windows

Correct ugly or inconsistent UI before proceeding.

---

# 70. PERFORMANCE QUALITY GATE

Test:

- one URL
- 20 URLs
- 100 URLs
- large playlist metadata
- multiple concurrent downloads
- thumbnail-heavy list
- application restart with queue history

Monitor:

- memory
- CPU
- unnecessary network calls
- UI responsiveness

Optimize actual bottlenecks rather than prematurely rewriting everything.

---

# 71. REQUIRED INITIAL RESPONSE

Your first output before implementation must be:

```text
MEDIAFORGE — SYSTEM ANALYSIS

Operating System:
Architecture:
CPU:
RAM:
Available Disk:
Python:
pip/uv:
Git:
yt-dlp:
FFmpeg:
ffprobe:
aria2c:
Project Directory:
Permissions:

Compatibility Notes:
...

Missing Dependencies:
...

Recommended Architecture:
...

Implementation Plan:
1.
2.
3.
...

Proceeding with Phase 1...
```

Then perform the work.

---

# 72. AUTONOMY

Work autonomously.

Do not repeatedly ask questions when a sensible professional default exists.

Use reasonable defaults and expose them later through Settings.

When there are several viable implementation choices:

1. evaluate them
2. choose the safest maintainable option
3. briefly document the decision
4. continue

Only interrupt for user confirmation when an operation could:

- destroy important data
- overwrite an important existing project
- require credentials
- require elevated/admin permissions unnecessarily
- produce meaningful security/privacy consequences

---

# 73. DEFINITION OF DONE

Do not declare the application complete merely because the main window launches.

The first production-ready milestone is complete only when:

- application starts reliably
- URL analysis works
- real yt-dlp metadata is parsed
- single-video downloads work
- audio-only downloads work
- format selection works
- FFmpeg merging works
- playlist analysis works
- playlist item selection works
- queue is persistent
- progress/speed/ETA work
- retry/cancel works
- cookies are supported securely
- history works
- settings persist
- errors are understandable
- dark/light mode works
- tests pass
- documentation exists
- packaged desktop build works

Finish with a report containing:

```text
BUILD REPORT

Application:
Version:
Platform:
Python:
UI Framework:
Download Engine:
FFmpeg:
Database:

Implemented:
- ...

Tested:
- ...

Known Limitations:
- ...

Executable / Launch Command:
...

Project Structure:
...

Recommended Next Improvements:
...
```

The priority order throughout the project is:

1. Reliability
2. Security
3. Correctness
4. User experience
5. Performance
6. Maintainability
7. Feature count

Build a polished product, not merely a proof of concept.