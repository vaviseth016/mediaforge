"""Cloud Storage and File-Hosting direct binary stream resolvers.

Transforms sharing webpage URLs from Google Drive (including >100MB virus-scan
confirmation pages), Dropbox, MediaFire, PixelDrain, OneDrive, and GitHub Blobs
into direct downloadable binary URLs compatible with DirectFileAnalyzer and
DirectFileDownloader (multi-connection HTTP Range engine).
"""

from __future__ import annotations

import base64
import html
import http.cookiejar
import json
import logging
import re
from dataclasses import dataclass, field
from urllib.parse import parse_qs, unquote, urlencode, urlsplit, urlunsplit
from urllib.request import HTTPCookieProcessor, Request, build_opener, urlopen

from .direct_downloader import is_direct_file_candidate
from .site_headers import CHROME_USER_AGENT

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ResolvedCloudFile:
    """Result of resolving a cloud-storage or file-host share URL."""

    direct_url: str
    original_url: str
    filename: str | None = None
    filesize: int | None = None
    provider: str = "CloudStorage"
    headers: dict[str, str] = field(default_factory=dict)


_GDRIVE_ID_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"/file/d/([A-Za-z0-9_-]{10,})", re.IGNORECASE),
    re.compile(r"/document/d/([A-Za-z0-9_-]{10,})", re.IGNORECASE),
    re.compile(r"/presentation/d/([A-Za-z0-9_-]{10,})", re.IGNORECASE),
    re.compile(r"/spreadsheets/d/([A-Za-z0-9_-]{10,})", re.IGNORECASE),
    re.compile(r"[?&]id=([A-Za-z0-9_-]{10,})", re.IGNORECASE),
)

_GDRIVE_FORM_ACTION_RE = re.compile(
    r"""<form[^>]+id=["']download-form["'][^>]+action=["']([^"']+)["']""",
    re.IGNORECASE,
)
_GDRIVE_HIDDEN_INPUT_RE = re.compile(
    r"""<input[^>]+type=["']hidden["'][^>]+name=["']([^"']+)["'][^>]*value=["']([^"']*)["']""",
    re.IGNORECASE,
)
_GDRIVE_NAME_SIZE_RE = re.compile(
    r"""<span[^>]+class=["']uc-name-size["'][^>]*>\s*<a[^>]*>([^<]+)</a>\s*\(([^)]+)\)""",
    re.IGNORECASE | re.DOTALL,
)

_MEDIAFIRE_DIRECT_RE = re.compile(
    r"""href=["'](https?://download\d*\.mediafire\.com/[^"']+)["']""",
    re.IGNORECASE,
)
_MEDIAFIRE_SCRAMBLED_RE = re.compile(
    r"""data-scrambled-url=["']([A-Za-z0-9+/=]+)["']""",
    re.IGNORECASE,
)
_MEDIAFIRE_TITLE_RE = re.compile(
    r"""<div[^>]+class=["']dl-btn-label["'][^>]+title=["']([^"']+)["']""",
    re.IGNORECASE,
)

_PIXELDRAIN_ID_RE = re.compile(r"^/(?:u|api/file)/([A-Za-z0-9_-]{4,})", re.IGNORECASE)
_GITHUB_BLOB_RE = re.compile(r"^/([^/]+)/([^/]+)/blob/(.+)$")


def extract_gdrive_file_id(url: str) -> str | None:
    """Extract the Google Drive file ID from a sharing or download URL."""
    for pattern in _GDRIVE_ID_PATTERNS:
        match = pattern.search(url)
        if match:
            return match.group(1)
    return None


def is_cloud_file_url(url: str) -> bool:
    """Return True if the URL belongs to a supported cloud storage / file host."""
    try:
        parts = urlsplit(url.strip())
        host = (parts.hostname or "").casefold().removeprefix("www.")
        path = parts.path or ""
    except Exception:
        return False
    if not host:
        return False

    if host in {"drive.google.com", "drive.usercontent.google.com", "docs.google.com"}:
        # Exclude Google Docs/Sheets/Slides online editors unless it's /uc or /file/d/
        if host == "docs.google.com" and "/uc" not in path and "/file/d/" not in path:
            return False
        return extract_gdrive_file_id(url) is not None

    if host in {"dropbox.com", "dl.dropboxusercontent.com"}:
        return any(
            path.startswith(prefix)
            for prefix in ("/s/", "/scl/fi/", "/sh/")
        ) or host == "dl.dropboxusercontent.com"

    if host == "mediafire.com" or host.endswith(".mediafire.com"):
        return any(
            seg in path.casefold()
            for seg in ("/file/", "/file_premium/", "/download/")
        )

    if host == "pixeldrain.com":
        return _PIXELDRAIN_ID_RE.match(path) is not None

    if host in {"onedrive.live.com", "1drv.ms"}:
        return True

    if host == "github.com":
        m = _GITHUB_BLOB_RE.match(path)
        if m and is_direct_file_candidate(f"https://raw.githubusercontent.com/{m.group(1)}/{m.group(2)}/{m.group(3)}"):
            return True

    return False


def _parse_human_size(size_str: str) -> int | None:
    """Parse human-readable size strings such as '1.4G', '250MB', '512 KB'."""
    cleaned = size_str.strip().upper().replace(",", "")
    m = re.match(r"^(\d+(?:\.\d+)?)\s*([KMGT]?B?)$", cleaned)
    if not m:
        return None
    val = float(m.group(1))
    unit = m.group(2)
    multipliers = {
        "": 1,
        "B": 1,
        "K": 1024,
        "KB": 1024,
        "M": 1024**2,
        "MB": 1024**2,
        "G": 1024**3,
        "GB": 1024**3,
        "T": 1024**4,
        "TB": 1024**4,
    }
    mult = multipliers.get(unit)
    return int(val * mult) if mult else None


def _parse_content_disposition_filename(header_value: str | None) -> str | None:
    if not header_value:
        return None
    # RFC 5987 filename*=UTF-8''...
    m_utf8 = re.search(r"filename\*=UTF-8''([^;\s]+)", header_value, re.IGNORECASE)
    if m_utf8:
        return unquote(m_utf8.group(1)).strip("\"'")
    m_std = re.search(r'filename=["\']?([^"\';]+)["\']?', header_value, re.IGNORECASE)
    if m_std:
        return unquote(m_std.group(1).strip())
    return None


class CloudStorageResolver:
    """Resolves cloud-storage share links into direct downloadable streams."""

    @classmethod
    def resolve(cls, url: str, *, timeout: float = 15.0) -> ResolvedCloudFile | None:
        try:
            parts = urlsplit(url.strip())
            host = (parts.hostname or "").casefold().removeprefix("www.")
        except Exception:
            return None

        if host in {"drive.google.com", "drive.usercontent.google.com", "docs.google.com"}:
            return cls._resolve_google_drive(url, timeout=timeout)
        if host in {"dropbox.com", "dl.dropboxusercontent.com"}:
            return cls._resolve_dropbox(url)
        if host == "mediafire.com" or host.endswith(".mediafire.com"):
            return cls._resolve_mediafire(url, timeout=timeout)
        if host == "pixeldrain.com":
            return cls._resolve_pixeldrain(url, timeout=timeout)
        if host in {"onedrive.live.com", "1drv.ms"}:
            return cls._resolve_onedrive(url)
        if host == "github.com":
            return cls._resolve_github_blob(url)
        return None

    @classmethod
    def _resolve_google_drive(
        cls, url: str, *, timeout: float = 15.0
    ) -> ResolvedCloudFile | None:
        file_id = extract_gdrive_file_id(url)
        if not file_id:
            return None

        uc_url = f"https://drive.google.com/uc?export=download&id={file_id}"
        jar = http.cookiejar.CookieJar()
        opener = build_opener(HTTPCookieProcessor(jar))
        req_headers = {
            "User-Agent": CHROME_USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }

        try:
            req = Request(uc_url, headers=req_headers)
            with opener.open(req, timeout=timeout) as resp:
                content_type = (resp.headers.get("Content-Type") or "").lower()
                cd_name = _parse_content_disposition_filename(
                    resp.headers.get("Content-Disposition")
                )
                if cd_name or not content_type.startswith("text/html"):
                    cl = resp.headers.get("Content-Length")
                    filesize = int(cl) if cl and cl.isdigit() else None
                    cookie_header = "; ".join(f"{c.name}={c.value}" for c in jar)
                    headers = {"User-Agent": CHROME_USER_AGENT, "Referer": "https://drive.google.com/"}
                    if cookie_header:
                        headers["Cookie"] = cookie_header
                    return ResolvedCloudFile(
                        direct_url=str(resp.geturl() or uc_url),
                        original_url=url,
                        filename=cd_name,
                        filesize=filesize,
                        provider="GoogleDrive",
                        headers=headers,
                    )

                raw_html = resp.read(512_000).decode("utf-8", errors="replace")
        except Exception as exc:
            logger.debug("Google Drive probe failed for %s: %s", url, exc)
            # Fallback to direct usercontent download URL
            fallback_url = (
                f"https://drive.usercontent.google.com/download"
                f"?id={file_id}&export=download&confirm=t"
            )
            return ResolvedCloudFile(
                direct_url=fallback_url,
                original_url=url,
                provider="GoogleDrive",
                headers={"User-Agent": CHROME_USER_AGENT, "Referer": "https://drive.google.com/"},
            )

        filename: str | None = None
        filesize: int | None = None
        ns_match = _GDRIVE_NAME_SIZE_RE.search(raw_html)
        if ns_match:
            filename = html.unescape(ns_match.group(1).strip())
            filesize = _parse_human_size(ns_match.group(2))

        form_match = _GDRIVE_FORM_ACTION_RE.search(raw_html)
        if form_match:
            action_url = html.unescape(form_match.group(1).strip())
            params: dict[str, str] = {}
            for name, val in _GDRIVE_HIDDEN_INPUT_RE.findall(raw_html):
                params[html.unescape(name)] = html.unescape(val)
            if "id" not in params:
                params["id"] = file_id
            if "export" not in params:
                params["export"] = "download"
            if "confirm" not in params:
                params["confirm"] = "t"
            sep = "&" if "?" in action_url else "?"
            direct_url = f"{action_url}{sep}{urlencode(params)}"
        else:
            direct_url = (
                f"https://drive.usercontent.google.com/download"
                f"?id={file_id}&export=download&confirm=t"
            )

        cookie_header = "; ".join(f"{c.name}={c.value}" for c in jar)
        headers = {"User-Agent": CHROME_USER_AGENT, "Referer": "https://drive.google.com/"}
        if cookie_header:
            headers["Cookie"] = cookie_header

        return ResolvedCloudFile(
            direct_url=direct_url,
            original_url=url,
            filename=filename,
            filesize=filesize,
            provider="GoogleDrive",
            headers=headers,
        )

    @classmethod
    def _resolve_dropbox(cls, url: str) -> ResolvedCloudFile | None:
        parts = urlsplit(url.strip())
        qs = parse_qs(parts.query, keep_blank_values=True)
        qs["dl"] = ["1"]
        qs.pop("raw", None)
        new_query = urlencode(qs, doseq=True)
        direct_url = urlunsplit((parts.scheme or "https", parts.netloc, parts.path, new_query, ""))
        path_segments = [unquote(s) for s in parts.path.split("/") if s]
        filename = path_segments[-1] if path_segments else None
        return ResolvedCloudFile(
            direct_url=direct_url,
            original_url=url,
            filename=filename,
            provider="Dropbox",
            headers={"User-Agent": CHROME_USER_AGENT, "Referer": "https://www.dropbox.com/"},
        )

    @classmethod
    def _resolve_mediafire(
        cls, url: str, *, timeout: float = 15.0
    ) -> ResolvedCloudFile | None:
        req_headers = {
            "User-Agent": CHROME_USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Referer": "https://www.mediafire.com/",
        }
        try:
            req = Request(url, headers=req_headers)
            with urlopen(req, timeout=timeout) as resp:
                ct = (resp.headers.get("Content-Type") or "").lower()
                if not ct.startswith("text/html"):
                    cd_name = _parse_content_disposition_filename(
                        resp.headers.get("Content-Disposition")
                    )
                    cl = resp.headers.get("Content-Length")
                    return ResolvedCloudFile(
                        direct_url=str(resp.geturl() or url),
                        original_url=url,
                        filename=cd_name,
                        filesize=int(cl) if cl and cl.isdigit() else None,
                        provider="MediaFire",
                        headers=req_headers,
                    )
                raw_html = resp.read(512_000).decode("utf-8", errors="replace")
        except Exception as exc:
            logger.debug("MediaFire HTML fetch failed for %s: %s", url, exc)
            return None

        direct_url: str | None = None
        m_direct = _MEDIAFIRE_DIRECT_RE.search(raw_html)
        if m_direct:
            direct_url = html.unescape(m_direct.group(1).strip())
        else:
            m_scrambled = _MEDIAFIRE_SCRAMBLED_RE.search(raw_html)
            if m_scrambled:
                try:
                    decoded = base64.b64decode(m_scrambled.group(1)).decode("utf-8").strip()
                    if decoded.startswith(("http://", "https://")):
                        direct_url = decoded
                except Exception:
                    pass

        if not direct_url:
            return None

        filename: str | None = None
        m_title = _MEDIAFIRE_TITLE_RE.search(raw_html)
        if m_title:
            filename = html.unescape(m_title.group(1).strip())
        else:
            path_segs = [unquote(s) for s in urlsplit(direct_url).path.split("/") if s]
            if path_segs:
                filename = path_segs[-1]

        return ResolvedCloudFile(
            direct_url=direct_url,
            original_url=url,
            filename=filename,
            provider="MediaFire",
            headers={"User-Agent": CHROME_USER_AGENT, "Referer": url},
        )

    @classmethod
    def _resolve_pixeldrain(
        cls, url: str, *, timeout: float = 10.0
    ) -> ResolvedCloudFile | None:
        parts = urlsplit(url.strip())
        m = _PIXELDRAIN_ID_RE.match(parts.path or "")
        if not m:
            return None
        file_id = m.group(1)
        direct_url = f"https://pixeldrain.com/api/file/{file_id}?download"
        info_url = f"https://pixeldrain.com/api/file/{file_id}/info"
        filename: str | None = None
        filesize: int | None = None
        try:
            req = Request(info_url, headers={"User-Agent": CHROME_USER_AGENT})
            with urlopen(req, timeout=timeout) as resp:
                info = json.loads(resp.read(65536).decode("utf-8", errors="replace"))
                if isinstance(info, dict):
                    filename = str(info.get("name") or "").strip() or None
                    size_val = info.get("size")
                    if isinstance(size_val, int) and size_val > 0:
                        filesize = size_val
        except Exception:
            pass

        return ResolvedCloudFile(
            direct_url=direct_url,
            original_url=url,
            filename=filename,
            filesize=filesize,
            provider="PixelDrain",
            headers={"User-Agent": CHROME_USER_AGENT, "Referer": url},
        )

    @classmethod
    def _resolve_onedrive(cls, url: str) -> ResolvedCloudFile | None:
        parts = urlsplit(url.strip())
        path = parts.path or ""
        qs = parse_qs(parts.query, keep_blank_values=True)
        if "/embed" in path:
            new_path = path.replace("/embed", "/download")
            direct_url = urlunsplit((parts.scheme or "https", parts.netloc, new_path, parts.query, ""))
        else:
            qs["download"] = ["1"]
            direct_url = urlunsplit(
                (parts.scheme or "https", parts.netloc, path, urlencode(qs, doseq=True), "")
            )
        return ResolvedCloudFile(
            direct_url=direct_url,
            original_url=url,
            provider="OneDrive",
            headers={"User-Agent": CHROME_USER_AGENT},
        )

    @classmethod
    def _resolve_github_blob(cls, url: str) -> ResolvedCloudFile | None:
        parts = urlsplit(url.strip())
        m = _GITHUB_BLOB_RE.match(parts.path or "")
        if not m:
            return None
        owner, repo, rest = m.group(1), m.group(2), m.group(3)
        direct_url = f"https://raw.githubusercontent.com/{owner}/{repo}/{rest}"
        filename = unquote(rest.split("/")[-1])
        return ResolvedCloudFile(
            direct_url=direct_url,
            original_url=url,
            filename=filename,
            provider="GitHubRaw",
            headers={"User-Agent": CHROME_USER_AGENT, "Referer": url},
        )


__all__ = [
    "CloudStorageResolver",
    "ResolvedCloudFile",
    "extract_gdrive_file_id",
    "is_cloud_file_url",
]
