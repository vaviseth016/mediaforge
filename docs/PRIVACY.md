# Privacy

MediaForge is designed to operate locally by default. It does not require a MediaForge
account, analytics service, telemetry endpoint, or cloud history service. The
application necessarily makes network requests to source websites and their media/CDN
hosts when the user asks it to analyze or download a URL.

This document describes the `0.1.x` application's intended data practices. It is a
technical privacy statement, not legal advice or a substitute for a jurisdiction-
specific notice from a future distributor. Alpha and locally modified builds should be
reviewed against their source and network behavior.

## Summary

- URLs, download history, filenames, settings, and queue state stay on the user's device.
- MediaForge does not intentionally send analytics or telemetry.
- Authentication cookies remain local except when yt-dlp sends applicable cookies to the
  relevant website as part of an explicit authorized request.
- MediaForge does not upload browser databases or cookie files to a MediaForge service.
- Logs and diagnostics are local. Diagnostic sharing is a separate manual user action.
- Removing a history record never means deleting the downloaded file. Those are distinct
  actions.

## Data stored locally

Depending on the features the user exercises, MediaForge may store:

| Data | Purpose | Typical location/form |
|---|---|---|
| Settings | Remember theme, output folder, format, queue, network, and UI preferences | Per-user configuration/data |
| Queue/jobs | Restore work safely and show current/terminal status | Local SQLite database |
| History | Search, re-download, open output, and show prior results | Local SQLite database |
| Archive identifiers | Skip media already downloaded when requested | Local SQLite/database or yt-dlp-compatible archive data |
| Saved source references | User-initiated later refresh, if the optional feature is enabled | Local database |
| Source URLs and metadata | Analyze, display, download, diagnose, and restore selected work | Local database/cache/logs as minimized |
| Thumbnails | Responsive display without repeatedly downloading the same image | Bounded local cache |
| Logs | Troubleshooting and crash diagnosis | Rotated local log files |
| Imported cookie file | Authenticate requests the user is authorized to make | Private per-user application-data area |
| Browser cookie choice | Remember which supported browser/profile mode to ask yt-dlp to use | Safe source/profile reference; not cookie values |
| Downloaded and partial media | Fulfil the download request and support continuation | User-selected output directory |

Paths are resolved through `platformdirs`, using per-user Windows, macOS, or XDG-style
locations rather than the repository directory. Exact paths can vary by operating system
and packaging identity. A UI path/tool diagnostic should display them without exposing
credential contents.

When an explicit `portable.mode` marker is placed beside the application, MediaForge
instead routes writable state beneath `MediaForgeData/` beside the application. That can
include configuration, database, logs, cache, temporary data, authentication references,
and a portable default downloads folder. A removable portable drive is not private merely
because it is removable; protect or remove it accordingly.

SQLite and ordinary log files are not encrypted automatically. Anyone or any malware
with access to the user's operating-system account/storage may be able to read local
history and paths. Use OS account protection and full-disk/device encryption where that
risk matters.

## Network activity

An explicit analysis or download can connect to:

- the submitted source website;
- redirect, API, image, subtitle, media, and CDN hosts selected by that website/extractor;
- hosts contacted by yt-dlp or FFmpeg to retrieve the selected media; and
- a configured proxy, if the user deliberately enables one.

Those parties can receive data inherent to an Internet request, such as IP address,
time, URL/path/query, headers, and applicable cookies. Their terms and privacy practices
apply. Some media URLs contain temporary signatures or identifiers and should be treated
as sensitive even when they expire.

Clipboard watching, when enabled, analyzes local clipboard text to identify URL
candidates. It must not send every clipboard value to a server, and it must not download
anything unless the user invokes a download or separately enables an explicit behavior.
The alpha does not require clipboard watching for its core workflow.

A manual future update check may contact a trusted release endpoint and reveal normal
request metadata and the application version. There is no justification for silently
uploading history, cookies, filenames, or a device-wide identifier in such a check.

## No application telemetry by default

The current design does not include MediaForge-owned analytics, advertising, behavioral
tracking, or crash-report upload. Local crash logging is not telemetry. Operating-system
features, network proxies, source websites, browser integrations, and a future
distributor may have separate behavior outside MediaForge's control.

If telemetry is ever proposed, it requires a separately documented, explicit opt-in,
data minimization, a visible disable control, retention/deletion policy, and review of
the exact payload and recipients. It must not collect URLs, media titles, filenames,
cookies, browser data, or download history by default.

## Cookies and browser data

Cookie files and browser cookies are bearer credentials. MediaForge supports them only
for content the user is authorized to access.

- Raw cookie values must not appear in normal UI, history, settings, logs, command
  previews, notifications, or diagnostic exports.
- An imported cookie file is kept local in an application-managed private location when
  a managed copy is required.
- Browser-cookie support asks yt-dlp to use a selected supported browser/profile. It does
  not upload the browser database to MediaForge.
- Applicable cookies may be transmitted to the website during the requested
  authentication/extraction, which is the purpose of using them.
- The user can remove application-managed imported authentication data. MediaForge must
  not delete or alter the user's original cookie file or browser profile.
- Python cannot guarantee secure erasure of in-memory secret copies. Closing the
  application ends its process, but users should revoke/rotate credentials if exposure
  is suspected.

Use a disposable profile for development/testing. Never attach cookie files or browser
databases to a bug report.

## Logs and diagnostics

Logs are intended to contain timestamps, severity, application/tool versions, stable job
IDs, state changes, progress summaries, and sanitized errors. They should not contain
cookie values, authorization headers, proxy passwords, or secret query parameters.
Remote titles, URLs, and local paths are also personal in some contexts and should be
included only when needed and reduced/redacted in shared diagnostics.

Diagnostic export is a manual operation. It should create an allowlisted, sanitized
bundle rather than copying the whole application-data directory. Redaction cannot be
guaranteed for every arbitrary value placed in expert arguments or third-party error
text, so inspect a bundle before sharing it.

MediaForge does not automatically send crash logs or diagnostics. Once the user gives a
bundle to an issue tracker, email provider, employer, or support organization, that
recipient's retention and privacy practices apply.

## Retention and user controls

Data persists until one of the following occurs: the user removes it through an
available application control, retention/cache limits rotate it, the user deletes the
relevant local application data, or an uninstall option explicitly removes application
data.

Expected controls include:

- remove one or all history records;
- remove queue entries / clear completed entries;
- clear managed thumbnail cache;
- clear local logs;
- remove an application-managed cookie import;
- export/import archive data where supported; and
- separately delete a chosen downloaded file, if that destructive feature is exposed.

Important distinctions:

- **Remove history** removes a record, not a media file.
- **Remove from queue** does not delete an existing completed file.
- **Clear cache/logs** targets only application-managed cache/log paths.
- **Remove imported authentication** removes only MediaForge's managed import/reference,
  not browser data or the original user-selected source file.
- **Uninstall** should preserve downloads and should not remove user data unless an
  explicit separate choice says so.

Some information can exist in operating-system backups, filesystem recovery areas,
security software, proxy/network logs, or the source website's own records after local
deletion. MediaForge cannot delete records controlled by those systems.

## Saved sources and background behavior

Saving a channel/profile/playlist for later manual refresh is an optional feature. It
stores the source reference locally. MediaForge does not need intrusive background
scraping. If scheduled checking is added in a later release, it must be user controlled,
show its timing/network effects, and offer a clear disable/delete path.

Native notifications and the system tray are optional. Notification content should be
minimal because it may appear on a lock screen. Users should be able to disable it.

## Children and sensitive content

MediaForge does not create accounts or intentionally collect ages. It is a general local
tool and is not designed as a child-directed service. Users should avoid downloading or
retaining personal/sensitive media without appropriate authorization and safeguards.
The absence of telemetry does not remove the user's obligations toward people depicted
in downloaded content.

## Third-party components and sites

MediaForge depends on PySide6, yt-dlp, platformdirs, Python/SQLite, and—when required for
the selected workflow—FFmpeg/ffprobe. These components run locally, but yt-dlp and
FFmpeg can make network requests to fulfil the user's source request. A configured
aria2c integration, if later enabled, would do the same for compatible transfers.

Source websites are independent third parties. MediaForge cannot control their logging,
account, recommendation, advertising, retention, or privacy practices. Keeping
MediaForge local does not make a request to a source site anonymous.

## Security incidents and privacy questions

If cookies or tokens may have leaked, stop sharing the affected logs/bundle, revoke or
rotate the credentials at the website, and remove the managed authentication data. For
security reports, follow [SECURITY.md](SECURITY.md) and avoid putting secrets into public
issues.

A future distributor should publish a real contact and any legally required controller,
retention, access, correction, deletion, or complaint information before offering the
application as a service or commercial product. No such organization-specific claims
are invented in this repository documentation.
