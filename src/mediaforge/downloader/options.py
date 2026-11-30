"""Pure builders for yt-dlp Python API option dictionaries."""

from __future__ import annotations

import logging
import os
import shlex
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .formats import build_format_selector
from .models import (
    AnalysisOptions,
    AudioFormat,
    DownloadMode,
    DownloadOptions,
    DownloadRequest,
    OverwritePolicy,
    VideoContainer,
)
from .paths import validate_output_template
from .site_headers import apply_site_headers, is_tokenized_or_direct_media_url


@dataclass(frozen=True, slots=True)
class ExponentialBackoff:
    """Deterministic retry delay accepted by yt-dlp's Python API."""

    base_seconds: float
    maximum_seconds: float

    def __call__(
        self, attempt: int = 1, *, n: int | None = None, **kwargs: Any
    ) -> float:
        # yt-dlp's RetryManager calls sleep_func(n=count - 1) where n is 0-indexed (0, 1, 2...)
        # Direct callers pass attempt as 1-indexed attempt count (1, 2, 3...)
        step = n if n is not None else max(0, int(attempt) - 1)
        return float(min(self.maximum_seconds, self.base_seconds * (2.0**step)))


class YtdlpOptionBuilder:
    """Translate domain settings in one place, independent of the UI."""

    @staticmethod
    def for_analysis(
        options: AnalysisOptions | None = None,
        url: str | None = None,
    ) -> dict[str, Any]:
        settings = options or AnalysisOptions()
        result: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "skip_download": True,
            "socket_timeout": settings.socket_timeout_seconds,
            "retries": settings.retries,
            "extract_flat": "in_playlist" if settings.extract_flat_playlists else False,
        }
        if settings.max_playlist_entries is not None:
            result["playlistend"] = settings.max_playlist_entries
        if settings.proxy_url:
            result["proxy"] = validate_proxy_url(settings.proxy_url)
        _add_javascript_runtime(result)
        result.update(settings.cookies.as_yt_dlp_options())
        if url:
            apply_site_headers(result, str(url))
            _apply_analysis_pacing(result, str(url), settings.max_playlist_entries)
        return result

    @staticmethod
    def for_download(request: DownloadRequest) -> dict[str, Any]:
        options = request.options
        template = validate_output_template(options.output_template)
        # Prevent empty-title videos (common on TikTok/social posts) from producing
        # leading-space filenames like " [766...].mp4" by falling back to uploader/id.
        if "%(title)s" in template:
            template = template.replace("%(title)s", "%(title,uploader,id)s")
        # Instagram sets identical titles ("Video by <uploader>") for all videos; ensure %(id)s is present
        # to avoid WinError 183 collisions or overwriting between posts from the same creator.
        req_url = str(request.url).lower()
        if ("instagram.com" in req_url or options.allow_playlist) and (
            "%(id)s" not in template
            and "%(autonumber)s" not in template
            and "%(playlist_index)s" not in template
        ):
            if ".%(ext)s" in template:
                template = template.replace(".%(ext)s", " [%(id)s].%(ext)s")
            elif "%(ext)s" in template:
                template = template.replace("%(ext)s", "[%(id)s].%(ext)s")
            else:
                template = f"{template} [%(id)s]"
        destination = _resolved_directory(options.output_directory)
        backoff = ExponentialBackoff(
            options.retry_backoff_seconds, options.retry_backoff_max_seconds
        )
        result: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "format": build_format_selector(options),
            "paths": {"home": str(destination)},
            "outtmpl": {"default": template},
            "windowsfilenames": True,
            "trim_file_name": 240,
            "noplaylist": not options.allow_playlist,
            "ignoreerrors": options.continue_on_item_error,
            "continuedl": options.continue_partial,
            "nopart": not options.continue_partial,
            "retries": options.retries,
            "fragment_retries": options.fragment_retries,
            "file_access_retries": options.file_access_retries,
            "socket_timeout": options.socket_timeout_seconds,
            "concurrent_fragment_downloads": options.concurrent_fragments,
            "retry_sleep_functions": {
                "http": backoff,
                "fragment": backoff,
                "file_access": backoff,
                "extractor": backoff,
            },
            "overwrites": options.overwrite_policy is OverwritePolicy.OVERWRITE,
            "writedescription": options.metadata.write_description,
            "writeinfojson": options.metadata.write_info_json,
            "writethumbnail": (
                options.metadata.write_thumbnail or options.metadata.embed_thumbnail
            ),
            "writesubtitles": options.subtitles.download,
            "writeautomaticsub": (
                options.subtitles.download and options.subtitles.include_automatic
            ),
            "subtitlesformat": options.subtitles.subtitle_format,
            "updatetime": options.metadata.preserve_timestamps,
            "postprocessors": _postprocessors(options),
        }
        if options.temporary_directory is not None:
            result["paths"]["temp"] = str(_resolved_directory(options.temporary_directory))
        if options.ffmpeg_location is not None:
            result["ffmpeg_location"] = str(options.ffmpeg_location.resolve(strict=False))
        if options.playlist_items:
            result["playlist_items"] = _format_playlist_items(options.playlist_items)
        if options.rate_limit_bytes_per_second is not None:
            result["ratelimit"] = options.rate_limit_bytes_per_second
        is_single_stream_cdn = is_tokenized_or_direct_media_url(str(request.url))
        if options.external_downloader and not is_single_stream_cdn:
            result["external_downloader"] = dict.fromkeys(
                ("http", "https", "ftp", "ftps"), options.external_downloader
            )
            result["external_downloader_args"] = {
                "aria2c": [
                    "--max-connection-per-server=16",
                    "--split=16",
                    "--min-split-size=1M",
                    "--max-tries=5",
                    "--retry-wait=1",
                    "--connect-timeout=10",
                    "--timeout=20",
                    "--file-allocation=none",
                    "--conditional-get=true",
                    "--allow-overwrite=true",
                    "--console-log-level=warn",
                    "--summary-interval=1",
                    "--download-result=hide",
                ]
            }
        if options.max_filesize_bytes is not None:
            result["max_filesize"] = options.max_filesize_bytes
        if options.proxy_url:
            result["proxy"] = validate_proxy_url(options.proxy_url)
        if options.subtitles.languages:
            result["subtitleslangs"] = list(options.subtitles.languages)
        if options.mode is DownloadMode.VIDEO and options.container is not VideoContainer.SOURCE:
            result["merge_output_format"] = options.container.value
        _add_javascript_runtime(result)
        result.update(options.cookies.as_yt_dlp_options())
        apply_site_headers(result, str(request.url))
        if options.extra_ytdlp_args:
            _apply_extra_ytdlp_args(result, options.extra_ytdlp_args)
        return result


_BLOCKED_EXTRA_ARG_FLAGS: frozenset[str] = frozenset(
    {
        "--exec",
        "--exec-before-download",
        "--netrc-cmd",
        "--config-location",
        "--config-locations",
        "--batch-file",
        "-a",
        "--alias",
        "--plugin-dirs",
    }
)
_BLOCKED_YDL_OPTION_KEYS: frozenset[str] = frozenset(
    {
        "postprocessors",
        "progress_hooks",
        "postprocessor_hooks",
        "post_hooks",
        "match_filter",
        "logger",
        "netrc_cmd",
        "outtmpl",
        "paths",
        "download_archive",
        "enable_file_urls",
    }
)
_DEFAULT_YDL_OPTS_CACHE: dict[str, Any] | None = None


def _apply_extra_ytdlp_args(result: dict[str, Any], raw_args: tuple[str, ...]) -> None:
    """Safely parse user-supplied yt-dlp CLI arguments and merge non-default overrides."""
    global _DEFAULT_YDL_OPTS_CACHE
    tokens: list[str] = []
    for line in raw_args:
        cleaned = line.strip()
        if not cleaned or cleaned.startswith("#"):
            continue
        try:
            parts = shlex.split(cleaned)
        except ValueError:
            parts = cleaned.split()
        for part in parts:
            flag = part.split("=", 1)[0].casefold()
            if flag in _BLOCKED_EXTRA_ARG_FLAGS:
                logging.getLogger(__name__).warning(
                    "Blocked unsafe extra yt-dlp flag: %s", flag
                )
                return
        tokens.extend(parts)
    if not tokens:
        return
    try:
        import yt_dlp  # type: ignore[import-untyped]

        if _DEFAULT_YDL_OPTS_CACHE is None:
            _DEFAULT_YDL_OPTS_CACHE = yt_dlp.parse_options([])[3]
        parsed_opts = yt_dlp.parse_options(tokens)[3]
    except (ImportError, SystemExit, Exception) as exc:
        logging.getLogger(__name__).warning("Ignoring invalid extra_ytdlp_args: %s", exc)
        return

    defaults = _DEFAULT_YDL_OPTS_CACHE or {}
    for key, val in parsed_opts.items():
        if key in _BLOCKED_YDL_OPTION_KEYS or key.startswith("_"):
            continue
        if key == "http_headers" and isinstance(val, dict):
            default_hdrs = defaults.get("http_headers") or {}
            extra_hdrs = {k: v for k, v in val.items() if default_hdrs.get(k) != v}
            if extra_hdrs:
                merged_hdrs = dict(result.get("http_headers") or {})
                merged_hdrs.update(extra_hdrs)
                result["http_headers"] = merged_hdrs
            continue
        if key == "extractor_args" and isinstance(val, dict):
            if val and val != defaults.get("extractor_args"):
                merged_ea = dict(result.get("extractor_args") or {})
                merged_ea.update(val)
                result["extractor_args"] = merged_ea
            continue
        if defaults.get(key) != val:
            result[key] = val


def detect_javascript_runtime() -> tuple[str, str] | None:
    """Return the first supported local JavaScript runtime for yt-dlp.

    When running as a frozen/installed build, prefers MediaForge's bundled ``node.exe``
    inside ``tools/`` first for consistent behavior across fresh PCs; otherwise checks
    PATH (Deno -> Node -> Bun -> QuickJS) and falls back to bundled/system Node paths.
    """

    def _find_bundled_node() -> tuple[str, str] | None:
        exe_dir = Path(sys.executable).resolve().parent
        bundled_nodes: list[Path] = [
            exe_dir / "tools" / "node.exe",
            exe_dir / "node.exe",
            exe_dir / "_internal" / "tools" / "node.exe",
            exe_dir / "_internal" / "node.exe",
        ]
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            bundled_nodes.extend(
                [
                    Path(meipass) / "tools" / "node.exe",
                    Path(meipass) / "node.exe",
                ]
            )
        if not getattr(sys, "frozen", False):
            bundled_nodes.append(
                Path(__file__).resolve().parents[3] / "packaging" / "tools" / "node.exe"
            )
        for node_path in bundled_nodes:
            if node_path.is_file():
                return "node", str(node_path.resolve(strict=False))
        return None

    if getattr(sys, "frozen", False) and (bundled := _find_bundled_node()):
        return bundled

    for runtime, candidates in (
        ("deno", ("deno", "deno.exe")),
        ("node", ("node", "node.exe")),
        ("bun", ("bun", "bun.exe")),
        ("quickjs", ("qjs", "qjs.exe")),
    ):
        for candidate in candidates:
            if executable := shutil.which(candidate):
                return runtime, str(Path(executable).resolve(strict=False))

    if bundled := _find_bundled_node():
        return bundled

    if os.name == "nt":
        program_files = os.environ.get("PROGRAMFILES")
        if program_files:
            node = Path(program_files) / "nodejs" / "node.exe"
            if node.is_file():
                return "node", str(node.resolve(strict=False))
    return None


def _add_javascript_runtime(options: dict[str, Any]) -> None:
    detected = detect_javascript_runtime()
    if detected is None:
        return
    runtime, executable = detected
    options["js_runtimes"] = {runtime: {"path": executable}}


def build_ydl_options(request: DownloadRequest) -> dict[str, Any]:
    """Convenience alias for the normal download-option builder."""

    return YtdlpOptionBuilder.for_download(request)


def build_analysis_options(
    options: AnalysisOptions | None = None,
    url: str | None = None,
) -> dict[str, Any]:
    return YtdlpOptionBuilder.for_analysis(options, url=url)


def validate_proxy_url(value: str) -> str:
    """Validate a legitimate yt-dlp HTTP(S)/SOCKS proxy configuration."""

    candidate = value.strip()
    if (
        not candidate
        or len(candidate) > 4096
        or any(character in candidate for character in ("\0", "\r", "\n"))
    ):
        raise ValueError("Invalid proxy URL")
    try:
        parts = urlsplit(candidate)
        if parts.scheme.casefold() not in {
            "http",
            "https",
            "socks4",
            "socks4a",
            "socks5",
            "socks5h",
        }:
            raise ValueError("Unsupported proxy scheme")
        if not parts.hostname:
            raise ValueError("Proxy URL requires a hostname")
        _ = parts.port
    except ValueError:
        raise
    return candidate


def _resolved_directory(path: Path) -> Path:
    candidate = path.expanduser().resolve(strict=False)
    if candidate.exists() and not candidate.is_dir():
        raise NotADirectoryError(candidate)
    return candidate


def _format_playlist_items(items: tuple[int, ...]) -> str:
    """Compact consecutive ascending runs of >= 3 indices into yt-dlp range syntax."""

    if not items:
        return ""
    tokens: list[str] = []
    run_start = items[0]
    run_end = items[0]

    def _flush(start: int, end: int) -> None:
        if end - start >= 2:
            tokens.append(f"{start}-{end}")
        elif end > start:
            tokens.append(str(start))
            tokens.append(str(end))
        else:
            tokens.append(str(start))

    for item in items[1:]:
        if item == run_end + 1:
            run_end = item
            continue
        _flush(run_start, run_end)
        run_start = run_end = item
    _flush(run_start, run_end)
    return ",".join(tokens)


def _apply_analysis_pacing(
    result: dict[str, Any],
    url: str,
    max_entries: int | None,
) -> None:
    """Add polite request pacing when analyzing large TikTok or YouTube feeds."""

    try:
        parts = urlsplit(url)
    except ValueError:
        return
    hostname = (parts.hostname or "").casefold()
    path_lower = (parts.path or "").casefold()
    query_lower = (parts.query or "").casefold()

    if hostname == "tiktok.com" or hostname.endswith(".tiktok.com"):
        is_single = any(seg in path_lower for seg in ("/video/", "/photo/", "/t/"))
        if (
            hostname not in {"vt.tiktok.com", "vm.tiktok.com"}
            and not is_single
            and "/@" in path_lower
            and (max_entries is None or max_entries > 300)
        ):
            result["sleep_interval_requests"] = 0.75
        return

    if hostname == "youtube.com" or hostname.endswith(".youtube.com") or hostname == "youtu.be":
        is_feed = "list=" in query_lower or any(
            marker in path_lower
            for marker in (
                "/playlist",
                "/videos",
                "/shorts",
                "/streams",
                "/@",
                "/channel/",
                "/c/",
                "/user/",
            )
        )
        if is_feed and (max_entries is None or max_entries > 500):
            result["sleep_interval_requests"] = 0.4


def _postprocessors(options: DownloadOptions) -> list[dict[str, Any]]:
    processors: list[dict[str, Any]] = []
    if options.mode is DownloadMode.AUDIO and options.audio_format is not AudioFormat.SOURCE:
        processors.append(
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": options.audio_format.value,
                "preferredquality": str(options.audio_bitrate_kbps),
            }
        )
    if options.metadata.embed_metadata or options.metadata.embed_chapters:
        processors.append(
            {
                "key": "FFmpegMetadata",
                "add_metadata": options.metadata.embed_metadata,
                "add_chapters": options.metadata.embed_chapters,
            }
        )
    if options.subtitles.embed:
        processors.append({"key": "FFmpegEmbedSubtitle", "already_have_subtitle": False})
    if options.metadata.embed_thumbnail:
        processors.append({"key": "EmbedThumbnail", "already_have_thumbnail": False})
    return processors


__all__ = [
    "ExponentialBackoff",
    "YtdlpOptionBuilder",
    "build_analysis_options",
    "build_ydl_options",
    "detect_javascript_runtime",
    "validate_proxy_url",
]
