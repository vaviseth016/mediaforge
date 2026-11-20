"""Content-Type to file extension mapping and media stream detection.

Inspired by Internet Download Manager (IDM)'s MIME detection engine in background.js.
IDM maintains an extensive table mapping HTTP Content-Type headers to canonical
extensions, allowing it to recognize media streams (HLS m3u8, MPEG-DASH mpd, etc.)
even when URLs lack standard file extensions or are masked by CDNs.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
import urllib.request

from .site_headers import get_site_headers, CHROME_USER_AGENT

logger = logging.getLogger(__name__)

# IDM-inspired comprehensive MIME type to file extension mapping
CONTENT_TYPE_MAP: dict[str, str] = {
    # Streaming manifests
    "application/vnd.apple.mpegurl": "m3u8",
    "application/x-mpegurl": "m3u8",
    "audio/x-mpegurl": "m3u8",
    "audio/mpegurl": "m3u8",
    "application/dash+xml": "mpd",
    "video/vnd.ms-sstr+xml": "ism",
    "application/f4m": "f4m",
    "application/vnd.ms-sstr+xml": "ism",

    # Video formats
    "video/mp4": "mp4",
    "video/webm": "webm",
    "video/x-matroska": "mkv",
    "video/quicktime": "mov",
    "video/x-msvideo": "avi",
    "video/x-flv": "flv",
    "video/x-ms-wmv": "wmv",
    "video/3gpp": "3gp",
    "video/3gpp2": "3g2",
    "video/mp2t": "ts",
    "video/ts": "ts",
    "video/ogg": "ogv",
    "video/x-m4v": "m4v",
    "video/h264": "mp4",
    "video/h265": "mp4",
    "video/hevc": "mp4",
    "video/av1": "mp4",

    # Audio formats
    "audio/mpeg": "mp3",
    "audio/mp3": "mp3",
    "audio/mp4": "m4a",
    "audio/x-m4a": "m4a",
    "audio/aac": "aac",
    "audio/flac": "flac",
    "audio/x-flac": "flac",
    "audio/ogg": "ogg",
    "audio/opus": "opus",
    "audio/wav": "wav",
    "audio/x-wav": "wav",
    "audio/webm": "weba",
    "audio/vnd.wave": "wav",
    "audio/wma": "wma",
    "audio/x-ms-wma": "wma",

    # Common archives & documents
    "application/zip": "zip",
    "application/x-zip-compressed": "zip",
    "application/x-rar-compressed": "rar",
    "application/vnd.rar": "rar",
    "application/x-7z-compressed": "7z",
    "application/x-tar": "tar",
    "application/gzip": "gz",
    "application/x-bzip2": "bz2",
    "application/x-xz": "xz",
    "application/pdf": "pdf",
    "application/epub+zip": "epub",
    "application/msword": "doc",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
    "application/vnd.ms-excel": "xls",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
    "application/vnd.ms-powerpoint": "ppt",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",

    # Disk images & executables
    "application/x-iso9660-image": "iso",
    "application/x-apple-diskimage": "dmg",
    "application/x-raw-disk-image": "img",
    "application/x-msdownload": "exe",
    "application/x-msdos-program": "exe",
    "application/vnd.microsoft.portable-executable": "exe",
    "application/x-msi": "msi",
    "application/vnd.android.package-archive": "apk",
    "application/x-debian-package": "deb",
    "application/x-redhat-package-manager": "rpm",
    "application/java-archive": "jar",

    # Subtitles
    "text/vtt": "vtt",
    "application/x-subrip": "srt",
    "text/srt": "srt",
    "application/ttml+xml": "ttml",
}

# Known streaming extensions
STREAMING_EXTENSIONS: frozenset[str] = frozenset({"m3u8", "mpd", "f4m", "ism"})

# Direct media extensions
DIRECT_MEDIA_EXTENSIONS: frozenset[str] = frozenset(
    {"mp4", "mkv", "webm", "avi", "mov", "flv", "wmv", "3gp", "ts", "mp3", "m4a", "aac", "flac", "wav", "opus"}
)

# Generic files (PDFs, disk images, archives, installers)
GENERIC_FILE_EXTENSIONS: frozenset[str] = frozenset(
    {
        # Disk images & OS
        "iso", "img", "bin", "dmg", "vhd", "vhdx", "qcow2",
        # Documents
        "pdf", "epub", "mobi", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "txt", "rtf",
        # Archives & Compressed
        "zip", "rar", "7z", "tar", "gz", "bz2", "xz", "tgz", "zst", "cab", "lzma", "arc",
        # Programs & Packages
        "exe", "msi", "msu", "apk", "appx", "deb", "rpm", "pkg", "jar",
        # Data & Other
        "dat", "rom", "nsp", "xci", "torrent",
    }
)


@dataclass(frozen=True, slots=True)
class ContentTypeProbeResult:
    """Result of inspecting a URL's Content-Type and headers."""

    url: str
    content_type: str
    extension: str | None
    content_length: int | None = None
    is_streaming: bool = False
    is_direct_media: bool = False
    is_generic_file: bool = False
    status_code: int = 0
    headers: dict[str, str] | None = None

    @property
    def is_media(self) -> bool:
        """True if the resource is either a stream manifest or a direct media file."""
        return self.is_streaming or self.is_direct_media


def extension_for_content_type(content_type: str) -> str | None:
    """Return the file extension for a given MIME Content-Type string.

    Handles parameters like 'video/mp4; codecs="avc1.42E01E"' cleanly.
    """
    clean_type = content_type.split(";")[0].strip().lower()
    return CONTENT_TYPE_MAP.get(clean_type)


def is_streaming_manifest(content_type: str, url: str = "") -> bool:
    """Check if a Content-Type or URL corresponds to an adaptive streaming manifest (HLS, DASH)."""
    ext = extension_for_content_type(content_type)
    if ext in STREAMING_EXTENSIONS:
        return True

    # Fallback to URL path inspection
    path = urlsplit(url).path.lower()
    if any(path.endswith(f".{e}") for e in STREAMING_EXTENSIONS):
        return True
    if ".m3u8" in path or ".mpd" in path:
        return True

    return False


def is_direct_media(content_type: str, url: str = "") -> bool:
    """Check if a Content-Type or URL points directly to an audio/video file."""
    ext = extension_for_content_type(content_type)
    if ext in DIRECT_MEDIA_EXTENSIONS:
        return True

    clean_type = content_type.split(";")[0].strip().lower()
    if clean_type.startswith(("video/", "audio/")):
        return True

    path = urlsplit(url).path.lower()
    return any(path.endswith(f".{e}") for e in DIRECT_MEDIA_EXTENSIONS)


def is_generic_file(content_type: str, url: str = "") -> bool:
    """Check if a Content-Type or URL corresponds to a non-media file (PDF, ISO, ZIP, EXE, etc.)."""
    ext = extension_for_content_type(content_type)
    if ext in GENERIC_FILE_EXTENSIONS:
        return True

    clean_type = content_type.split(";")[0].strip().lower()
    if clean_type in (
        "application/octet-stream",
        "application/x-iso9660-image",
        "application/pdf",
        "application/zip",
        "application/x-rar-compressed",
        "application/x-7z-compressed",
        "application/x-msdownload",
    ):
        return True

    path = urlsplit(url).path.lower()
    return any(path.endswith(f".{e}") for e in GENERIC_FILE_EXTENSIONS)


def probe_url_content_type(
    url: str,
    *,
    custom_headers: dict[str, str] | None = None,
    timeout_seconds: float = 6.0,
) -> ContentTypeProbeResult:
    """Perform a lightweight HEAD or range GET probe to detect Content-Type and size.

    Mimics IDM's pre-download header inspection to determine whether a link is a
    streaming playlist (m3u8/mpd) or direct media without invoking yt-dlp overhead.
    """
    headers = {
        "User-Agent": CHROME_USER_AGENT,
        "Accept": "*/*",
    }
    # Auto-attach known site headers (Referer, Origin, etc.)
    site_hdrs = get_site_headers(url)
    headers.update(site_hdrs)
    if custom_headers:
        headers.update(custom_headers)

    req = urllib.request.Request(url, headers=headers, method="HEAD")
    resp_headers: dict[str, str] = {}
    status_code = 0
    content_type = ""
    content_length: int | None = None

    need_get_fallback = False
    try:
        with urllib.request.urlopen(req, timeout=timeout_seconds) as resp:
            status_code = resp.status
            resp_headers = dict(resp.headers.items())
            content_type = resp.headers.get("Content-Type", "").strip()
            cl = resp.headers.get("Content-Length")
            if cl and cl.isdigit():
                content_length = int(cl)
    except HTTPError as exc:
        # Many dynamic PDF/document/CDN endpoints reject HEAD (400, 403, 404, 405, 429, 500, 501)
        if exc.code in (400, 403, 404, 405, 429, 500, 501):
            need_get_fallback = True
        else:
            logger.debug("HEAD probe HTTP %d for %s", exc.code, url)
    except (URLError, TimeoutError, OSError) as exc:
        logger.debug("HEAD probe failed for %s (%s); trying GET probe", url, exc)
        need_get_fallback = True

    if need_get_fallback:
        try:
            get_headers = dict(headers)
            get_headers["Range"] = "bytes=0-1024"
            get_req = urllib.request.Request(url, headers=get_headers, method="GET")
            with urllib.request.urlopen(get_req, timeout=timeout_seconds) as resp:
                status_code = resp.status
                resp_headers = dict(resp.headers.items())
                content_type = resp.headers.get("Content-Type", "").strip()
                cr = resp.headers.get("Content-Range", "")
                m = re.search(r"/(\d+)$", cr)
                if m:
                    content_length = int(m.group(1))
                else:
                    cl = resp.headers.get("Content-Length")
                    if cl and cl.isdigit():
                        content_length = int(cl)
        except Exception as inner_exc:
            logger.debug("Range GET probe failed for %s: %s", url, inner_exc)
            try:
                from curl_cffi import requests as cffi_requests  # type: ignore[import-untyped]

                cffi_headers = dict(headers)
                cffi_headers["Range"] = "bytes=0-1024"
                cffi_resp = cffi_requests.get(
                    url,
                    headers=cffi_headers,
                    impersonate="chrome",
                    timeout=timeout_seconds,
                    allow_redirects=True,
                    stream=True,
                )
                try:
                    status_code = int(cffi_resp.status_code)
                    resp_headers = dict(cffi_resp.headers.items())
                    content_type = str(cffi_resp.headers.get("Content-Type", "")).strip()
                    cr = str(cffi_resp.headers.get("Content-Range", ""))
                    m = re.search(r"/(\d+)$", cr)
                    if m:
                        content_length = int(m.group(1))
                    else:
                        cl = str(cffi_resp.headers.get("Content-Length", ""))
                        if cl.isdigit():
                            content_length = int(cl)
                finally:
                    cffi_resp.close()
            except Exception as cffi_exc:
                logger.debug("curl_cffi probe failed for %s: %s", url, cffi_exc)
                content_type = ""

    ext = extension_for_content_type(content_type)
    streaming = is_streaming_manifest(content_type, url)
    direct = is_direct_media(content_type, url)
    generic = is_generic_file(content_type, url)

    return ContentTypeProbeResult(
        url=url,
        content_type=content_type,
        extension=ext,
        content_length=content_length,
        is_streaming=streaming,
        is_direct_media=direct,
        is_generic_file=generic,
        status_code=status_code,
        headers=resp_headers if resp_headers else None,
    )


__all__ = [
    "CONTENT_TYPE_MAP",
    "ContentTypeProbeResult",
    "DIRECT_MEDIA_EXTENSIONS",
    "GENERIC_FILE_EXTENSIONS",
    "STREAMING_EXTENSIONS",
    "extension_for_content_type",
    "is_direct_media",
    "is_generic_file",
    "is_streaming_manifest",
    "probe_url_content_type",
]
