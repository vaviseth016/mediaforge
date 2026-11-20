# Security

MediaForge handles untrusted website metadata, filesystem paths, external tools, and
potentially high-value browser cookies. Security is therefore a core design constraint,
not an optional feature. This document describes intended controls for the `0.1.x`
source. It is not a claim that the alpha has received an independent security audit.

## Supported use and non-goals

MediaForge is for publicly downloadable media and content the user is authorized to
access and download. It must not be used or modified to:

- bypass DRM, paywalls, or technical access controls;
- gain access to another person's account or private media;
- evade website authorization decisions;
- execute downloaded content automatically; or
- conceal abusive scraping or unauthorized redistribution.

Cookies authenticate the user to a website. They do not confer copyright permission or
override the website's authorization. Proxy support, where present, is ordinary network
configuration and is not advertised as an access-restriction bypass.

## Security status

Version `0.1.0` is alpha software. Treat it as pre-release and use a disposable test
account/profile when exercising authentication during development. Release candidates
must complete the relevant checks in [QA_CHECKLIST.md](QA_CHECKLIST.md), but a completed
checklist is still not a substitute for expert security review.

Extractor compatibility and security can change between yt-dlp versions. Frozen builds
must be replaced with a new tested release; they must not update their embedded Python
packages in place.

## Assets to protect

- Netscape cookie files and cookies read from browser profiles.
- Authorization/custom headers, tokens, and proxy credentials.
- Private or unlisted source URLs, including sensitive query parameters.
- Download history, local filenames, output locations, and saved sources.
- The integrity of existing files and configured download directories.
- Application database, settings, logs, cache, and diagnostic exports.
- The integrity of the MediaForge, yt-dlp, FFmpeg, and ffprobe executables/code.

## Trust boundaries and threat model

Assume all of the following can be malformed or hostile:

- pasted, dropped, restored, or clipboard-detected URLs;
- yt-dlp metadata, thumbnails, subtitles, filenames, errors, and progress dictionaries;
- playlist sizes and repeated/recursive collection entries;
- custom output templates and expert yt-dlp arguments;
- proxy and cookie file paths;
- external-tool paths and stdout/stderr;
- restored SQLite content after local tampering or corruption; and
- downloaded media itself.

Relevant threats include command injection, path traversal and overwrite, credential
disclosure, unsafe diagnostic export, denial of service through huge metadata/images or
high-frequency progress, SQL injection, race conditions/duplicate jobs, dependency or
update compromise, and accidental deletion of user files.

The application cannot protect an account from a user or malware already able to read
all files/process memory under that same operating-system account. OS-level account and
disk security remain important.

## URL and process execution

- Parse URL input as data. Accept intended HTTP/HTTPS candidates and reject/ignore
  executable schemes such as `file:`, `javascript:`, or arbitrary commands.
- Never interpolate URLs, titles, output templates, cookie paths, proxy values, or media
  filenames into a shell command.
- Prefer the yt-dlp Python API inside an isolated worker. If a subprocess is required,
  pass an argument array and keep `shell=False`.
- Resolve configured executable paths to expected regular files and do not search an
  attacker-controlled download directory first.
- Bound captured stdout/stderr and sanitize it before logging or display.
- Never execute a downloaded file as a post-download action. "Open file" is an explicit
  user action and must invoke the operating system with the exact path, not a command
  string.

The expert command/configuration preview is for diagnosis. It must substitute redaction
markers for cookie/auth/header/proxy secrets and must not become a copy-and-execute path
that reintroduces shell injection.

## Filesystem safety

Remote titles and template fields are untrusted. Before creating an output path:

- normalize/sanitize platform-invalid characters and control characters;
- protect Windows reserved device names and trailing dots/spaces;
- cap individual component and full-path lengths conservatively;
- prevent absolute paths, drive/UNC changes, `..`, and separator injection from escaping
  the selected output root;
- handle case/Unicode-normalization collisions and duplicates deliberately;
- use a deterministic safe fallback for an empty sanitized name; and
- distinguish skip, rename, and explicit overwrite policies.

Containment should be checked on the resolved parent and again at the point an
application-owned file is modified. Symbolic links, junctions, mount points, and races
can invalidate naive string-prefix checks. Never recursively delete a configured output
root. Removing queue or history entries must not delete downloaded files.

Cookie removal, cache clearing, log clearing, diagnostic cleanup, and any optional local
file deletion must target exact application-managed paths. User confirmation should name
material targets when deletion is difficult to recover.

## Cookie and authentication handling

Cookies are bearer credentials and may allow account access.

- Import only a Netscape-format file deliberately selected by the user.
- Never display raw cookie values.
- Never write cookie values, authorization headers, or full browser database content to
  ordinary logs, SQLite job/history rows, clipboard, notifications, command previews,
  crash reports, or diagnostics.
- Keep authentication local. MediaForge has no need to upload it to an application
  service.
- Store any managed import under the per-user application data area and attempt
  user-only permissions on operating systems that support them.
- Do not alter or delete the source file or browser profile.
- Browser-cookie integration delegates supported reading to yt-dlp and the operating
  system's available decryption mechanism; it must not attempt credential extraction for
  unrelated purposes.
- Record only a safe source/status reference where persistence is needed.
- Provide an explicit way to remove an application-managed import.
- Avoid unnecessary long-lived copies. Clear transient values/references when practical,
  while recognizing that Python cannot guarantee secure memory erasure.

Authentication testing should extract minimal metadata from an explicitly supplied URL
and must not begin a download. An error must be sanitized before crossing from the
worker to UI/log storage.

## Redaction

Redaction must occur centrally and before a message is handed to any sink. Applying it
only in the visible log viewer is insufficient because the file, console, crash handler,
or diagnostic exporter may already have received the secret.

At minimum cover:

- `Cookie`, `Set-Cookie`, `Authorization`, and proxy-authorization values;
- Netscape cookie rows and recognizable cookie mappings;
- bearer/API/access/refresh tokens;
- usernames/passwords embedded in proxy URLs;
- configured custom secret headers;
- cookie file and browser-profile paths when path disclosure is unnecessary; and
- recognized token/signature/session query parameters in URLs.

Prefer an allowlist of diagnostic fields over an ever-growing denylist. Test redaction
against mixed case, structured objects, exception strings, URL encoding, multiline
input, and nested data. Do not promise perfect redaction of arbitrary user-supplied
expert arguments; warn users to inspect every diagnostic bundle before sharing it.

## Network security

- Leave TLS certificate verification enabled.
- Use yt-dlp/platform defaults for redirects and protocol handling unless a reviewed
  requirement says otherwise.
- Apply reasonable connect/read timeouts and bounded retries with backoff.
- Do not retry authentication, permission, or rate-limit failures aggressively.
- Validate remote thumbnail responses, impose response/disk-cache limits, and decode
  images defensively through Qt.
- Treat proxy configuration as sensitive, mask passwords, and never put credentials into
  a user-facing error.
- A website-provided redirect or URL must not cause MediaForge to execute a local scheme.

Network access goes to source sites and related CDN/media hosts used by yt-dlp/FFmpeg.
Update checks, if implemented later, must be explicit and use a trusted HTTPS source.

## SQLite and local state

- Use parameterized SQL exclusively for data values.
- Apply versioned schema changes transactionally with foreign keys enabled.
- Give each worker a safe connection/transaction strategy; do not share mutable cursors
  across threads.
- Bound database-lock retries and fail with a useful local error.
- Validate restored enums, numeric ranges, paths, and URLs as if they came from an
  untrusted source.
- Persist the minimum required state. Do not put cookie values or proxy passwords in
  ordinary tables.
- Protect against duplicate execution with stable IDs, constraints, and serialized
  queue decisions.

The database is not encrypted merely because it is SQLite. The user's OS account and
storage protection guard its contents; avoid persisting secrets there.

## Logging, crash reports, and diagnostics

Logs are local, bounded/rotated, and structured. Do not log entire raw yt-dlp option or
metadata mappings. Log stable job IDs and safe categories instead of authentication
material. Escape/structure untrusted multiline text so it cannot convincingly forge
unrelated log entries.

Crash handling should produce a sanitized local report and an understandable dialog.
Diagnostic export should be an allowlisted reconstruction containing versions,
high-level settings, sanitized events, and relevant logs—not an archive of the complete
application-data directory. The user should be reminded to review it before sharing.

## Dependencies, builds, and updates

- Install Python packages from trusted indexes in an isolated environment.
- Review dependency changes, especially yt-dlp, PySide6, and PyInstaller.
- Record resolved dependency versions for release provenance.
- Build artifacts from a reviewed revision in a clean environment.
- Never include developer cookies, logs, databases, `.env` files, signing material, or
  output downloads.
- Obtain FFmpeg from a trusted source and address its licensing/configuration before
  bundling it.
- Sign production executables/installers with protected keys and publish checksums from
  the trusted release channel.
- Do not implement an arbitrary-code updater. A future updater requires authenticated
  manifests/artifacts, HTTPS, safe staging, rollback planning, and version controls.

See the [packaging guide](PACKAGING.md) for the release procedure.

## Safe defaults

- Conservative simultaneous-download limit.
- Clipboard monitoring does not imply automatic downloading.
- No telemetry or analytics.
- No background profile scraping or scheduled downloads.
- No automatic execution of completed media.
- No TLS-verification bypass.
- No implicit overwrite or deletion of user files.
- Advanced arguments are opt-in and visibly warned.

## Vulnerability reporting

Do not post active exploits, real cookies, private URLs, or unredacted diagnostic bundles
in a public issue. Contact the project owner/maintainer through a private channel
provided with the distribution. If no private security contact has been published, send
only a minimal request for a private reporting route; do not include the secret or full
exploit in that initial public message.

Include, when safe:

- affected MediaForge version/source revision and packaging type;
- operating system and architecture;
- concise impact and reproducible steps using synthetic data;
- whether authentication or a specific optional setting is required;
- sanitized logs/stack trace; and
- suggested mitigation, if known.

Rotate/revoke any credential that may have been exposed. Do not keep testing against
accounts, systems, or content without authorization.

## Maintainer response checklist

1. Acknowledge privately and restrict access to sensitive evidence.
2. Reproduce using synthetic/disposable data.
3. Assess affected versions, assets, and whether credentials/user files are at risk.
4. Prepare a narrowly scoped fix and regression tests, including negative cases.
5. Review logs, diagnostics, migration, packaging, and update implications.
6. Release through the trusted channel with clear upgrade/credential-rotation advice.
7. Coordinate disclosure after users have a reasonable opportunity to update.
