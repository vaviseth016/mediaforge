"""gallery-dl integration for image/gallery downloads from social media.

This module wraps the ``gallery_dl`` Python library to provide:

* **URL detection** — determine whether a URL is best handled by gallery-dl
  rather than yt-dlp (typically image galleries, carousels, user profiles).
* **Metadata extraction** — produce a :class:`MediaMetadata` without
  downloading, allowing the UI to preview thumbnails and item counts.
* **Download execution** — download images/galleries with progress reporting
  through the same :class:`ProgressEvent` infrastructure used by the
  yt-dlp engine.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import logging
import time
import urllib.request
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from .cookies import CookieConfig, CookieMode, detect_default_browser
from .errors import (
    DownloadCancelled,
    DownloaderError,
    ErrorCategory,
    ErrorDetails,
    categorize_exception,
)
from .models import (
    AnalysisOptions,
    DownloadRequest,
    DownloadResult,
    DownloadStage,
    FileSizeEstimate,
    FormatInfo,
    MediaEntry,
    MediaMetadata,
    MediaType,
    ResultStatus,
    SizeAccuracy,
    ThumbnailInfo,
    utc_now,
)
from .progress import CancellationToken, ProgressCallback, ProgressEvent, _safe_emit


_log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Lazy import helpers
# ---------------------------------------------------------------------------

def _load_gallery_dl() -> Any:
    """Import gallery_dl at runtime so the rest of the app starts even if it
    is not installed."""
    try:
        import gallery_dl  # type: ignore[import-untyped]
        return gallery_dl
    except ImportError as exc:
        raise DownloaderError(
            ErrorCategory.DEPENDENCY_MISSING,
            "gallery-dl is not installed. Install it with: pip install gallery-dl",
            technical_details=str(exc),
        ) from exc


def _find_extractor(url: str) -> Any | None:
    """Return a gallery-dl extractor instance for *url*, or ``None``."""
    try:
        from gallery_dl import extractor  # type: ignore[import-untyped]
        return extractor.find(url)
    except Exception:
        return None


# ---------------------------------------------------------------------------
# URL routing — decide gallery-dl vs yt-dlp
# ---------------------------------------------------------------------------

# Sites where gallery-dl is the primary/better handler for images.
_GALLERY_DL_PREFERRED_CATEGORIES: frozenset[str] = frozenset({
    "instagram", "twitter", "reddit", "pinterest", "pixiv", "flickr",
    "tumblr", "deviantart", "artstation", "danbooru", "gelbooru",
    "imgur", "behance", "500px", "unsplash", "vsco", "weibo",
    "facebook", "bluesky", "snapchat", "mastodon",
})

# URL path fragments that hint at image/gallery content.
_IMAGE_PATH_HINTS: tuple[str, ...] = (
    "/photo/", "/photos/", "/image/", "/images/",
    "/gallery/", "/album/", "/artwork/",
    "/p/",  # Instagram shortcode
    "/pin/",  # Pinterest
)

# File extensions that are clearly images, videos, or audio (used for mixed carousels).
_IMAGE_EXTENSIONS: frozenset[str] = frozenset({
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".tiff", ".svg",
    ".avif", ".heic", ".heif",
})
_VIDEO_EXTENSIONS: frozenset[str] = frozenset({
    ".mp4", ".m4v", ".webm", ".mov", ".mkv", ".avi", ".flv", ".ts",
})
_AUDIO_EXTENSIONS: frozenset[str] = frozenset({
    ".mp3", ".m4a", ".aac", ".opus", ".ogg", ".wav", ".flac",
})
_DIRECT_MEDIA_EXTENSIONS: frozenset[str] = _IMAGE_EXTENSIONS | _VIDEO_EXTENSIONS | _AUDIO_EXTENSIONS

_TIKTOK_SHORT_URL_CACHE: dict[str, str] = {}
_MAX_TIKTOK_CACHE_ENTRIES = 128


def is_tiktok_short_url(url: str) -> bool:
    """Return True if *url* is a TikTok short redirect link (vt.tiktok.com, vm.tiktok.com, /t/)."""
    try:
        from urllib.parse import urlsplit

        parsed = urlsplit(url.strip())
        host = (parsed.hostname or "").lower()
        path = parsed.path or ""
        if host in ("vt.tiktok.com", "vm.tiktok.com"):
            return True
        if (host == "tiktok.com" or host.endswith(".tiktok.com")) and path.startswith("/t/"):
            return True
    except Exception:
        pass
    return False


def resolve_tiktok_short_url(url: str, *, timeout: float = 5.0) -> str:
    """Expand a TikTok short link so /photo/ carousels vs /video/ posts route to the right engine."""
    if not url or not is_tiktok_short_url(url):
        return url
    key = url.strip()
    cached = _TIKTOK_SHORT_URL_CACHE.get(key)
    if cached:
        return cached
    try:
        req = urllib.request.Request(
            key,
            method="GET",
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
                ),
                "Range": "bytes=0-0",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            final_url = str(resp.geturl() or "").strip()
            if final_url and final_url.startswith(("http://", "https://")):
                if len(_TIKTOK_SHORT_URL_CACHE) >= _MAX_TIKTOK_CACHE_ENTRIES:
                    _TIKTOK_SHORT_URL_CACHE.pop(next(iter(_TIKTOK_SHORT_URL_CACHE)), None)
                _TIKTOK_SHORT_URL_CACHE[key] = final_url
                return final_url
    except Exception as exc:
        _log.debug("Could not resolve TikTok short URL %s: %s", url, exc)
    return url


def _classify_gallery_item(
    item_url: str, meta: dict[str, Any]
) -> tuple[MediaType, str, str]:
    """Classify a single gallery/carousel item as VIDEO, AUDIO, or IMAGE with clean extension."""
    from urllib.parse import parse_qs, urlsplit

    raw_ext = str(meta.get("extension") or "").strip().lower().lstrip(".")
    raw_type = str(meta.get("type") or "").strip().lower()
    is_video_flag = bool(meta.get("is_video", False))

    parsed = urlsplit(item_url)
    path_lower = parsed.path.lower()
    host_lower = (parsed.hostname or "").lower()
    qs = parse_qs(parsed.query)
    query_fmt = (qs.get("format", [""])[0] or "").strip().lower().lstrip(".")

    ext = raw_ext
    if not ext:
        for candidate_ext in _DIRECT_MEDIA_EXTENSIONS:
            if path_lower.endswith(candidate_ext):
                ext = candidate_ext.lstrip(".")
                break
    if not ext and query_fmt and f".{query_fmt}" in _DIRECT_MEDIA_EXTENSIONS:
        ext = query_fmt

    dot_ext = f".{ext}" if ext else ""
    if (
        is_video_flag
        or raw_type in ("video", "animated_gif", "gif")
        or dot_ext in _VIDEO_EXTENSIONS
        or "video.twimg.com" in host_lower
    ):
        return MediaType.VIDEO, (ext or "mp4"), "Video"
    if raw_type == "audio" or dot_ext in _AUDIO_EXTENSIONS:
        return MediaType.AUDIO, (ext or "mp3"), "Audio"
    return MediaType.IMAGE, (ext or "jpg"), "Photo"


def _is_direct_cdn_media_url(url: str) -> bool:
    """Return True if *url* looks like a direct image/video/audio CDN asset (e.g. carousel slide)."""
    from urllib.parse import parse_qs, urlsplit

    parsed = urlsplit(url)
    path_lower = parsed.path.lower()
    host_lower = (parsed.hostname or "").lower()
    if any(path_lower.endswith(ext) for ext in _DIRECT_MEDIA_EXTENSIONS):
        return True
    qs = parse_qs(parsed.query)
    fmt = (qs.get("format", [""])[0] or "").strip().lower().lstrip(".")
    if fmt and f".{fmt}" in _DIRECT_MEDIA_EXTENSIONS:
        return True
    if any(
        cdn in host_lower
        for cdn in (
            "video.twimg.com",
            "pbs.twimg.com",
            "cdninstagram.com",
            "fbcdn.net",
            "tiktokcdn.com",
            "tiktokcdn-us.com",
            "i.redd.it",
            "v.redd.it",
            "i.pinimg.com",
        )
    ):
        return True
    return False


def _infer_direct_media_filename(url: str, fallback_ext: str = "jpg") -> str:
    """Derive a safe filename with media extension from a direct CDN URL."""
    from urllib.parse import parse_qs, unquote, urlsplit
    import re

    parsed = urlsplit(url)
    raw_name = unquote(Path(parsed.path).name or "").strip()
    raw_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", raw_name).strip(" .")
    qs = parse_qs(parsed.query)
    query_fmt = (qs.get("format", [""])[0] or "").strip().lower().lstrip(".")

    if raw_name and any(raw_name.lower().endswith(ext) for ext in _DIRECT_MEDIA_EXTENSIONS):
        return raw_name

    ext = query_fmt if (query_fmt and f".{query_fmt}" in _DIRECT_MEDIA_EXTENSIONS) else ""
    if not ext:
        if "video.twimg.com" in (parsed.hostname or "").lower():
            ext = "mp4"
        else:
            ext = fallback_ext.lstrip(".") or "jpg"
    stem = raw_name or f"media_{uuid4().hex[:8]}"
    return f"{stem}.{ext}"


def is_gallery_dl_candidate(url: str) -> bool:
    """Heuristically decide if *url* is better served by gallery-dl.

    Returns ``True`` when gallery-dl has an extractor for the URL **and** the
    URL looks like an image gallery rather than a video stream.
    """
    lower_url = url.lower()
    if _is_facebook_url(url):
        if any(hint in lower_url for hint in ("/share/p/", "/posts/", "/photo", "/photos/", "/media/set")):
            return True
        return False

    extr = _find_extractor(url)
    if extr is None:
        return False

    category = getattr(extr, "category", "")
    subcategory = getattr(extr, "subcategory", "")

    # Instagram reels are video-only; let yt-dlp handle them.
    if category == "instagram" and subcategory == "reel":
        return False

    # TikTok user profiles and videos are video streams; let yt-dlp handle them.
    # Only route to gallery-dl if explicitly an image/photo post (/photo/).
    if category == "tiktok" and "/photo/" not in lower_url:
        return False

    # Preferred category — always use gallery-dl.
    if category in _GALLERY_DL_PREFERRED_CATEGORIES:
        return True

    # URL path hints for image content.
    if any(hint in lower_url for hint in _IMAGE_PATH_HINTS):
        return True

    # Direct image links.
    from urllib.parse import urlsplit
    path = urlsplit(url).path.lower()
    if any(path.endswith(ext) for ext in _IMAGE_EXTENSIONS):
        return True

    return False


def has_gallery_dl_extractor(url: str) -> bool:
    """Return ``True`` if gallery-dl or built-in post extractors support this URL."""
    if _is_facebook_url(url):
        return True
    if "tiktok.com" in url.lower() and "/photo/" not in url.lower():
        return False
    return _find_extractor(url) is not None


def _is_facebook_url(url: str) -> bool:
    """Return True if URL is a Facebook post, reel, share, or video link."""
    lower = url.lower()
    return any(d in lower for d in ("facebook.com", "fb.watch", "fb.com"))


def _is_instagram_url(url: str) -> bool:
    """Return True if URL is an Instagram post or carousel."""
    lower = url.lower()
    return "instagram.com" in lower and any(p in lower for p in ("/p/", "/reel/", "/tv/", "/share/"))


def _extract_facebook_post(
    url: str, token: CancellationToken | None = None
) -> tuple[list[str], list[dict[str, Any]]]:
    """Extract image/video URLs and metadata from a Facebook post without requiring login."""
    if token:
        token.raise_if_cancelled()

    import html
    import re
    import urllib.request

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (iPhone; CPU iPhone OS 17_4_1 like Mac OS X) "
            "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4.1 Mobile/15E148 Safari/604.1"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }

    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=20) as resp:
        final_url = resp.geturl()
        content = resp.read().decode("utf-8", errors="ignore")

    if token:
        token.raise_if_cancelled()

    def _meta(prop: str) -> str | None:
        m = re.search(rf'<meta\s+property=["\']og:{prop}["\']\s+content=["\']([^"\']+)["\']', content)
        if not m:
            m = re.search(rf'<meta\s+content=["\']([^"\']+)["\']\s+property=["\']og:{prop}["\']', content)
        return html.unescape(m.group(1)).strip() if m else None

    title = _meta("title") or "Facebook Post"
    desc = _meta("description") or ""
    image_url = _meta("image")
    canonical_url = _meta("url") or final_url

    video_urls = re.findall(
        r'(?:playable_url_quality_hd|browser_native_hd_url)["\']?\s*:\s*["\'](https?:[^"\']+)["\']',
        content,
    )
    if not video_urls:
        video_urls = re.findall(
            r'(?:playable_url|browser_native_sd_url|sd_src)["\']?\s*:\s*["\'](https?:[^"\']+)["\']',
            content,
        )

    id_match = re.search(r'/(\d{10,20})', canonical_url) or re.search(r'share/[prv]/([A-Za-z0-9]+)', url)
    post_id = id_match.group(1) if id_match else "post"

    image_urls: list[str] = []
    image_metas: list[dict[str, Any]] = []

    if video_urls:
        vid_url = video_urls[0].replace(r"\/", "/").replace("&amp;", "&")
        image_urls.append(vid_url)
        clean_title = f"{title} - {desc[:60]}".strip(" -") if desc else title
        image_metas.append({
            "filename": f"facebook_video_{post_id}",
            "extension": "mp4",
            "url": vid_url,
            "username": title,
            "description": desc,
            "title": clean_title,
            "is_video": True,
        })
    elif image_url:
        width, height = 600, 800
        dim_m = re.search(r'mx(\d+)x(\d+)', image_url)
        if dim_m:
            width, height = int(dim_m.group(1)), int(dim_m.group(2))

        image_urls.append(image_url)
        clean_title = f"{title} - {desc[:60]}".strip(" -") if desc else title
        image_metas.append({
            "filename": f"facebook_{post_id}",
            "extension": "jpg",
            "url": image_url,
            "width": width,
            "height": height,
            "username": title,
            "description": desc,
            "title": clean_title,
            "is_video": False,
        })

    return image_urls, image_metas


def _apply_gallery_dl_cookies(cookie_config: Any | None) -> None:
    """Forward MediaForge cookie configuration to gallery-dl's runtime config."""
    if cookie_config is None:
        return
    mode = getattr(cookie_config, "mode", None)
    if not mode or mode is CookieMode.NONE:
        return
    try:
        from gallery_dl import config as gd_config  # type: ignore[import-untyped]
        if mode is CookieMode.NETSCAPE_FILE and getattr(cookie_config, "file_path", None):
            p = Path(cookie_config.file_path).resolve(strict=False)
            if p.exists():
                gd_config.set(("extractor",), "cookies", str(p))
        elif mode in (CookieMode.BROWSER, CookieMode.AUTO):
            target_browser = getattr(cookie_config, "browser", None)
            if mode is CookieMode.AUTO and target_browser is None:
                target_browser = detect_default_browser()
            if target_browser is not None:
                browser_val = getattr(target_browser, "value", str(target_browser))
                profile = getattr(cookie_config, "browser_profile", None)
                # gallery-dl strictly checks `cookies_source.__class__ is list` (NOT tuple!)
                spec: list[str] = [browser_val, profile] if profile else [browser_val]
                gd_config.set(("extractor",), "cookies", spec)
    except Exception as exc:
        _log.debug("Failed to set gallery-dl cookies: %s", exc)


def _extract_instagram_post(
    url: str, token: CancellationToken | None = None
) -> tuple[list[str], list[dict[str, Any]]]:
    """Extract image URLs and metadata from an Instagram post without requiring login."""
    if token:
        token.raise_if_cancelled()

    import yt_dlp
    from yt_dlp.extractor.instagram import InstagramIE

    class _InstagramImageExtractor(InstagramIE):
        def raise_no_formats(self, msg: str, expected: bool = False) -> None:
            pass  # Do not raise for image-only posts or carousels

    ydl = yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "skip_download": True})
    extractor = _InstagramImageExtractor(ydl)
    extractor.initialize()

    info = extractor._real_extract(url)
    if token:
        token.raise_if_cancelled()

    raw_entries = info.get("entries") or [info]
    image_urls: list[str] = []
    image_metas: list[dict[str, Any]] = []

    for i, entry in enumerate(raw_entries, start=1):
        thumbs = entry.get("thumbnails") or []
        if not thumbs:
            continue
        # yt-dlp orders thumbnails from lowest to highest resolution.
        # If explicit width/height exist, take the max; otherwise the last item is the highest resolution.
        best = max(
            thumbs,
            key=lambda t: ((t.get("width") or 0) * (t.get("height") or 0), t.get("preference") or 0),
        )
        if (best.get("width") or 0) <= 0:
            best = thumbs[-1]

        img_url = best.get("url")
        if not img_url:
            continue

        eid = entry.get("id") or f"image_{i}"
        image_urls.append(img_url)
        image_metas.append({
            "filename": eid,
            "extension": "jpg",
            "url": img_url,
            "width": best.get("width"),
            "height": best.get("height"),
            "username": entry.get("uploader") or info.get("uploader") or info.get("channel"),
            "description": entry.get("description") or info.get("description"),
            "timestamp": entry.get("timestamp") or info.get("timestamp"),
            "title": info.get("title") or entry.get("title"),
        })

    return image_urls, image_metas


def _download_direct_image(
    url: str,
    dest: Path,
    token: CancellationToken,
    headers: dict[str, str] | None = None,
) -> Path:
    """Download a single image directly via HTTP with streaming and cancellation support."""
    token.raise_if_cancelled()
    dest.parent.mkdir(parents=True, exist_ok=True)
    hdrs = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        ),
        **(headers or {}),
    }
    req = urllib.request.Request(url, headers=hdrs)
    with urllib.request.urlopen(req, timeout=30) as resp, open(dest, "wb") as f:
        while True:
            token.raise_if_cancelled()
            chunk = resp.read(64 * 1024)
            if not chunk:
                break
            f.write(chunk)
    return dest


_INSTAGRAM_PROFILE_RESERVED: frozenset[str] = frozenset(
    {
        "p",
        "reel",
        "reels",
        "tv",
        "stories",
        "explore",
        "accounts",
        "direct",
        "developer",
        "api",
        "about",
        "legal",
        "directory",
        "graphql",
        "ajax",
        "static",
        "challenge",
        "login",
        "emails",
    }
)
_INSTAGRAM_PROFILE_TABS: frozenset[str] = frozenset(
    {"posts", "reels", "stories", "highlights", "tagged"}
)


def _parse_instagram_profile_tab(url: str) -> tuple[str | None, str | None]:
    """Return ``(username, tab)`` if *url* is an Instagram profile root or feed tab.

    Returns ``(username, None)`` for bare profile roots like
    ``https://www.instagram.com/chhing4488/``, ``(username, tab)`` for tab URLs
    (``/posts/``, ``/reels/``, ``/stories/<user>/``, ``/highlights/``, ``/tagged/``),
    or ``(None, None)`` for individual posts, reels, or single stories.
    """
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(url)
    except ValueError:
        return None, None
    if "instagram.com" not in (parts.netloc or "").lower():
        return None, None
    segments = [s for s in parts.path.strip("/").split("/") if s]
    if not segments:
        return None, None
    first = segments[0].lower()
    if (
        len(segments) == 2
        and first == "stories"
        and segments[1].lower() not in {"highlights", "archive"}
    ):
        return segments[1], "stories"
    if first in _INSTAGRAM_PROFILE_RESERVED:
        return None, None
    if len(segments) == 1:
        return segments[0], None
    if len(segments) == 2 and segments[1].lower() in _INSTAGRAM_PROFILE_TABS:
        return segments[0], segments[1].lower()
    return None, None


def _parse_instagram_profile_url(url: str) -> tuple[bool, str | None]:
    """Check if URL points to an Instagram user profile or profile tab."""
    username, _tab = _parse_instagram_profile_tab(url)
    return (username is not None), username


def _build_instagram_profile_tabs(url: str, username: str) -> MediaMetadata:
    """Return selectable Instagram profile tabs (Posts, Reels, Stories, Highlights)."""
    clean_user = username.lstrip("@")
    base = f"https://www.instagram.com/{clean_user}"
    entries = (
        MediaEntry(
            media_id=f"{clean_user}_posts",
            title="Posts (Photos, Videos & Carousels)",
            url=f"{base}/posts/",
            index=1,
            uploader=clean_user,
            media_type=MediaType.COLLECTION,
        ),
        MediaEntry(
            media_id=f"{clean_user}_reels",
            title="Reels (Short Videos)",
            url=f"{base}/reels/",
            index=2,
            uploader=clean_user,
            media_type=MediaType.COLLECTION,
        ),
        MediaEntry(
            media_id=f"{clean_user}_stories",
            title="Stories (24h Active Stories)",
            url=f"https://www.instagram.com/stories/{clean_user}/",
            index=3,
            uploader=clean_user,
            media_type=MediaType.COLLECTION,
        ),
        MediaEntry(
            media_id=f"{clean_user}_highlights",
            title="Highlights (Saved Stories)",
            url=f"{base}/highlights/",
            index=4,
            uploader=clean_user,
            media_type=MediaType.COLLECTION,
        ),
    )
    return MediaMetadata(
        media_id=f"instagram_profile_{clean_user}",
        source_url=url,
        title=f"@{clean_user} — Instagram Profile",
        extractor="gallery-dl:instagram:profile_tabs",
        media_type=MediaType.PROFILE,
        webpage_url=f"{base}/",
        uploader=clean_user,
        uploader_id=clean_user,
        entries=entries,
        playlist_count=len(entries),
        estimated_size=FileSizeEstimate(None, SizeAccuracy.UNKNOWN),
    )


class _GalleryDlLoggerCompat:
    """Shim adding gallery-dl's ``.traceback(exc)`` method to a standard Python logger."""

    def __init__(self, wrapped: Any) -> None:
        self._wrapped = wrapped

    def traceback(self, exc: BaseException) -> None:
        self._wrapped.debug("gallery-dl traceback: %s", exc)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._wrapped, name)


_DEFAULT_PROFILE_ITEM_LIMIT = 300
_UNLIMITED_PROFILE_SAFETY_CAP = 10_000


def _resolve_profile_item_limit(options: AnalysisOptions | None) -> int | None:
    """Resolve effective item cap from AnalysisOptions, defaulting to 300."""
    if options is None:
        return _DEFAULT_PROFILE_ITEM_LIMIT
    return options.max_playlist_entries


def _facebook_scroll_budget(max_items: int | None) -> tuple[int, int]:
    """Return (effective_max_items, max_scrolls) for Playwright Facebook infinite scroll."""
    if max_items is None:
        return _UNLIMITED_PROFILE_SAFETY_CAP, 400
    capped = max(1, int(max_items))
    return capped, max(45, min(400, (capped // 4) + 15))


def _profile_progress_percent(count: int, max_entries: int | None) -> float:
    """Compute smooth 20..92% analysis progress across 100, 300, 1000+, or unlimited scans."""
    if max_entries is not None and max_entries > 0:
        return min(92.0, 20.0 + (float(count) / float(max_entries)) * 72.0)
    return min(92.0, 20.0 + min(float(count), 1000.0) * 0.072)


def _cancellable_sleep(seconds: float, token: CancellationToken | None) -> None:
    """Sleep in short intervals so cancellation interrupts pacing without hanging."""
    remaining = float(seconds)
    while remaining > 0:
        if token is not None:
            token.raise_if_cancelled()
        slice_sec = min(0.2, remaining)
        time.sleep(slice_sec)
        remaining -= slice_sec
    if token is not None:
        token.raise_if_cancelled()


def _extract_instagram_profile(
    url: str,
    username: str,
    token: CancellationToken | None = None,
    cookies: Any | None = None,
    progress_callback: ProgressCallback | None = None,
    request_id: UUID | None = None,
    tab: str = "posts",
    max_entries: int | None = _DEFAULT_PROFILE_ITEM_LIMIT,
) -> MediaMetadata:
    """Extract items from a specific Instagram profile tab (posts, reels, stories, highlights, tagged)."""
    if token:
        token.raise_if_cancelled()

    import io
    import sys
    from gallery_dl import extractor as gd_extractor
    from gallery_dl.job import Message

    if cookies is not None:
        _apply_gallery_dl_cookies(cookies)

    normalized_tab = tab.lower().strip() if tab else "posts"
    if normalized_tab not in _INSTAGRAM_PROFILE_TABS:
        normalized_tab = "posts"

    tab_urls = {
        "posts": f"https://www.instagram.com/{username}/posts/",
        "reels": f"https://www.instagram.com/{username}/reels/",
        "stories": f"https://www.instagram.com/stories/{username}/",
        "highlights": f"https://www.instagram.com/{username}/highlights/",
        "tagged": f"https://www.instagram.com/{username}/tagged/",
    }
    feed_url = tab_urls[normalized_tab]
    extr = gd_extractor.find(feed_url)
    if extr is None and normalized_tab == "posts":
        extr = gd_extractor.find(f"https://www.instagram.com/{username}/")
    if extr is None:
        raise DownloaderError(
            ErrorCategory.INVALID_URL,
            f"Cannot find extractor for Instagram {normalized_tab}: {url}",
        )

    if getattr(extr, "log", None) is not None and not hasattr(extr.log, "traceback"):
        extr.log = _GalleryDlLoggerCompat(extr.log)

    extr.initialize()

    seen_ids: set[str] = set()
    entries: list[MediaEntry] = []
    thumbnails: list[ThumbnailInfo] = []
    uploader_name = username
    profile_pic: str | None = None
    is_story_feed = normalized_tab in ("stories", "highlights")
    effective_cap = max(1, max_entries) if max_entries is not None else _UNLIMITED_PROFILE_SAFETY_CAP

    _safe_emit(
        progress_callback,
        ProgressEvent(
            request_id=request_id or uuid4(),
            stage=DownloadStage.ANALYZING,
            message=f"Fetching {normalized_tab} from @{username}…",
            percent=15.0,
        ),
        _log,
    )

    orig_stdout, orig_stderr = sys.stdout, sys.stderr
    if sys.stdout is None:
        sys.stdout = io.StringIO()
    if sys.stderr is None:
        sys.stderr = io.StringIO()
    try:
        for msg, item_u, data in extr.items():
            if token:
                token.raise_if_cancelled()

            # Message.Url (3) yields {**post, **file} containing display_url and post metadata
            if msg == Message.Url and isinstance(data, dict):
                user_info = data.get("user") or {}
                if isinstance(user_info, dict):
                    uploader_name = user_info.get("full_name") or user_info.get("username") or uploader_name
                    if not profile_pic:
                        profile_pic = user_info.get("profile_pic_url")

                idx = len(entries) + 1
                thumb_url = data.get("display_url") or (item_u if isinstance(item_u, str) and item_u.startswith("http") else None)
                upload_date = _extract_date([data])

                if is_story_feed:
                    media_url = (
                        item_u
                        if isinstance(item_u, str) and item_u.startswith("http")
                        else str(data.get("video_url") or data.get("display_url") or "")
                    )
                    item_id = str(
                        data.get("media_id")
                        or data.get("pk")
                        or data.get("id")
                        or media_url
                    )
                    if not item_id or not media_url or item_id in seen_ids:
                        continue
                    seen_ids.add(item_id)

                    item_media_type, _ext, type_badge = _classify_gallery_item(media_url, data)
                    if normalized_tab == "stories":
                        title = f"[Story {type_badge}] @{username} {idx}"
                    else:
                        hl_title = str(data.get("highlight_title") or data.get("title") or "").strip()
                        title = (
                            f"[Highlight {type_badge}] {hl_title}"
                            if hl_title
                            else f"[Highlight {type_badge}] @{username} {idx}"
                        )
                    if len(title) > 90:
                        title = title[:87] + "…"
                    item_target_url = media_url
                    entry_media_type = item_media_type
                    duration = _int_or_none(data.get("video_duration") or data.get("duration"))
                else:
                    shortcode = str(data.get("post_shortcode") or data.get("shortcode") or "").strip()
                    item_id = str(shortcode or data.get("post_id") or data.get("pk") or "")
                    if not item_id or item_id in seen_ids:
                        continue
                    seen_ids.add(item_id)

                    caption = str(data.get("description") or data.get("caption") or "").strip()
                    first_line = caption.split("\n")[0].strip() if caption else ""
                    base_title = first_line if first_line else f"Post {shortcode or idx}"
                    if len(base_title) > 80:
                        base_title = base_title[:77] + "…"

                    post_type = str(data.get("type") or "").lower()
                    raw_post_url = str(data.get("post_url") or "")
                    slide_count = _int_or_none(data.get("count")) or 1
                    is_carousel = (
                        slide_count > 1
                        or post_type in ("sidecar", "carousel")
                        or bool(data.get("sidecar_media_id"))
                    )
                    is_reel = (
                        normalized_tab == "reels"
                        or post_type == "reel"
                        or "/reel/" in raw_post_url
                    )
                    is_video = (
                        is_reel
                        or bool(data.get("video_url"))
                        or str(data.get("extension") or "").lower() in ("mp4", "webm", "mov")
                    )

                    if is_carousel:
                        item_target_url = (
                            f"https://www.instagram.com/p/{shortcode}/"
                            if shortcode
                            else (raw_post_url or url)
                        )
                        entry_media_type = MediaType.COLLECTION
                        title = f"[Carousel] {base_title}"
                    elif is_reel:
                        item_target_url = (
                            f"https://www.instagram.com/reel/{shortcode}/"
                            if shortcode
                            else (raw_post_url or url)
                        )
                        entry_media_type = MediaType.VIDEO
                        title = f"[Reel] {base_title}"
                    elif is_video:
                        item_target_url = (
                            f"https://www.instagram.com/reel/{shortcode}/"
                            if shortcode
                            else (raw_post_url or url)
                        )
                        entry_media_type = MediaType.VIDEO
                        title = f"[Video] {base_title}"
                    else:
                        item_target_url = (
                            f"https://www.instagram.com/p/{shortcode}/"
                            if shortcode
                            else (raw_post_url or url)
                        )
                        entry_media_type = MediaType.IMAGE
                        title = f"[Photo] {base_title}"
                    duration = _int_or_none(data.get("video_duration") or data.get("duration"))

                if thumb_url and len(thumbnails) < 5:
                    thumbnails.append(ThumbnailInfo(
                        url=thumb_url,
                        width=_int_or_none(data.get("width")),
                        height=_int_or_none(data.get("height")),
                    ))

                entries.append(MediaEntry(
                    media_id=item_id,
                    title=title,
                    url=item_target_url,
                    index=idx,
                    duration_seconds=duration,
                    thumbnail_url=thumb_url,
                    uploader=username,
                    upload_date=upload_date,
                    media_type=entry_media_type,
                ))

                if progress_callback and (idx % 5 == 0 or idx == 1):
                    _safe_emit(
                        progress_callback,
                        ProgressEvent(
                            request_id=request_id or uuid4(),
                            stage=DownloadStage.ANALYZING,
                            message=f"Discovered {idx} {normalized_tab} item(s) from @{username}…",
                            percent=_profile_progress_percent(idx, max_entries),
                        ),
                        _log,
                    )

                if len(entries) >= effective_cap:
                    break
                if idx > 60 and idx % 12 == 0:
                    _cancellable_sleep(0.8, token)

    except DownloadCancelled:
        raise
    except Exception as exc:
        _log.warning(
            "Instagram profile %s extraction stopped: %s",
            normalized_tab,
            exc,
            exc_info=True,
        )
        if not entries:
            is_login_redirect = "redirect to login" in str(exc).lower() or "login page" in str(exc).lower()
            msg = (
                f"Instagram is requiring login to view @{username}'s {normalized_tab}. "
                f"Instagram has temporarily restricted anonymous requests from your IP."
                if is_login_redirect
                else f"Failed to fetch {normalized_tab} from Instagram profile @{username}: {exc}"
            )
            sugg = (
                "Please import your browser cookies in Settings → Network → Manage Credentials (click 'Import cookies.txt…') "
                "or select your browser under 'Browser Profile' to bypass Instagram's login wall."
                if is_login_redirect
                else "If this profile is private or requires login, configure cookies in Settings."
            )
            raise DownloaderError(
                ErrorCategory.AUTHENTICATION_REQUIRED if is_login_redirect else ErrorCategory.EXTRACTOR_ERROR,
                msg,
                technical_details=str(exc),
                suggestion=sugg,
                retryable=True,
            ) from exc
    finally:
        if orig_stdout is None:
            sys.stdout = orig_stdout
        if orig_stderr is None:
            sys.stderr = orig_stderr

    if not entries:
        if normalized_tab in ("reels", "stories", "highlights", "tagged"):
            raise DownloaderError(
                ErrorCategory.CONTENT_UNAVAILABLE,
                f"No {normalized_tab} found on @{username}'s profile.",
                suggestion="This tab currently has no items, or requires Instagram login cookies.",
            )
        raise DownloaderError(
            ErrorCategory.AUTHENTICATION_REQUIRED,
            f"No {normalized_tab} found for Instagram profile @{username}. "
            f"Instagram is requiring authentication or the account is private.",
            suggestion="Import your browser cookies in Settings → Network → Manage Credentials to access this profile.",
        )

    if profile_pic and not thumbnails:
        thumbnails.append(ThumbnailInfo(url=profile_pic))

    display_name = f"{uploader_name} (@{username})" if uploader_name and uploader_name != username else f"@{username}"
    profile_title = f"{display_name} — {normalized_tab.title()}"

    _safe_emit(
        progress_callback,
        ProgressEvent(
            request_id=request_id or uuid4(),
            stage=DownloadStage.FINALIZING,
            message=f"Found {len(entries)} {normalized_tab} item(s) on @{username}'s profile",
            percent=100.0,
        ),
        _log,
    )

    return MediaMetadata(
        media_id=f"instagram_{normalized_tab}_{username}",
        source_url=url,
        title=profile_title,
        extractor=f"gallery-dl:instagram:{normalized_tab}",
        media_type=MediaType.COLLECTION,
        webpage_url=feed_url,
        uploader=username,
        uploader_id=username,
        thumbnails=tuple(thumbnails),
        entries=tuple(entries),
        playlist_count=len(entries),
        estimated_size=FileSizeEstimate(None, SizeAccuracy.UNKNOWN),
    )


# ---------------------------------------------------------------------------
# Facebook Profile Tabs (Photos, Albums, Reels, Videos)
# ---------------------------------------------------------------------------

_FACEBOOK_PROFILE_RESERVED: frozenset[str] = frozenset(
    {
        "watch",
        "reel",
        "reels",
        "videos",
        "video",
        "posts",
        "photo",
        "photos",
        "share",
        "groups",
        "events",
        "marketplace",
        "gaming",
        "stories",
        "media",
        "sharer",
        "sharer.php",
        "login",
        "help",
        "pages",
        "plugins",
        "dialog",
        "hashtag",
        "search",
        "settings",
        "messages",
        "notifications",
        "bookmarks",
        "friends",
        "saved",
        "memories",
        "live",
        "ads",
    }
)
_FACEBOOK_PROFILE_TABS: frozenset[str] = frozenset({"photos", "photos_albums", "reels", "videos"})


def _parse_facebook_profile_tab(url: str) -> tuple[str | None, str | None, bool]:
    """Return ``(identifier, tab, is_numeric_id)`` if *url* is a Facebook profile root or tab."""
    from urllib.parse import parse_qs, urlsplit

    try:
        parts = urlsplit(url)
    except ValueError:
        return None, None, False
    host = (parts.hostname or "").lower()
    if not (host == "facebook.com" or host.endswith(".facebook.com")):
        return None, None, False

    segments = [s for s in parts.path.strip("/").split("/") if s]
    if not segments:
        return None, None, False

    first = segments[0].lower()
    if first == "profile.php":
        qs = parse_qs(parts.query)
        uid = (qs.get("id") or [""])[0].strip()
        if not uid.isdigit():
            return None, None, False
        sk = (qs.get("sk") or [""])[0].strip().lower()
        if not sk:
            return uid, None, True
        sk_map = {
            "photos": "photos",
            "photos_by": "photos",
            "photos_all": "photos",
            "photos_albums": "photos_albums",
            "reels_tab": "reels",
            "reels": "reels",
            "videos": "videos",
        }
        mapped = sk_map.get(sk)
        if mapped:
            return uid, mapped, True
        return None, None, False

    if first in _FACEBOOK_PROFILE_RESERVED:
        return None, None, False
    if len(segments) == 1:
        return segments[0], None, False
    if len(segments) == 2 and segments[1].lower() in _FACEBOOK_PROFILE_TABS:
        return segments[0], segments[1].lower(), False
    return None, None, False


def _parse_facebook_profile_url(url: str) -> tuple[bool, str | None]:
    """Check if URL points to a Facebook user profile or profile tab."""
    identifier, _tab, _is_num = _parse_facebook_profile_tab(url)
    return (identifier is not None), identifier


def _facebook_tab_url(identifier: str, tab: str, *, is_numeric_id: bool) -> str:
    if is_numeric_id:
        base = f"https://www.facebook.com/profile.php?id={identifier}"
        sk = "reels_tab" if tab == "reels" else tab
        return f"{base}&sk={sk}"
    return f"https://www.facebook.com/{identifier}/{tab}"


def _build_facebook_profile_tabs(
    url: str, identifier: str, *, is_numeric_id: bool = False
) -> MediaMetadata:
    """Return selectable Facebook profile tabs (Photos, Photo Albums, Reels, Videos)."""
    base = (
        f"https://www.facebook.com/profile.php?id={identifier}"
        if is_numeric_id
        else f"https://www.facebook.com/{identifier}"
    )
    entries = (
        MediaEntry(
            media_id=f"fb_{identifier}_photos",
            title="Photos",
            url=_facebook_tab_url(identifier, "photos", is_numeric_id=is_numeric_id),
            index=1,
            uploader=identifier,
            media_type=MediaType.COLLECTION,
        ),
        MediaEntry(
            media_id=f"fb_{identifier}_albums",
            title="Photo Albums",
            url=_facebook_tab_url(identifier, "photos_albums", is_numeric_id=is_numeric_id),
            index=2,
            uploader=identifier,
            media_type=MediaType.COLLECTION,
        ),
        MediaEntry(
            media_id=f"fb_{identifier}_reels",
            title="Reels (Short Videos)",
            url=_facebook_tab_url(identifier, "reels", is_numeric_id=is_numeric_id),
            index=3,
            uploader=identifier,
            media_type=MediaType.COLLECTION,
        ),
        MediaEntry(
            media_id=f"fb_{identifier}_videos",
            title="Videos",
            url=_facebook_tab_url(identifier, "videos", is_numeric_id=is_numeric_id),
            index=4,
            uploader=identifier,
            media_type=MediaType.COLLECTION,
        ),
    )
    return MediaMetadata(
        media_id=f"facebook_profile_{identifier}",
        source_url=url,
        title=f"{identifier} — Facebook Profile",
        extractor="gallery-dl:facebook:profile_tabs",
        media_type=MediaType.PROFILE,
        webpage_url=base,
        uploader=identifier,
        uploader_id=identifier,
        entries=entries,
        playlist_count=len(entries),
        estimated_size=FileSizeEstimate(None, SizeAccuracy.UNKNOWN),
    )


def _extract_facebook_profile_gallery(
    url: str,
    identifier: str,
    *,
    tab: str = "photos",
    is_numeric_id: bool = False,
    token: CancellationToken | None = None,
    cookies: Any | None = None,
    progress_callback: ProgressCallback | None = None,
    request_id: UUID | None = None,
    max_entries: int | None = _DEFAULT_PROFILE_ITEM_LIMIT,
) -> MediaMetadata:
    """Extract Photos or Photo Albums from a Facebook profile via gallery-dl."""
    if token:
        token.raise_if_cancelled()

    import io
    import sys
    from gallery_dl import extractor as gd_extractor
    from gallery_dl.job import Message

    if cookies is not None:
        _apply_gallery_dl_cookies(cookies)

    normalized_tab = "photos_albums" if tab == "photos_albums" else "photos"
    feed_url = _facebook_tab_url(identifier, normalized_tab, is_numeric_id=is_numeric_id)
    extr = gd_extractor.find(feed_url)
    if extr is None and not is_numeric_id:
        extr = gd_extractor.find(f"https://www.facebook.com/{identifier}/{normalized_tab}")
    if extr is None:
        raise DownloaderError(
            ErrorCategory.INVALID_URL,
            f"Cannot find extractor for Facebook {normalized_tab}: {url}",
        )

    if getattr(extr, "log", None) is not None and not hasattr(extr.log, "traceback"):
        extr.log = _GalleryDlLoggerCompat(extr.log)

    extr.initialize()

    seen_ids: set[str] = set()
    entries: list[MediaEntry] = []
    thumbnails: list[ThumbnailInfo] = []
    uploader_name = identifier
    effective_cap = max(1, max_entries) if max_entries is not None else _UNLIMITED_PROFILE_SAFETY_CAP

    _safe_emit(
        progress_callback,
        ProgressEvent(
            request_id=request_id or uuid4(),
            stage=DownloadStage.ANALYZING,
            message=f"Fetching {normalized_tab.replace('_', ' ')} from {identifier}…",
            percent=20.0,
        ),
        _log,
    )

    orig_stdout, orig_stderr = sys.stdout, sys.stderr
    if sys.stdout is None:
        sys.stdout = io.StringIO()
    if sys.stderr is None:
        sys.stderr = io.StringIO()
    try:
        for msg, item_u, data in extr.items():
            if token:
                token.raise_if_cancelled()
            if msg not in (Message.Url, Message.Queue) or not isinstance(data, dict):
                continue
            item_url = str(item_u or data.get("url") or "").strip()
            if not item_url:
                continue
            item_id = str(data.get("id") or data.get("photo_id") or data.get("set_id") or item_url)
            if item_id in seen_ids:
                continue
            seen_ids.add(item_id)

            raw_user = str(data.get("username") or "").strip()
            if raw_user:
                uploader_name = raw_user

            idx = len(entries) + 1
            if msg == Message.Queue and normalized_tab == "photos_albums":
                raw_title = str(data.get("title") or f"Album {idx}").strip()
                title = f"[Album] {raw_title}"
                entry_type = MediaType.COLLECTION
                thumb_url = str(data.get("thumbnail") or "").strip() or None
            else:
                caption = str(data.get("caption") or "").strip()
                first_line = caption.split("\n")[0].strip() if caption else ""
                if len(first_line) > 80:
                    first_line = first_line[:77] + "…"
                title = f"[Photo] {first_line}" if first_line else f"[Photo] {uploader_name} #{idx}"
                entry_type = MediaType.IMAGE
                thumb_url = item_url

            if thumb_url and len(thumbnails) < 5:
                thumbnails.append(ThumbnailInfo(url=thumb_url))

            entries.append(
                MediaEntry(
                    media_id=item_id,
                    title=title,
                    url=item_url,
                    index=idx,
                    thumbnail_url=thumb_url,
                    uploader=uploader_name,
                    upload_date=_extract_date([data]),
                    media_type=entry_type,
                )
            )
            if progress_callback and (idx == 1 or idx % 2 == 0):
                _safe_emit(
                    progress_callback,
                    ProgressEvent(
                        request_id=request_id or uuid4(),
                        stage=DownloadStage.ANALYZING,
                        message=f"Discovered {idx} Facebook item(s) from {identifier}…",
                        percent=_profile_progress_percent(idx, max_entries),
                    ),
                    _log,
                )
            if len(entries) >= effective_cap:
                break
    except DownloadCancelled:
        raise
    except Exception as exc:
        _log.warning(
            "Facebook profile %s extraction stopped: %s",
            normalized_tab,
            exc,
            exc_info=True,
        )
        if not entries:
            raise DownloaderError(
                ErrorCategory.EXTRACTOR_ERROR,
                f"Failed to fetch {normalized_tab} from Facebook profile {identifier}: {exc}",
                technical_details=str(exc),
                suggestion="Import your Facebook browser cookies in Settings → Network if the profile is private or rate-limited.",
                retryable=True,
            ) from exc
    finally:
        if orig_stdout is None:
            sys.stdout = orig_stdout
        if orig_stderr is None:
            sys.stderr = orig_stderr

    if not entries:
        raise DownloaderError(
            ErrorCategory.CONTENT_UNAVAILABLE,
            f"No {normalized_tab.replace('_', ' ')} found on Facebook profile {identifier}.",
            suggestion="This tab may be empty, private, or require Facebook login cookies in Settings → Network.",
        )

    return MediaMetadata(
        media_id=f"facebook_{normalized_tab}_{identifier}",
        source_url=url,
        title=f"{uploader_name} — {normalized_tab.replace('_', ' ').title()}",
        extractor=f"gallery-dl:facebook:{normalized_tab}",
        media_type=MediaType.COLLECTION,
        webpage_url=feed_url,
        uploader=uploader_name,
        uploader_id=identifier,
        thumbnails=tuple(thumbnails),
        entries=tuple(entries),
        playlist_count=len(entries),
        estimated_size=FileSizeEstimate(None, SizeAccuracy.UNKNOWN),
    )


def _load_netscape_cookies_for_playwright(
    cookies: CookieConfig | None, domain_filter: str
) -> list[dict[str, Any]]:
    """Parse matching domain cookies from a Netscape cookies.txt file for Playwright."""
    if cookies is None or cookies.mode is not CookieMode.NETSCAPE_FILE or not cookies.file_path:
        return []
    cookie_path = Path(cookies.file_path)
    if not cookie_path.is_file():
        return []
    results: list[dict[str, Any]] = []
    target = domain_filter.lower()
    try:
        for line in cookie_path.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) < 7:
                continue
            domain = parts[0].strip()
            if target not in domain.lower():
                continue
            name = parts[5].strip()
            value = parts[6]
            if not name:
                continue
            results.append(
                {
                    "name": name,
                    "value": value,
                    "domain": domain,
                    "path": parts[2].strip() or "/",
                    "secure": parts[3].strip().upper() == "TRUE",
                }
            )
    except OSError:
        return []
    return results


def _parse_clock_duration(text: str) -> int | None:
    """Parse duration strings like ``1:00``, ``5:23``, or ``1:02:05`` into seconds."""
    cleaned = text.strip()
    if not cleaned or ":" not in cleaned:
        return None
    parts = cleaned.split(":")
    if len(parts) not in (2, 3) or not all(p.isdigit() for p in parts):
        return None
    nums = [int(p) for p in parts]
    if len(nums) == 2:
        return nums[0] * 60 + nums[1]
    return nums[0] * 3600 + nums[1] * 60 + nums[2]


def _clean_facebook_owner_title(page_title: str, fallback: str) -> str:
    """Strip notification badges like ``(1) `` and trailing ``| Facebook`` from page title."""
    import re

    cleaned = re.sub(r"^\(\d+\)\s*", "", str(page_title or "").strip())
    cleaned = re.sub(r"\s*\|\s*Facebook.*$", "", cleaned, flags=re.I).strip()
    return cleaned or fallback


def _facebook_playwright_collect(
    feed_url: str,
    cookies: CookieConfig | None,
    js_evaluator: str,
    token: CancellationToken | None = None,
    *,
    key_extractor: Callable[[dict[str, Any]], str | None] | None = None,
    max_items: int | None = _DEFAULT_PROFILE_ITEM_LIMIT,
    max_scrolls: int | None = None,
    stagnant_limit: int = 3,
    on_progress: Callable[[int], None] | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """Open *feed_url* in headless Playwright with Facebook cookies and adaptively scroll.

    Collects items incrementally on every scroll pass (surviving DOM virtualization)
    until ``max_items`` unique items are found or ``stagnant_limit`` consecutive scrolls
    yield no new items.
    """
    from playwright.sync_api import sync_playwright
    from .site_headers import CHROME_USER_AGENT

    if token:
        token.raise_if_cancelled()

    pw_cookies = _load_netscape_cookies_for_playwright(cookies, "facebook.com")
    with sync_playwright() as pw:
        browser = None
        for channel in ("chrome", "msedge", None):
            try:
                browser = (
                    pw.chromium.launch(headless=True, channel=channel)
                    if channel
                    else pw.chromium.launch(headless=True)
                )
                break
            except Exception:
                continue
        if browser is None:
            raise DownloaderError(
                ErrorCategory.DEPENDENCY_MISSING,
                "No Chromium/Chrome/Edge browser available to load Facebook profile media.",
            )
        try:
            context = browser.new_context(user_agent=CHROME_USER_AGENT)
            if pw_cookies:
                context.add_cookies(pw_cookies)
            page = context.new_page()
            try:
                page.route(
                    "**/*.{mp4,m4v,webm,woff,woff2,ttf,otf}",
                    lambda route: route.abort(),
                )
            except Exception:
                pass
            page.goto(feed_url, wait_until="domcontentloaded", timeout=25000)
            page.wait_for_timeout(2500)

            effective_max_items, computed_scrolls = _facebook_scroll_budget(max_items)
            effective_scrolls = max_scrolls if max_scrolls is not None else computed_scrolls
            accumulated: list[dict[str, Any]] = []
            seen_keys: set[str] = set()
            prev_count = 0
            stagnant_passes = 0

            for scroll_idx in range(effective_scrolls + 1):
                if token:
                    token.raise_if_cancelled()
                batch = page.evaluate(js_evaluator) or []
                for item in batch:
                    accumulated.append(item)
                    key = (
                        key_extractor(item)
                        if key_extractor is not None
                        else str(item.get("href") or "")
                    )
                    if key:
                        seen_keys.add(key)

                cur_count = len(seen_keys)
                if cur_count > prev_count:
                    prev_count = cur_count
                    stagnant_passes = 0
                    if on_progress is not None:
                        on_progress(prev_count)
                    if prev_count >= effective_max_items:
                        break
                else:
                    stagnant_passes += 1
                    if stagnant_passes >= stagnant_limit:
                        break

                if scroll_idx < effective_scrolls:
                    page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                    page.wait_for_timeout(1800 if stagnant_passes >= 1 else 1300)

            page_title = str(page.title() or "").strip()
            return page_title, accumulated
        finally:
            browser.close()


def _extract_facebook_profile_photos_fast(
    url: str,
    identifier: str,
    *,
    is_numeric_id: bool = False,
    token: CancellationToken | None = None,
    cookies: CookieConfig | None = None,
    progress_callback: ProgressCallback | None = None,
    request_id: UUID | None = None,
    max_entries: int | None = _DEFAULT_PROFILE_ITEM_LIMIT,
) -> MediaMetadata | None:
    """Fast Playwright discovery for Facebook /photos grid using adaptive infinite scroll.

    Each item points to ``https://www.facebook.com/photo/?fbid=<id>`` so downloading
    fetches full original resolution via gallery-dl's ``FacebookPhotoExtractor``.
    Returns ``None`` if Playwright is unavailable or finds 0 photos so callers fall back
    cleanly to ``_extract_facebook_profile_gallery``.
    """
    import re

    if token:
        token.raise_if_cancelled()

    feed_url = _facebook_tab_url(identifier, "photos", is_numeric_id=is_numeric_id)
    req_id = request_id or uuid4()
    _safe_emit(
        progress_callback,
        ProgressEvent(
            request_id=req_id,
            stage=DownloadStage.ANALYZING,
            message=f"Loading Facebook photos from {identifier}…",
            percent=20.0,
        ),
        _log,
    )

    fbid_re = re.compile(r"(?:fbid=|/photos/(?:[^/]+/)?)(\d+)")

    def _photo_key(item: dict[str, Any]) -> str | None:
        m = fbid_re.search(str(item.get("href") or ""))
        return m.group(1) if m else None

    def _report_photo_progress(count: int) -> None:
        _safe_emit(
            progress_callback,
            ProgressEvent(
                request_id=req_id,
                stage=DownloadStage.ANALYZING,
                message=f"Discovered {count} Facebook photo(s) from {identifier}…",
                percent=_profile_progress_percent(count, max_entries),
            ),
            _log,
        )

    page_title, raw_items = _facebook_playwright_collect(
        feed_url,
        cookies,
        """() => Array.from(document.querySelectorAll('a[href*="photo"]')).map(a => {
            const img = a.querySelector('img');
            return {
                href: a.href || '',
                src: img ? (img.src || '') : '',
                alt: img ? (img.alt || '').trim().slice(0, 100) : ''
            };
        }).filter(x => x.src && /fbid=|\\/photos\\//.test(x.href))""",
        token=token,
        key_extractor=_photo_key,
        max_items=max_entries,
        on_progress=_report_photo_progress,
    )

    if token:
        token.raise_if_cancelled()

    clean_owner = _clean_facebook_owner_title(page_title, identifier)
    auto_alt_re = re.compile(r"^(?:May be an image|No photo description|Photo by )", re.I)

    seen_ids: set[str] = set()
    entries: list[MediaEntry] = []
    thumbnails: list[ThumbnailInfo] = []
    effective_cap = max(1, max_entries) if max_entries is not None else _UNLIMITED_PROFILE_SAFETY_CAP

    for item in raw_items:
        href = str(item.get("href") or "")
        match = fbid_re.search(href)
        if not match:
            continue
        fbid = match.group(1)
        if fbid in seen_ids:
            continue
        seen_ids.add(fbid)

        idx = len(entries) + 1
        alt = str(item.get("alt") or "").strip()
        if alt and not auto_alt_re.match(alt):
            caption = alt[:75].rstrip() + ("…" if len(alt) > 75 else "")
            title = f"[Photo] {caption}"
        else:
            title = f"[Photo] {clean_owner} #{idx}"

        thumb_url = str(item.get("src") or "").strip() or None
        if thumb_url and len(thumbnails) < 5:
            thumbnails.append(ThumbnailInfo(url=thumb_url))

        entries.append(
            MediaEntry(
                media_id=fbid,
                title=title,
                url=f"https://www.facebook.com/photo/?fbid={fbid}",
                index=idx,
                thumbnail_url=thumb_url,
                uploader=clean_owner,
                media_type=MediaType.IMAGE,
            )
        )
        if len(entries) >= effective_cap:
            break

    if not entries:
        return None

    return MediaMetadata(
        media_id=f"facebook_photos_{identifier}",
        source_url=url,
        title=f"{clean_owner} — Photos",
        extractor="gallery-dl:facebook:photos",
        media_type=MediaType.COLLECTION,
        webpage_url=feed_url,
        uploader=clean_owner,
        uploader_id=identifier,
        thumbnails=tuple(thumbnails),
        entries=tuple(entries),
        playlist_count=len(entries),
        estimated_size=FileSizeEstimate(None, SizeAccuracy.UNKNOWN),
    )


def _extract_facebook_profile_videos(
    url: str,
    identifier: str,
    *,
    tab: str = "videos",
    is_numeric_id: bool = False,
    token: CancellationToken | None = None,
    cookies: CookieConfig | None = None,
    progress_callback: ProgressCallback | None = None,
    request_id: UUID | None = None,
    max_entries: int | None = _DEFAULT_PROFILE_ITEM_LIMIT,
) -> MediaMetadata:
    """Collect Reels or Videos from a Facebook profile using Playwright + cookies."""
    import re

    if token:
        token.raise_if_cancelled()

    normalized_tab = "reels" if tab == "reels" else "videos"
    feed_url = _facebook_tab_url(identifier, normalized_tab, is_numeric_id=is_numeric_id)
    req_id = request_id or uuid4()

    _safe_emit(
        progress_callback,
        ProgressEvent(
            request_id=req_id,
            stage=DownloadStage.ANALYZING,
            message=f"Loading Facebook {normalized_tab} via Playwright…",
            percent=20.0,
        ),
        _log,
    )

    vid_re = re.compile(r"(?:/reel/|/videos/|/watch/\?v=)(\d+)")

    def _video_key(item: dict[str, Any]) -> str | None:
        m = vid_re.search(str(item.get("href") or ""))
        return m.group(1) if m else None

    def _report_video_progress(count: int) -> None:
        _safe_emit(
            progress_callback,
            ProgressEvent(
                request_id=req_id,
                stage=DownloadStage.ANALYZING,
                message=f"Discovered {count} Facebook {normalized_tab} item(s) from {identifier}…",
                percent=_profile_progress_percent(count, max_entries),
            ),
            _log,
        )

    page_title, raw_links = _facebook_playwright_collect(
        feed_url,
        cookies,
        """() => Array.from(document.querySelectorAll('a[href]')).map(a => ({
            href: a.href || '',
            aria: a.getAttribute('aria-label') || '',
            text: (a.innerText || '').trim().slice(0, 140),
            img: (a.querySelector('img') && a.querySelector('img').src) || ''
        })).filter(x => /\\/reel\\/\\d+|\\/videos\\/\\d+|\\/watch\\/\\?v=\\d+/.test(x.href))""",
        token=token,
        key_extractor=_video_key,
        max_items=max_entries,
        on_progress=_report_video_progress,
    )

    if token:
        token.raise_if_cancelled()

    junk_text_re = re.compile(r"^(?:\d+(?:\.\d+)?[KMB]?|\d+:\d+(?::\d+)?|reel tile preview)$", re.I)

    effective_cap = max(1, max_entries) if max_entries is not None else _UNLIMITED_PROFILE_SAFETY_CAP
    by_id: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for item in raw_links:
        href = str(item.get("href") or "")
        match = vid_re.search(href)
        if not match:
            continue
        vid = match.group(1)
        is_reel = "/reel/" in href or normalized_tab == "reels"
        if vid not in by_id:
            if len(order) >= effective_cap:
                continue
            order.append(vid)
            canonical_url = (
                f"https://www.facebook.com/reel/{vid}/"
                if "/reel/" in href
                else (
                    f"https://www.facebook.com/watch/?v={vid}"
                    if is_numeric_id
                    else f"https://www.facebook.com/{identifier}/videos/{vid}/"
                )
            )
            by_id[vid] = {
                "url": canonical_url,
                "is_reel": is_reel,
                "title": "",
                "duration": None,
                "thumb": None,
            }

        rec = by_id[vid]
        if "/reel/" in href and normalized_tab == "reels":
            rec["is_reel"] = True
            rec["url"] = f"https://www.facebook.com/reel/{vid}/"

        txt = " ".join(str(item.get("text") or "").splitlines()).strip()
        if txt:
            parsed_dur = _parse_clock_duration(txt)
            if parsed_dur is not None and rec["duration"] is None:
                rec["duration"] = parsed_dur
            elif not junk_text_re.match(txt) and len(txt) > len(rec["title"]):
                rec["title"] = txt

        aria = str(item.get("aria") or "").strip()
        if aria and not junk_text_re.match(aria) and len(aria) > len(rec["title"]):
            rec["title"] = aria

        img_src = str(item.get("img") or "").strip()
        if img_src and not rec["thumb"]:
            rec["thumb"] = img_src

    entries: list[MediaEntry] = []
    thumbnails: list[ThumbnailInfo] = []
    for idx, vid in enumerate(order, start=1):
        rec = by_id[vid]
        prefix = "[Reel]" if rec["is_reel"] else "[Video]"
        raw_title = rec["title"] or f"{'Reel' if rec['is_reel'] else 'Video'} {vid}"
        if len(raw_title) > 85:
            raw_title = raw_title[:82] + "…"
        thumb_url = rec["thumb"]
        if thumb_url and len(thumbnails) < 5:
            thumbnails.append(ThumbnailInfo(url=thumb_url))
        entries.append(
            MediaEntry(
                media_id=vid,
                title=f"{prefix} {raw_title}",
                url=rec["url"],
                index=idx,
                duration_seconds=rec["duration"],
                thumbnail_url=thumb_url,
                uploader=identifier,
                media_type=MediaType.VIDEO,
            )
        )

    if not entries:
        raise DownloaderError(
            ErrorCategory.CONTENT_UNAVAILABLE,
            f"No {normalized_tab} found on Facebook profile {identifier}.",
            suggestion="This tab may be empty, private, or require Facebook login cookies in Settings → Network.",
        )

    clean_owner = _clean_facebook_owner_title(page_title, identifier)
    return MediaMetadata(
        media_id=f"facebook_{normalized_tab}_{identifier}",
        source_url=url,
        title=f"{clean_owner} — {normalized_tab.title()}",
        extractor=f"gallery-dl:facebook:{normalized_tab}",
        media_type=MediaType.COLLECTION,
        webpage_url=feed_url,
        uploader=clean_owner,
        uploader_id=identifier,
        thumbnails=tuple(thumbnails),
        entries=tuple(entries),
        playlist_count=len(entries),
        estimated_size=FileSizeEstimate(None, SizeAccuracy.UNKNOWN),
    )


# ---------------------------------------------------------------------------
# Metadata extraction (analysis without download)
# ---------------------------------------------------------------------------

class GalleryDlAnalyzer:
    """Extract metadata from gallery-dl–supported URLs.

    The analyzer uses gallery-dl's ``DataJob`` internally to enumerate all
    image URLs and their metadata without actually downloading anything.
    """

    def __init__(self, *, logger: logging.Logger | None = None) -> None:
        self._logger = logger or _log

    def analyze(
        self,
        url: str,
        *,
        options: AnalysisOptions | None = None,
        cancellation_token: CancellationToken | None = None,
        progress_callback: ProgressCallback | None = None,
    ) -> MediaMetadata:
        """Synchronous analysis — intended for a worker thread."""
        token = cancellation_token or CancellationToken()
        token.raise_if_cancelled()

        request_id = uuid4()
        _safe_emit(progress_callback, ProgressEvent(
            request_id=request_id,
            stage=DownloadStage.ANALYZING,
            message="Extracting gallery metadata via gallery-dl…",
        ), self._logger)

        _load_gallery_dl()
        try:
            from mediaforge.services.engine_updater import ensure_urllib3_percent_re_safe
            ensure_urllib3_percent_re_safe()
        except Exception:
            pass
        from gallery_dl import config as gd_config, extractor as gd_extractor  # type: ignore[import-untyped]
        from gallery_dl.job import DataJob  # type: ignore[import-untyped]

        url = resolve_tiktok_short_url(url)

        # Reset gallery-dl config cleanly and silence stdout (safe on Windows GUI where sys.stdout=None)
        gd_config.clear()
        gd_config.set(("output",), "mode", "null")
        gd_config.set(("extractor", "tiktok"), "audio", True)

        # Apply cookies if configured in options
        if options and hasattr(options, "cookies"):
            _apply_gallery_dl_cookies(options.cookies)

        profile_limit = _resolve_profile_item_limit(options)

        # Check if URL points to an Instagram profile root (returns 4 tabs) or specific tab
        ig_user, ig_tab = _parse_instagram_profile_tab(url)
        if ig_user and ig_tab is None:
            return _build_instagram_profile_tabs(url, ig_user)
        if ig_user and ig_tab is not None:
            return _extract_instagram_profile(
                url=url,
                username=ig_user,
                tab=ig_tab,
                token=token,
                cookies=getattr(options, "cookies", None) if options else None,
                progress_callback=progress_callback,
                request_id=request_id,
                max_entries=profile_limit,
            )

        # Check if URL points to a Facebook profile root (returns 4 tabs) or specific tab
        fb_id, fb_tab, fb_is_num = _parse_facebook_profile_tab(url)
        if fb_id and fb_tab is None:
            return _build_facebook_profile_tabs(url, fb_id, is_numeric_id=fb_is_num)
        if fb_id and fb_tab == "photos":
            tab_cookies = getattr(options, "cookies", None) if options else None
            try:
                fast_photos = _extract_facebook_profile_photos_fast(
                    url=url,
                    identifier=fb_id,
                    is_numeric_id=fb_is_num,
                    token=token,
                    cookies=tab_cookies,
                    progress_callback=progress_callback,
                    request_id=request_id,
                    max_entries=profile_limit,
                )
                if fast_photos is not None:
                    return fast_photos
            except DownloadCancelled:
                raise
            except Exception as fast_err:
                self._logger.debug(
                    "Fast Playwright Facebook photos collector skipped/failed, falling back to gallery-dl: %s",
                    fast_err,
                )
            return _extract_facebook_profile_gallery(
                url=url,
                identifier=fb_id,
                tab="photos",
                is_numeric_id=fb_is_num,
                token=token,
                cookies=tab_cookies,
                progress_callback=progress_callback,
                request_id=request_id,
                max_entries=profile_limit,
            )
        if fb_id and fb_tab == "photos_albums":
            return _extract_facebook_profile_gallery(
                url=url,
                identifier=fb_id,
                tab=fb_tab,
                is_numeric_id=fb_is_num,
                token=token,
                cookies=getattr(options, "cookies", None) if options else None,
                progress_callback=progress_callback,
                request_id=request_id,
                max_entries=profile_limit,
            )
        if fb_id and fb_tab in ("reels", "videos"):
            return _extract_facebook_profile_videos(
                url=url,
                identifier=fb_id,
                tab=fb_tab,
                is_numeric_id=fb_is_num,
                token=token,
                cookies=getattr(options, "cookies", None) if options else None,
                progress_callback=progress_callback,
                request_id=request_id,
                max_entries=profile_limit,
            )

        extr = gd_extractor.find(url)
        if extr is None and not _is_instagram_url(url) and not _is_facebook_url(url):
            raise DownloaderError(
                ErrorCategory.INVALID_URL,
                f"gallery-dl does not support this URL: {url}",
            )

        category = getattr(
            extr,
            "category",
            "facebook" if _is_facebook_url(url) else ("instagram" if _is_instagram_url(url) else "unknown"),
        )
        subcategory = getattr(
            extr,
            "subcategory",
            "post" if (_is_instagram_url(url) or _is_facebook_url(url)) else "",
        )

        image_urls: list[str] = []
        image_metas: list[dict[str, Any]] = []

        # For Facebook posts, try our zero-auth Facebook post extractor first
        if _is_facebook_url(url):
            try:
                image_urls, image_metas = _extract_facebook_post(url, token)
            except Exception as fb_exc:
                self._logger.debug("Initial Facebook extraction attempt: %s", fb_exc)

        # Standard gallery-dl DataJob FIRST for Instagram/X/TikTok/Reddit carousels so ALL
        # mixed slides (photos + videos) are discovered instead of stopping at Slide #1!
        if not image_urls and extr is not None:
            import io
            import sys

            orig_stdout, orig_stderr = sys.stdout, sys.stderr
            if sys.stdout is None:
                sys.stdout = io.StringIO()
            if sys.stderr is None:
                sys.stderr = io.StringIO()
            job = DataJob(url, file=None, resolve=True)
            try:
                job.run()
            except Exception as exc:
                token.raise_if_cancelled()
                if _is_instagram_url(url):
                    try:
                        image_urls, image_metas = _extract_instagram_post(url, token)
                    except Exception:
                        pass
                if not image_urls:
                    raise DownloaderError(
                        ErrorCategory.EXTRACTOR_ERROR,
                        f"gallery-dl extraction failed for {category}: {exc}",
                        technical_details=str(exc),
                        retryable=True,
                    ) from exc
            finally:
                if orig_stdout is None:
                    sys.stdout = orig_stdout
                if orig_stderr is None:
                    sys.stderr = orig_stderr

            token.raise_if_cancelled()
            if not image_urls:
                image_urls = list(job.data_urls)
                image_metas = list(job.data_meta)

        # Zero-auth Instagram fallback ONLY when gallery-dl DataJob returned no slides
        if not image_urls and _is_instagram_url(url):
            try:
                image_urls, image_metas = _extract_instagram_post(url, token)
            except Exception as ig_post_exc:
                self._logger.debug("Instagram post fallback after DataJob: %s", ig_post_exc)

        if not image_urls:
            raise DownloaderError(
                ErrorCategory.EXTRACTOR_ERROR,
                f"No media found at this URL. The {category} post may require "
                f"authentication or may not contain downloadable content.",
                suggestion="Try configuring cookies in Settings for authentication.",
            )

        # Build MediaMetadata from the extracted data.
        title = _extract_title(image_metas, category, subcategory, url)
        uploader = _extract_field(image_metas, "username", "user", "uploader", "author")
        description = _extract_field(image_metas, "description", "caption", "content")
        upload_date = _extract_date(image_metas)

        # Build thumbnail info from the first items.
        thumbnails: list[ThumbnailInfo] = []
        for meta in image_metas[:5]:
            thumb_url = meta.get("display_url") or meta.get("thumbnail") or meta.get("url") or meta.get("_url")
            if thumb_url and isinstance(thumb_url, str):
                thumbnails.append(ThumbnailInfo(
                    url=thumb_url,
                    width=_int_or_none(meta.get("width")),
                    height=_int_or_none(meta.get("height")),
                ))

        # Build entries for multi-item carousels (accurately labeling Video vs Photo vs Audio!).
        entries: list[MediaEntry] = []
        video_count = 0
        image_count = 0
        audio_count = 0
        for i, (img_url, meta) in enumerate(zip(image_urls, image_metas), start=1):
            item_type, extension, kind_label = _classify_gallery_item(img_url, meta)
            if item_type is MediaType.VIDEO:
                video_count += 1
            elif item_type is MediaType.AUDIO:
                audio_count += 1
            else:
                image_count += 1

            filename = meta.get("filename") or f"{kind_label.lower()}_{i}"
            entry_title = f"[{kind_label}] {filename}.{extension}"
            thumb = meta.get("display_url") or meta.get("thumbnail") or meta.get("url") or img_url
            raw_dur = meta.get("duration")
            duration_sec = float(raw_dur) if isinstance(raw_dur, (int, float)) and raw_dur > 0 else None

            entries.append(MediaEntry(
                media_id=f"{category}_{i}",
                title=entry_title,
                url=img_url,
                index=i,
                duration_seconds=duration_sec,
                thumbnail_url=thumb if isinstance(thumb, str) else None,
                media_type=item_type,
            ))

        # Determine overall media type.
        if len(entries) > 1:
            media_type = MediaType.COLLECTION
        elif len(entries) == 1:
            media_type = entries[0].media_type
        else:
            media_type = MediaType.UNKNOWN

        # Build format entry for single item
        formats: list[FormatInfo] = []
        if len(image_metas) == 1:
            meta0 = image_metas[0]
            item_type0, ext, kind_label0 = _classify_gallery_item(image_urls[0], meta0)
            is_vid = item_type0 is MediaType.VIDEO
            w = _int_or_none(meta0.get("width"))
            h = _int_or_none(meta0.get("height"))
            formats.append(FormatInfo(
                format_id="original",
                extension=ext,
                description=f"Original {kind_label0}" + (f" ({w}x{h})" if w and h else ""),
                width=w,
                height=h,
                video_codec="h264" if is_vid else ("none" if item_type0 is MediaType.AUDIO else "mjpeg"),
                audio_codec="aac" if (is_vid or item_type0 is MediaType.AUDIO) else None,
            ))

        metadata = MediaMetadata(
            media_id=f"gallery-dl-{category}-{subcategory}",
            source_url=url,
            title=title,
            extractor=f"gallery-dl:{category}",
            media_type=media_type,
            webpage_url=url,
            uploader=uploader,
            description=description,
            upload_date=upload_date,
            thumbnails=tuple(thumbnails),
            formats=tuple(formats),
            entries=tuple(entries) if len(entries) > 1 else (),
            playlist_count=len(entries) if len(entries) > 1 else None,
            estimated_size=FileSizeEstimate(None, SizeAccuracy.UNKNOWN),
        )

        summary_parts: list[str] = []
        if video_count:
            summary_parts.append(f"{video_count} video(s)")
        if image_count:
            summary_parts.append(f"{image_count} photo(s)")
        if audio_count:
            summary_parts.append(f"{audio_count} audio")
        breakdown = f" ({', '.join(summary_parts)})" if summary_parts else ""

        _safe_emit(progress_callback, ProgressEvent(
            request_id=request_id,
            stage=DownloadStage.FINALIZING,
            percent=100.0,
            message=f"Found {len(image_urls)} item(s){breakdown} via gallery-dl",
        ), self._logger)

        return metadata

    async def analyze_async(
        self,
        url: str,
        *,
        options: AnalysisOptions | None = None,
        cancellation_token: CancellationToken | None = None,
        progress_callback: ProgressCallback | None = None,
    ) -> MediaMetadata:
        token = cancellation_token or CancellationToken()
        try:
            return await asyncio.to_thread(
                self.analyze, url,
                options=options,
                cancellation_token=token,
                progress_callback=progress_callback,
            )
        except asyncio.CancelledError:
            token.cancel("Analysis task cancelled")
            raise


# ---------------------------------------------------------------------------
# Download engine
# ---------------------------------------------------------------------------

class GalleryDlDownloadEngine:
    """Download images using gallery-dl with progress reporting.

    This engine uses gallery-dl's ``DownloadJob`` internally but wraps
    it with :class:`ProgressEvent` emission and :class:`CancellationToken`
    support so it integrates seamlessly with MediaForge's UI.
    """

    def __init__(self, *, logger: logging.Logger | None = None) -> None:
        self._logger = logger or _log

    def download(
        self,
        request: DownloadRequest,
        *,
        progress_callback: ProgressCallback | None = None,
        cancellation_token: CancellationToken | None = None,
    ) -> DownloadResult:
        token = cancellation_token or CancellationToken()
        started_at = utc_now()
        output_dir = request.options.output_directory
        output_dir.mkdir(parents=True, exist_ok=True)

        _safe_emit(progress_callback, ProgressEvent(
            request_id=request.request_id,
            stage=DownloadStage.DOWNLOADING,
            message="Downloading images via gallery-dl…",
        ), self._logger)

        try:
            token.raise_if_cancelled()
            downloaded_files = self._run_gallery_dl(
                url=request.url,
                output_dir=output_dir,
                token=token,
                progress_callback=progress_callback,
                request_id=request.request_id,
                cookies=request.options.cookies,
                display_title=request.display_title,
            )
            token.raise_if_cancelled()

            _safe_emit(progress_callback, ProgressEvent(
                request_id=request.request_id,
                stage=DownloadStage.COMPLETED,
                percent=100.0,
                message=f"Downloaded {len(downloaded_files)} file(s)",
            ), self._logger)

            total_bytes = sum(f.stat().st_size for f in downloaded_files if f.exists())

            return DownloadResult(
                request_id=request.request_id,
                source_url=request.url,
                status=ResultStatus.COMPLETED,
                started_at=started_at,
                finished_at=utc_now(),
                output_files=tuple(downloaded_files),
                bytes_downloaded=total_bytes,
            )

        except DownloadCancelled:
            raise
        except Exception as exc:
            if token.is_cancelled:
                raise DownloadCancelled(token.reason) from exc

            details = categorize_exception(exc)
            self._logger.error("gallery-dl download failed: %s", exc)

            _safe_emit(progress_callback, ProgressEvent(
                request_id=request.request_id,
                stage=DownloadStage.FAILED,
                message=f"Download failed: {exc}",
            ), self._logger)

            return DownloadResult(
                request_id=request.request_id,
                source_url=request.url,
                status=ResultStatus.FAILED,
                started_at=started_at,
                finished_at=utc_now(),
                error=ErrorDetails(
                    category=details.category,
                    message=details.message,
                    technical_details=details.technical_details,
                ),
            )

    async def download_async(
        self,
        request: DownloadRequest,
        *,
        progress_callback: ProgressCallback | None = None,
        cancellation_token: CancellationToken | None = None,
    ) -> DownloadResult:
        token = cancellation_token or CancellationToken()
        try:
            return await asyncio.to_thread(
                self.download, request,
                progress_callback=progress_callback,
                cancellation_token=token,
            )
        except asyncio.CancelledError:
            token.cancel("Download task cancelled")
            raise

    def _run_gallery_dl(
        self,
        url: str,
        output_dir: Path,
        token: CancellationToken,
        progress_callback: ProgressCallback | None,
        request_id: UUID,
        cookies: CookieConfig | None = None,
        display_title: str | None = None,
    ) -> list[Path]:
        """Execute gallery-dl download and collect output file paths."""
        try:
            from mediaforge.services.engine_updater import ensure_urllib3_percent_re_safe
            ensure_urllib3_percent_re_safe()
        except Exception:
            pass
        from gallery_dl import config as gd_config  # type: ignore[import-untyped]
        from gallery_dl.job import DownloadJob  # type: ignore[import-untyped]

        url = resolve_tiktok_short_url(url)

        # Configure gallery-dl for this download.
        gd_config.clear()
        gd_config.set(("output",), "mode", "null")  # Never crash on sys.stdout=None in GUI builds.
        gd_config.set(("extractor",), "base-directory", str(output_dir))
        gd_config.set(("extractor",), "directory", ())  # Flat directory (no subdirs).
        gd_config.set(("extractor",), "filename", "{filename}.{extension}")
        gd_config.set(("extractor",), "skip", True)  # Skip already-downloaded files.
        gd_config.set(("extractor", "tiktok"), "audio", True)  # Keep slideshow audio on TikTok carousels.

        if cookies is not None:
            _apply_gallery_dl_cookies(cookies)

        # Collect downloaded file paths + per-item metadata via a custom hook.
        downloaded: list[Path] = []
        downloaded_records: list[tuple[Path, dict[str, Any]]] = []
        total_found = 0

        # Direct CDN media fast-path (e.g. an individual video/photo/audio slide selected
        # from an analyzed Instagram/X/TikTok/Reddit carousel where gallery-dl has no page extractor).
        if _find_extractor(url) is None and _is_direct_cdn_media_url(url):
            try:
                fname = _infer_direct_media_filename(url)
                dest_file = output_dir / fname
                _safe_emit(progress_callback, ProgressEvent(
                    request_id=request_id,
                    stage=DownloadStage.DOWNLOADING,
                    message=f"Downloading {fname}…",
                    percent=None,
                ), self._logger)
                _download_direct_image(url, dest_file, token)
                if dest_file.exists():
                    return _rename_gallery_outputs(
                        [(dest_file, {})], output_dir, display_title
                    )
            except DownloadCancelled:
                raise
            except Exception as cdn_err:
                self._logger.debug("Direct CDN slide download failed for %s: %s", url, cdn_err)

        # For Facebook posts without a dedicated authenticated gallery-dl extractor
        # (/photo/?fbid= and /media/set use authenticated DownloadJob for full-res downloads).
        prefer_authenticated_fb = (
            ("fbid=" in url.lower() or "/media/set" in url.lower())
            and _find_extractor(url) is not None
        )
        if _is_facebook_url(url) and not prefer_authenticated_fb:
            try:
                img_urls, img_metas = _extract_facebook_post(url, token)
                for i, (i_url, meta) in enumerate(zip(img_urls, img_metas), start=1):
                    token.raise_if_cancelled()
                    _safe_emit(progress_callback, ProgressEvent(
                        request_id=request_id,
                        stage=DownloadStage.DOWNLOADING,
                        message=f"Downloading Facebook image {i}/{len(img_urls)}…",
                        percent=float((i - 1) / max(1, len(img_urls)) * 100),
                    ), self._logger)
                    fn = meta.get("filename") or f"facebook_{i}"
                    ext = meta.get("extension") or "jpg"
                    dest_file = output_dir / f"{fn}.{ext}"
                    _download_direct_image(i_url, dest_file, token)
                    if dest_file.exists():
                        downloaded.append(dest_file)
                        downloaded_records.append((dest_file, dict(meta)))
                if downloaded:
                    return _rename_gallery_outputs(
                        downloaded_records, output_dir, display_title
                    )
            except Exception as fb_err:
                self._logger.debug("Facebook direct download failed: %s", fb_err)

        # We need to subclass DownloadJob to intercept completions.
        class _TrackedDownloadJob(DownloadJob):
            def handle_url(inner_self, dl_url: str, kwdict: dict[str, Any]) -> None:
                nonlocal total_found
                token.raise_if_cancelled()
                total_found += 1
                _safe_emit(progress_callback, ProgressEvent(
                    request_id=request_id,
                    stage=DownloadStage.DOWNLOADING,
                    message=f"Downloading image {total_found}…",
                    percent=None,
                ), self._logger)
                super(_TrackedDownloadJob, inner_self).handle_url(dl_url, kwdict)

                # After download, collect the file path and metadata for clean naming.
                if inner_self.pathfmt and inner_self.pathfmt.path:
                    fpath = Path(inner_self.pathfmt.path)
                    if fpath.exists():
                        downloaded.append(fpath)
                        downloaded_records.append((fpath, dict(kwdict) if isinstance(kwdict, dict) else {}))

            def handle_directory(inner_self, kwdict: dict[str, Any]) -> None:
                token.raise_if_cancelled()
                super(_TrackedDownloadJob, inner_self).handle_directory(kwdict)

        import io
        import sys

        captured_errors: list[str] = []

        class _ErrorCaptureHandler(logging.Handler):
            def emit(self, record: logging.LogRecord) -> None:
                if record.levelno >= logging.WARNING:
                    try:
                        msg = record.getMessage().strip()
                        if msg:
                            captured_errors.append(msg)
                    except Exception:
                        pass

        capture_handler = _ErrorCaptureHandler(level=logging.WARNING)
        root_logger = logging.getLogger()
        root_logger.addHandler(capture_handler)
        orig_stdout, orig_stderr = sys.stdout, sys.stderr
        if sys.stdout is None:
            sys.stdout = io.StringIO()
        if sys.stderr is None:
            sys.stderr = io.StringIO()
        try:
            job = _TrackedDownloadJob(url)
            status = job.run()
        finally:
            root_logger.removeHandler(capture_handler)
            if orig_stdout is None:
                sys.stdout = orig_stdout
            if orig_stderr is None:
                sys.stderr = orig_stderr

        # If gallery-dl couldn't download anything, try direct fallback
        if not downloaded:
            if _is_facebook_url(url):
                try:
                    img_urls, img_metas = _extract_facebook_post(url, token)
                    for i, (i_url, meta) in enumerate(zip(img_urls, img_metas), start=1):
                        token.raise_if_cancelled()
                        _safe_emit(progress_callback, ProgressEvent(
                            request_id=request_id,
                            stage=DownloadStage.DOWNLOADING,
                            message=f"Downloading Facebook image {i}/{len(img_urls)}…",
                            percent=float((i - 1) / max(1, len(img_urls)) * 100),
                        ), self._logger)
                        fn = meta.get("filename") or f"facebook_{i}"
                        ext = meta.get("extension") or "jpg"
                        dest_file = output_dir / f"{fn}.{ext}"
                        _download_direct_image(i_url, dest_file, token)
                        if dest_file.exists():
                            downloaded.append(dest_file)
                except Exception as fb_err:
                    self._logger.debug("Facebook direct download fallback failed: %s", fb_err)
            elif _is_instagram_url(url):
                try:
                    img_urls, img_metas = _extract_instagram_post(url, token)
                    for i, (i_url, meta) in enumerate(zip(img_urls, img_metas), start=1):
                        token.raise_if_cancelled()
                        _safe_emit(progress_callback, ProgressEvent(
                            request_id=request_id,
                            stage=DownloadStage.DOWNLOADING,
                            message=f"Downloading image {i}/{len(img_urls)}…",
                            percent=float((i - 1) / max(1, len(img_urls)) * 100),
                        ), self._logger)
                        fn = meta.get("filename") or f"instagram_{i}"
                        ext = meta.get("extension") or "jpg"
                        dest_file = output_dir / f"{fn}.{ext}"
                        _download_direct_image(i_url, dest_file, token)
                        if dest_file.exists():
                            downloaded.append(dest_file)
                except Exception as ig_err:
                    self._logger.debug("Instagram direct download fallback failed: %s", ig_err)
            elif _is_direct_cdn_media_url(url):
                try:
                    fname = _infer_direct_media_filename(url)
                    dest_file = output_dir / fname
                    _download_direct_image(url, dest_file, token)
                    if dest_file.exists():
                        downloaded.append(dest_file)
                except Exception as dl_err:
                    self._logger.debug("Direct media download fallback failed: %s", dl_err)

        if not downloaded:
            error_summary = "; ".join(dict.fromkeys(captured_errors))[:400]
            lower_err = error_summary.lower()
            is_auth_issue = any(
                tok in lower_err
                for tok in (
                    "unavailable",
                    "login",
                    "sign in",
                    "authenticate",
                    "authentication",
                    "age-restricted",
                    "sensitive",
                    "protected",
                    "nsfw",
                    "401",
                    "403",
                    "unauthorized",
                )
            )
            if is_auth_issue:
                is_x = any(h in url.lower() for h in ("x.com/", "twitter.com/"))
                friendly = (
                    "This X (Twitter) post requires login or age verification. "
                    "Please log in to X in your browser and click Download via the MediaForge extension, "
                    "or import cookies.txt in Settings → Authentication."
                    if is_x
                    else "This post requires authentication or is restricted. "
                    "Please log in via your browser or import cookies.txt in Settings → Authentication."
                )
                raise DownloaderError(
                    ErrorCategory.AUTHENTICATION_REQUIRED,
                    friendly,
                    technical_details=error_summary or f"gallery-dl status {status}",
                    retryable=False,
                )
            raise DownloaderError(
                ErrorCategory.EXTRACTOR_ERROR,
                f"gallery-dl download failed with status {status}",
                technical_details=error_summary or "",
                retryable=False,
            )

        if downloaded_records:
            return _rename_gallery_outputs(downloaded_records, output_dir, display_title)
        return _rename_gallery_outputs(
            [(p, {}) for p in downloaded], output_dir, display_title
        )


# ---------------------------------------------------------------------------
# Clean human-readable renaming for gallery-dl outputs
# ---------------------------------------------------------------------------

_GENERIC_DISPLAY_TITLE_RE = (
    "download",
    "video",
    "untitled",
    "playlist",
    "master",
    "index",
    "stream",
    "manifest",
    "third-party download services",
)


def _is_meaningful_display_title(title: str | None) -> bool:
    """Return True if *title* is a real user/page title rather than a generic placeholder or URL."""
    if not title:
        return False
    cleaned = title.strip()
    if len(cleaned) < 2:
        return False
    lower = cleaned.lower()
    if lower.startswith(("http://", "https://")):
        return False
    if lower in _GENERIC_DISPLAY_TITLE_RE:
        return False
    if lower.startswith("post ") and len(cleaned.split()) == 2:
        return False
    return True


def _strip_media_ext_suffix(stem: str) -> str:
    lower = stem.lower()
    for ext in _DIRECT_MEDIA_EXTENSIONS:
        if lower.endswith(ext) and len(stem) > len(ext):
            return stem[: -len(ext)].rstrip(" .")
    return stem


def _derive_gallery_item_stem(meta: dict[str, Any], display_title: str | None) -> str | None:
    """Choose a clean human-readable filename stem from display_title or gallery-dl metadata."""
    from .paths import sanitize_filename

    if _is_meaningful_display_title(display_title):
        raw_stem = _strip_media_ext_suffix(str(display_title).strip())
        # Strip leading "[Video] " / "[Photo] " / "[Audio] " badge if queued from CollectionPage
        for prefix in ("[Video] ", "[Photo] ", "[Audio] "):
            if raw_stem.startswith(prefix):
                raw_stem = raw_stem[len(prefix) :].strip()
                break
        if _is_meaningful_display_title(raw_stem):
            return sanitize_filename(raw_stem, max_length=120, fallback="media")

    # Build clean stem from gallery-dl post metadata instead of random CDN hash (e.g. cyt0_ndXqyAF2RCd)
    author = ""
    author_obj = meta.get("author") or meta.get("user")
    if isinstance(author_obj, dict):
        author = str(author_obj.get("name") or author_obj.get("username") or "").strip()
    elif isinstance(author_obj, str):
        author = author_obj.strip()
    if not author:
        author = str(meta.get("username") or meta.get("uploader") or "").strip()

    caption = ""
    for key in ("title", "content", "description", "caption", "post_title"):
        val = meta.get(key)
        if isinstance(val, str) and val.strip():
            first_line = " ".join(val.strip().splitlines()[:2]).strip()
            # Drop trailing t.co links common on X/Twitter captions
            import re
            first_line = re.sub(r"\s*https?://t\.co/\S+", "", first_line).strip()
            if first_line:
                caption = first_line[:90].strip()
                break

    post_id = str(
        meta.get("tweet_id")
        or meta.get("post_shortcode")
        or meta.get("shortcode")
        or meta.get("id")
        or ""
    ).strip()

    if author and caption:
        candidate = f"{author} - {caption}"
    elif caption:
        candidate = caption
    elif author and post_id:
        candidate = f"{author}_{post_id}"
    else:
        return None

    return sanitize_filename(candidate, max_length=120, fallback="media")


def _rename_gallery_outputs(
    records: list[tuple[Path, dict[str, Any]]],
    output_dir: Path,
    display_title: str | None,
) -> list[Path]:
    """Safely rename gallery-dl downloaded files from opaque CDN hashes to clean readable names."""
    if not records:
        return []
    total = len(records)
    renamed: list[Path] = []
    for idx, (src_path, meta) in enumerate(records, start=1):
        if not src_path.exists():
            continue
        stem = _derive_gallery_item_stem(meta, display_title)
        if not stem:
            renamed.append(src_path)
            continue
        ext = src_path.suffix or ".mp4"
        numbered_stem = f"{stem} ({idx})" if total > 1 else stem
        candidate = output_dir / f"{numbered_stem}{ext}"
        if candidate.resolve(strict=False) == src_path.resolve(strict=False):
            renamed.append(src_path)
            continue
        counter = 2
        while candidate.exists():
            candidate = output_dir / f"{numbered_stem} ({counter}){ext}"
            counter += 1
        try:
            src_path.rename(candidate)
            renamed.append(candidate)
        except OSError:
            renamed.append(src_path)
    return renamed


# ---------------------------------------------------------------------------
# Private helpers
# ---------------------------------------------------------------------------

def _extract_title(
    metas: list[dict[str, Any]],
    category: str,
    subcategory: str,
    url: str,
) -> str:
    """Try to build a human-readable title from gallery-dl metadata."""
    for meta in metas[:3]:
        for key in ("title", "post_title", "description", "caption", "content"):
            val = meta.get(key)
            if val and isinstance(val, str):
                title = val.strip()
                if len(title) > 120:
                    title = title[:117] + "…"
                return title

    # Fallback: use uploader + category.
    username = _extract_field(metas, "username", "user", "uploader", "author")
    if username:
        return f"{username} — {category} {subcategory}"

    return f"{category} {subcategory} gallery"


def _extract_field(metas: list[dict[str, Any]], *keys: str) -> str | None:
    """Return the first non-empty string value found for any of *keys*."""
    for meta in metas[:3]:
        for key in keys:
            val = meta.get(key)
            if val and isinstance(val, str):
                result = val.strip()
                if result:
                    return result
    return None


def _extract_date(metas: list[dict[str, Any]]) -> date | None:
    """Try to parse an upload date from gallery-dl metadata."""
    for meta in metas[:3]:
        for key in ("date", "created_at", "upload_date", "timestamp"):
            val = meta.get(key)
            if val is None:
                continue
            if isinstance(val, (datetime, date)):
                return val.date() if isinstance(val, datetime) else val
            if isinstance(val, (int, float)):
                try:
                    dt = datetime.fromtimestamp(val, tz=timezone.utc)
                    return dt.date()
                except (ValueError, OSError, OverflowError):
                    continue
            if isinstance(val, str):
                raw = val.strip()[:10]
                try:
                    return date.fromisoformat(raw)
                except ValueError:
                    continue
    return None


def _int_or_none(val: object) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        result = int(val)  # type: ignore[arg-type]
        return result if result >= 0 else None
    except (TypeError, ValueError, OverflowError):
        return None


__all__ = [
    "GalleryDlAnalyzer",
    "GalleryDlDownloadEngine",
    "has_gallery_dl_extractor",
    "is_gallery_dl_candidate",
    "is_tiktok_short_url",
    "resolve_tiktok_short_url",
    "_is_direct_cdn_media_url",
    "_parse_facebook_profile_tab",
    "_parse_facebook_profile_url",
    "_parse_instagram_profile_tab",
    "_parse_instagram_profile_url",
]
