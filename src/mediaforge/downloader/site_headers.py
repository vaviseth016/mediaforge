"""Per-site HTTP header registry for CDN authentication.

Many streaming platforms require specific headers (Referer, Origin, User-Agent)
to serve content.  This module maps hostname patterns to the required headers
so that yt-dlp requests are automatically authenticated against protected CDNs.

Inspired by IDM's request header passthrough system, which captures and replays
all browser headers for each download.  MediaForge achieves the same result by
maintaining a curated registry of known site requirements.
"""

from __future__ import annotations

from collections.abc import Mapping
import re
import threading
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit


# Modern Chrome User-Agent — many CDNs block default yt-dlp/python-requests UAs
CHROME_USER_AGENT: str = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

USER_AGENT_POOL: tuple[str, ...] = (
    CHROME_USER_AGENT,
    (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0"
    ),
    (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:133.0) "
        "Gecko/20100101 Firefox/133.0"
    ),
    (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 14.7; rv:133.0) "
        "Gecko/20100101 Firefox/133.0"
    ),
)

_UA_ROTATION_INDEX: dict[str, int] = {}


@dataclass(frozen=True, slots=True)
class SiteHeaderProfile:
    """Required HTTP headers for a specific site or CDN."""

    # Regex pattern matching hostnames that need these headers
    hostname_pattern: str
    # Headers to inject into yt-dlp requests
    headers: dict[str, str] = field(default_factory=dict)
    # Whether to override the default User-Agent with a browser UA
    use_browser_user_agent: bool = False
    # Human-readable site name for logging
    site_name: str = ""

    @property
    def _compiled_pattern(self) -> re.Pattern[str]:
        return re.compile(self.hostname_pattern, re.IGNORECASE)

    def matches(self, hostname: str) -> bool:
        return bool(self._compiled_pattern.search(hostname))


# ─── Registry of known sites requiring special headers ───────────────────────

_SITE_PROFILES: tuple[SiteHeaderProfile, ...] = (
    # FlickReels — requires Referer + Origin + Web-System header for API calls
    # and Referer for CDN stream delivery (Cloudflare anti-bot)
    SiteHeaderProfile(
        hostname_pattern=r"flickreels\.net|farsunpteltd\.net",
        headers={
            "Referer": "https://www.flickreels.net/",
            "Origin": "https://www.flickreels.net",
            "Web-System": "pc",
        },
        use_browser_user_agent=True,
        site_name="FlickReels",
    ),
    # KissKH — requires Referer for API and stream access
    SiteHeaderProfile(
        hostname_pattern=r"kisskh\.(?:co|do|is|me|nl|ws|tv|com)",
        headers={
            "Referer": "https://kisskh.co/",
        },
        use_browser_user_agent=True,
        site_name="KissKH",
    ),
    # DramaBox / ShortMax / ReelShort — common short-drama platforms
    SiteHeaderProfile(
        hostname_pattern=r"dramabox\.|shortmax\.|reelshort\.",
        headers={
            "Referer": "https://www.dramabox.com/",
        },
        use_browser_user_agent=True,
        site_name="DramaBox/ShortMax",
    ),
    # Cloudflare-protected HLS CDNs (common for Asian drama sites)
    SiteHeaderProfile(
        hostname_pattern=r"\.hwcdn\.net|\.cloudfront\.net.*playlet",
        headers={},
        use_browser_user_agent=True,
        site_name="CDN (Cloudflare-protected)",
    ),
    # SabayFlix / Sabay — Cambodian movie streaming (sf-api.net CDN)
    SiteHeaderProfile(
        hostname_pattern=r"sabayflix\.net|sf-api\.net|sabay\.com",
        headers={
            "Referer": "https://www.sabayflix.net/",
            "Origin": "https://www.sabayflix.net",
        },
        use_browser_user_agent=True,
        site_name="SabayFlix",
    ),
    # Xiaohongshu (RED / 小红书) & XHS CDN
    SiteHeaderProfile(
        hostname_pattern=r"xiaohongshu\.com|xhscdn\.com|xhslink\.com",
        headers={
            "Referer": "https://www.xiaohongshu.com/",
            "Origin": "https://www.xiaohongshu.com",
        },
        use_browser_user_agent=True,
        site_name="Xiaohongshu",
    ),
    # Threads (Meta)
    SiteHeaderProfile(
        hostname_pattern=r"threads\.(?:net|com)",
        headers={
            "Referer": "https://www.threads.net/",
        },
        use_browser_user_agent=True,
        site_name="Threads",
    ),
    # Telegram Web / Telesco.pe CDN
    SiteHeaderProfile(
        hostname_pattern=r"(?:^|\.)t\.me$|telegram\.org|telesco\.pe|cdn-telegram\.org",
        headers={
            "Referer": "https://t.me/",
        },
        use_browser_user_agent=True,
        site_name="Telegram",
    ),
    # Streamtape / Tapecontent CDN
    SiteHeaderProfile(
        hostname_pattern=r"tapecontent\.net|streamtape\.(?:com|to|net|xyz|site|pe)",
        headers={
            "Referer": "https://streamtape.com/",
        },
        use_browser_user_agent=True,
        site_name="Streamtape",
    ),
    # Doodstream / Cloudatacdn / D000d / Ds2play family
    SiteHeaderProfile(
        hostname_pattern=r"cloudatacdn\.com|dood\.(?:la|pm|wf|re|watch|to|so|sh|ws|yt|li)|d0000?d\.com|ds2play\.com|dooodster\.com",
        headers={
            "Referer": "https://dood.li/",
        },
        use_browser_user_agent=True,
        site_name="Doodstream CDN",
    ),
    # Vidhide / Filemoon / Streamwish / Mixdrop / Voe / Lulustream / Vidoza / Mp4upload / Sextb video CDNs
    SiteHeaderProfile(
        hostname_pattern=(
            r"sextb\.net|vidhide|filemoon|streamwish|wishembed|sfastwish|"
            r"mixdrop|mxcontent\.net|lulustream|luluvdo|voe\.sx|delivery-node|"
            r"vidoza\.net|mp4upload\.com|sibnet\.ru|okcdn\.ru|vkuser\.net"
        ),
        headers={},
        use_browser_user_agent=True,
        site_name="Video CDN",
    ),
)

_DIRECT_MEDIA_PATH_RE = re.compile(
    r"(?:\.(?:mp4|mkv|webm|m4v|mov|flv|ts|m3u8|mpd|mp3|m4a|aac)(?:$|\?)|"
    r"/(?:radosgw|get_file|videoplayback|hls|dash|stream|dl|play)/)",
    re.IGNORECASE,
)

_STREAM_TOKEN_QUERY_RE = re.compile(
    r"(?:^|[?&])(?:stream|token|sig|signature|expires|exp|st|md5|hash|auth|key|ticket|vms|dl|download)=",
    re.IGNORECASE,
)

_KNOWN_SINGLE_STREAM_HOST_RE = re.compile(
    r"(?:tapecontent\.net|streamtape\.|cloudatacdn\.com|dood\.|d0000?d\.com|ds2play\.com|"
    r"vidhide|filemoon|streamwish|wishembed|sfastwish|mixdrop|mxcontent\.net|"
    r"lulustream|luluvdo|voe\.sx|delivery-node|vidoza\.net|mp4upload\.com)",
    re.IGNORECASE,
)


def is_tokenized_or_direct_media_url(url: str) -> bool:
    """Return True if `url` is a direct media stream or tokenized CDN URL across any website.

    Used to:
    1. Automatically inject browser User-Agent and fallback Referer on unknown CDNs.
    2. Bypass 16-connection aria2c splitting on single-stream / token-gated video URLs
       that reject or throttle concurrent range connections.
    """
    if not url:
        return False
    try:
        parts = urlsplit(url.strip())
        host = (parts.hostname or "").casefold()
        path_and_query = f"{parts.path}?{parts.query}" if parts.query else parts.path
    except Exception:
        return False

    if _KNOWN_SINGLE_STREAM_HOST_RE.search(host):
        return True
    if _STREAM_TOKEN_QUERY_RE.search(f"?{parts.query}" if parts.query else ""):
        return True
    if _DIRECT_MEDIA_PATH_RE.search(path_and_query):
        return True
    return False

_ALLOWED_PASSTHROUGH_HEADERS: dict[str, str] = {
    "referer": "Referer",
    "origin": "Origin",
    "user-agent": "User-Agent",
    "accept": "Accept",
    "accept-language": "Accept-Language",
    "authorization": "Authorization",
    "x-requested-with": "X-Requested-With",
    "web-system": "Web-System",
}

_DYNAMIC_LOCK = threading.Lock()
_DYNAMIC_HEADERS_BY_URL: dict[str, dict[str, str]] = {}
_DYNAMIC_HEADERS_BY_HOST: dict[str, dict[str, str]] = {}
_MAX_DYNAMIC_ENTRIES = 512


def _normalize_header_url_key(url: str) -> str:
    return url.strip().split("#")[0]


def register_dynamic_headers(
    url: str,
    headers: Mapping[str, Any] | None = None,
    *,
    page_url: str | None = None,
) -> dict[str, str]:
    """Register live browser request headers (Referer, Origin, User-Agent, etc.) for a URL/host.

    Called by BrowserBridgeServer and ApplicationController when the browser extension
    or headless sniffer intercepts a stream so subsequent yt-dlp / DirectFileDownloader
    requests authenticate against protected CDNs without static hardcoding.
    """
    if not url:
        return {}

    cleaned: dict[str, str] = {}
    if headers and isinstance(headers, Mapping):
        for raw_k, raw_v in headers.items():
            if not raw_k or raw_v is None:
                continue
            val = str(raw_v).strip()
            if not val or any(c in val for c in ("\r", "\n", "\0")):
                continue
            canonical_k = _ALLOWED_PASSTHROUGH_HEADERS.get(str(raw_k).strip().lower())
            if canonical_k:
                cleaned[canonical_k] = val

    if page_url:
        p_clean = page_url.strip()
        if p_clean.startswith(("http://", "https://")) and not any(
            c in p_clean for c in ("\r", "\n", "\0")
        ):
            cleaned.setdefault("Referer", p_clean)
            try:
                p_parts = urlsplit(p_clean)
                if p_parts.scheme and p_parts.netloc:
                    cleaned.setdefault("Origin", f"{p_parts.scheme}://{p_parts.netloc}")
            except Exception:
                pass

    if not cleaned:
        return {}

    cleaned.setdefault("User-Agent", CHROME_USER_AGENT)
    url_key = _normalize_header_url_key(url)
    try:
        hostname = (urlsplit(url).hostname or "").casefold()
    except Exception:
        hostname = ""

    with _DYNAMIC_LOCK:
        if len(_DYNAMIC_HEADERS_BY_URL) >= _MAX_DYNAMIC_ENTRIES:
            oldest = next(iter(_DYNAMIC_HEADERS_BY_URL))
            _DYNAMIC_HEADERS_BY_URL.pop(oldest, None)
        existing_url = dict(_DYNAMIC_HEADERS_BY_URL.get(url_key, {}))
        existing_url.update(cleaned)
        _DYNAMIC_HEADERS_BY_URL[url_key] = existing_url

        if hostname:
            if len(_DYNAMIC_HEADERS_BY_HOST) >= _MAX_DYNAMIC_ENTRIES:
                oldest_h = next(iter(_DYNAMIC_HEADERS_BY_HOST))
                _DYNAMIC_HEADERS_BY_HOST.pop(oldest_h, None)
            existing_host = dict(_DYNAMIC_HEADERS_BY_HOST.get(hostname, {}))
            existing_host.update(cleaned)
            _DYNAMIC_HEADERS_BY_HOST[hostname] = existing_host

    return dict(cleaned)


def get_site_headers(url: str, *, page_url: str | None = None) -> dict[str, str]:
    """Return required HTTP headers for a URL combining static profiles and live dynamic headers."""
    try:
        hostname = (urlsplit(url).hostname or "").casefold()
    except (ValueError, AttributeError):
        return {}

    headers: dict[str, str] = {}
    for profile in _SITE_PROFILES:
        if profile.matches(hostname):
            headers.update(profile.headers)
            if profile.use_browser_user_agent:
                headers.setdefault("User-Agent", CHROME_USER_AGENT)
            break

    url_key = _normalize_header_url_key(url)
    with _DYNAMIC_LOCK:
        host_dyn = _DYNAMIC_HEADERS_BY_HOST.get(hostname)
        if host_dyn:
            headers.update(host_dyn)
        url_dyn = _DYNAMIC_HEADERS_BY_URL.get(url_key)
        if url_dyn:
            headers.update(url_dyn)

    if page_url:
        p_clean = page_url.strip()
        if p_clean.startswith(("http://", "https://")):
            headers.setdefault("Referer", p_clean)
            try:
                p_parts = urlsplit(p_clean)
                if p_parts.scheme and p_parts.netloc:
                    headers.setdefault("Origin", f"{p_parts.scheme}://{p_parts.netloc}")
            except Exception:
                pass
            headers.setdefault("User-Agent", CHROME_USER_AGENT)

    # Universal fallback for any unknown direct stream / tokenized CDN URL
    if is_tokenized_or_direct_media_url(url):
        headers.setdefault("User-Agent", CHROME_USER_AGENT)
        if "Referer" not in headers:
            try:
                u_parts = urlsplit(url.strip())
                if u_parts.scheme in ("http", "https") and u_parts.netloc:
                    headers["Referer"] = f"{u_parts.scheme}://{u_parts.netloc}/"
            except Exception:
                pass

    return headers


def apply_site_headers(
    yt_dlp_options: dict[str, Any], url: str, *, page_url: str | None = None
) -> None:
    """Inject site-specific and dynamically captured headers into a yt-dlp options dict in-place."""
    headers = get_site_headers(url, page_url=page_url)
    if not headers:
        return

    existing = yt_dlp_options.get("http_headers") or {}
    for key, value in headers.items():
        existing.setdefault(key, value)
    yt_dlp_options["http_headers"] = existing


def rotate_user_agent(url: str) -> str:
    """Rotate and register a fresh desktop browser User-Agent for `url` to mitigate HTTP 429/403 throttling."""
    try:
        key = (urlsplit(url).hostname or url).casefold() or "default"
    except Exception:
        key = "default"

    with _DYNAMIC_LOCK:
        next_idx = (_UA_ROTATION_INDEX.get(key, 0) + 1) % len(USER_AGENT_POOL)
        _UA_ROTATION_INDEX[key] = next_idx
        rotated_ua = USER_AGENT_POOL[next_idx]

    if url:
        register_dynamic_headers(url, {"User-Agent": rotated_ua})
    return rotated_ua


def get_matching_profile(url: str) -> SiteHeaderProfile | None:
    """Return the SiteHeaderProfile matching a URL, or None."""
    try:
        hostname = urlsplit(url).hostname or ""
    except (ValueError, AttributeError):
        return None

    for profile in _SITE_PROFILES:
        if profile.matches(hostname):
            return profile
    return None


__all__ = [
    "CHROME_USER_AGENT",
    "SiteHeaderProfile",
    "USER_AGENT_POOL",
    "apply_site_headers",
    "get_matching_profile",
    "get_site_headers",
    "is_tokenized_or_direct_media_url",
    "register_dynamic_headers",
    "rotate_user_agent",
]
