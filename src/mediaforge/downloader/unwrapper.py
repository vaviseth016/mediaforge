"""Automated extraction and unwrapping of embedded media players from aggregator pages."""

from __future__ import annotations

import html
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import urljoin, urlsplit
from urllib.request import Request, urlopen

from .errors import DownloaderError, ErrorCategory, categorize_exception
from .models import MediaMetadata
from .progress import CancellationToken
from .site_headers import CHROME_USER_AGENT, get_site_headers, register_dynamic_headers

_LOGGER = logging.getLogger(__name__)

# Known video hosting and streaming platforms often embedded in aggregator/blog pages
_KNOWN_VIDEO_HOSTS: tuple[tuple[str, str, int], ...] = (
    # (Regex pattern, Display Name, Priority: lower is higher priority)
    (r"youtube\.com/(?:embed|watch)|youtu\.be/", "YouTube", 1),
    (r"player\.vimeo\.com|vimeo\.com/", "Vimeo", 1),
    (r"dailymotion\.com/(?:embed|video)|dai\.ly/", "Dailymotion", 1),
    (r"bilibili\.com/(?:video|player)", "Bilibili", 1),
    (r"streamtape\.com", "Streamtape", 2),
    (r"dood\.(?:to|watch|so|pm|cx|ws|stream|sh)|doodstream\.com", "Doodstream", 2),
    (r"mixdrop\.(?:co|to|ch|bz|gl|ag)", "Mixdrop", 2),
    (r"streamwish\.(?:com|to|top|site)", "Streamwish", 2),
    (r"filelions\.(?:com|to|live|online|site)", "Filelions", 2),
    (r"vidguard\.(?:to|org)", "Vidguard", 2),
    (r"voe\.(?:sx|net)", "VOE", 2),
    (r"upstream\.(?:to)", "Upstream", 2),
    (r"streamhub\.(?:to|ink)", "Streamhub", 2),
    (r"turbovid\.(?:io|com)", "Turbovid", 2),
    (r"luluvdo\.(?:com)", "Luluvdo", 2),
    (r"ok\.ru/videoembed", "Odnoklassniki", 2),
    (r"vk\.com/video_ext\.php", "VK", 2),
    (r"abyssplayer\.com|abyss\.to|abysscdn\.com", "AbyssPlayer", 4),
)

# Ad networks, tracking scripts, and widget iframes to ignore
_IGNORED_DOMAINS: tuple[str, ...] = (
    "googleads",
    "doubleclick",
    "googletagmanager",
    "googletagservices",
    "facebook.com/plugins",
    "twitter.com/widgets",
    "disqus.com",
    "adservice",
    "amazon-adsystem",
    "google-analytics",
    "analytics",
    "recaptcha",
    "hcaptcha",
    "trustpilot",
    "scorecardresearch",
)

_STREAM_URL_RE = re.compile(
    r"https?://[^\s\"'<>]+?\.(?:m3u8|mp4|webm|mkv)(?:\?[^\s\"'<>]*)?", re.IGNORECASE
)
_META_VIDEO_RE = re.compile(
    r"""<meta[^>]+?(?:property|name)=["'](?:og:video|og:video:url|og:video:secure_url|twitter:player)["'][^>]+?content=["']([^"']+)["']""",
    re.IGNORECASE,
)
_PAGE_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_OG_TITLE_RE = re.compile(
    r"""<meta[^>]+?(?:property|name)=["'](?:og:title|twitter:title)["'][^>]+?content=["']([^"']+)["']""",
    re.IGNORECASE,
)
_TELEGRAM_POST_RE = re.compile(
    r"^/(?:s/)?([A-Za-z0-9_]{4,})/(\d+)(?:$|[/?#])",
    re.IGNORECASE,
)
_XHS_MASTER_URL_RE = re.compile(
    r'"masterUrl"\s*:\s*"(https?:[^"]+)"',
    re.IGNORECASE,
)
_XHS_VIDEO_KEY_RE = re.compile(
    r'"originVideoKey"\s*:\s*"([^"]+)"',
    re.IGNORECASE,
)
_THREADS_VIDEO_VERSIONS_RE = re.compile(
    r'"video_versions"\s*:\s*\[\s*\{[^\]]*?"url"\s*:\s*"(https?:[^"]+)"',
    re.IGNORECASE | re.DOTALL,
)


@dataclass(frozen=True, slots=True)
class EmbeddedCandidate:
    url: str
    host_name: str
    kind: str
    priority: int


def is_candidate_webpage_for_unwrapping(url: str) -> bool:
    """Return True if url is an HTTP/HTTPS URL that could be a webpage embedding media."""
    try:
        parts = urlsplit(url)
        return parts.scheme.casefold() in ("http", "https") and bool(parts.hostname)
    except Exception:
        return False


def fetch_webpage_html(
    url: str,
    *,
    timeout: float = 12.0,
    cancellation_token: CancellationToken | None = None,
) -> tuple[str, str | None]:
    """Fetch HTML content and extract the title, respecting cancellation."""
    if cancellation_token:
        cancellation_token.raise_if_cancelled()
    headers = {
        "User-Agent": CHROME_USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": url,
    }
    headers.update(get_site_headers(url))
    req = Request(url, headers=headers)
    with urlopen(req, timeout=timeout) as response:
        raw_bytes = response.read(2_000_000)  # limit to 2MB of HTML
        charset = response.headers.get_content_charset() or "utf-8"
        try:
            content = raw_bytes.decode(charset, errors="replace")
        except Exception:
            content = raw_bytes.decode("utf-8", errors="replace")

    title_match = _OG_TITLE_RE.search(content) or _PAGE_TITLE_RE.search(content)
    page_title = html.unescape(title_match.group(1).strip()) if title_match else None
    return content, page_title


def extract_embedded_candidates(html_content: str, page_url: str) -> list[EmbeddedCandidate]:
    """Scan HTML for embedded video players, iframes, and stream URLs."""
    candidates: list[EmbeddedCandidate] = []
    seen: set[str] = set()

    def add(raw_url: str, kind: str, host_name: str = "", priority: int = 3) -> None:
        cleaned = raw_url.strip()
        if not cleaned or cleaned.startswith(("javascript:", "data:", "mailto:", "#")):
            return
        abs_url = urljoin(page_url, html.unescape(cleaned))
        parts = urlsplit(abs_url)
        host = (parts.hostname or "").lower()
        if not host or parts.path in ("", "/"):
            return
        for ignored in _IGNORED_DOMAINS:
            if ignored in host:
                return
        if abs_url in seen:
            return
        seen.add(abs_url)

        # Match known video hosts
        resolved_host = host_name or host
        resolved_priority = priority
        for pattern, name, prio in _KNOWN_VIDEO_HOSTS:
            if re.search(pattern, abs_url, re.IGNORECASE):
                resolved_host = name
                resolved_priority = min(resolved_priority, prio)
                break

        candidates.append(
            EmbeddedCandidate(
                url=abs_url,
                host_name=resolved_host,
                kind=kind,
                priority=resolved_priority,
            )
        )

    # 1. Direct .m3u8 or .mp4 stream URLs found in HTML or scripts (highest priority)
    for match in _STREAM_URL_RE.finditer(html_content):
        add(match.group(0), "Direct Video Stream", priority=1)

    # 2. <video> and <source> tags
    for match in re.finditer(
        r"""<(?:video|source)[^>]+?(?:src|data-src)=["']([^"']+)["']""",
        html_content,
        re.IGNORECASE,
    ):
        add(match.group(1), "HTML5 Video Tag", priority=1)

    # 3. OpenGraph / Twitter video meta tags
    for match in _META_VIDEO_RE.finditer(html_content):
        add(match.group(1), "Video Meta Tag", priority=1)

    # 4. <iframe> and <embed> tags (standard third-party players)
    for match in re.finditer(
        r"""<(?:iframe|embed)[^>]+?(?:src|data-src)=["']([^"']+)["']""",
        html_content,
        re.IGNORECASE,
    ):
        add(match.group(1), "Embedded Player Iframe", priority=2)

    # 5. Fallback scan for known host links anywhere in page
    for pattern, name, prio in _KNOWN_VIDEO_HOSTS:
        for match in re.finditer(
            r"""https?://[^\s"'<>]*?""" + pattern + r"""[^\s"'<>]*""",
            html_content,
            re.IGNORECASE,
        ):
            add(match.group(0), f"Player Link ({name})", host_name=name, priority=prio)

    # 6. Next-Gen Social Media Resolvers (Xiaohongshu/RED, Threads.net, Telegram public posts)
    for social_cand in _extract_social_candidates(html_content, page_url):
        if social_cand.url not in seen:
            seen.add(social_cand.url)
            candidates.append(social_cand)

    # Sort by priority (1=direct streams, 2=known hosts, 3=iframes, 4=obfuscated)
    candidates.sort(key=lambda c: c.priority)
    return candidates


def _decode_json_escaped_url(raw: str) -> str:
    """Decode JSON-escaped URLs such as \\u002F or \\/ found in SSR state blobs."""
    cleaned = (
        raw.replace(r"\/", "/")
        .replace(r"\u002F", "/")
        .replace(r"\u002f", "/")
        .replace(r"\u0026", "&")
        .replace(r"\u003D", "=")
        .replace(r"\u003d", "=")
    )
    return html.unescape(cleaned).strip()


def _extract_social_candidates(html_content: str, page_url: str) -> list[EmbeddedCandidate]:
    """Extract direct video streams from Xiaohongshu (RED), Threads.net, and Telegram posts."""
    results: list[EmbeddedCandidate] = []
    seen: set[str] = set()
    try:
        parts = urlsplit(page_url)
        host = (parts.hostname or "").casefold().removeprefix("www.")
        path = parts.path or ""
    except Exception:
        host = ""
        path = ""

    def append_candidate(url: str, host_name: str, kind: str, priority: int = 1) -> None:
        u = _decode_json_escaped_url(url)
        if not u.startswith(("http://", "https://")) or u in seen:
            return
        seen.add(u)
        results.append(
            EmbeddedCandidate(url=u, host_name=host_name, kind=kind, priority=priority)
        )

    # Xiaohongshu (RED) SSR state extraction
    if "xiaohongshu.com" in host or "xhslink.com" in host or "__INITIAL_STATE__" in html_content:
        for m in _XHS_MASTER_URL_RE.finditer(html_content):
            append_candidate(m.group(1), "Xiaohongshu", "Xiaohongshu Master Stream", priority=1)
        for m in _XHS_VIDEO_KEY_RE.finditer(html_content):
            key = _decode_json_escaped_url(m.group(1)).lstrip("/")
            if key:
                append_candidate(
                    f"https://sns-video-bd.xhscdn.com/{key}",
                    "Xiaohongshu",
                    "Xiaohongshu CDN Video",
                    priority=1,
                )

    # Threads.net video_versions JSON extraction
    if "threads.net" in host or "threads.com" in host or '"video_versions"' in html_content:
        for m in _THREADS_VIDEO_VERSIONS_RE.finditer(html_content):
            append_candidate(m.group(1), "Threads", "Threads Video Stream", priority=1)

    # Telegram public post embed extraction
    if host in {"t.me", "telegram.me", "telegram.dog"}:
        m_post = _TELEGRAM_POST_RE.match(path)
        if m_post:
            channel, post_id = m_post.group(1), m_post.group(2)
            # First check if current HTML already contains telesco.pe / cdn-telegram video
            for m_vid in re.finditer(
                r"""<video[^>]+src=["'](https?://[^"']+)["']""", html_content, re.IGNORECASE
            ):
                append_candidate(m_vid.group(1), "Telegram", "Telegram Post Video", priority=1)
            if not results and "embed=1" not in (parts.query or ""):
                embed_url = f"https://t.me/{channel}/{post_id}?embed=1&mode=tme"
                try:
                    embed_html, _ = fetch_webpage_html(embed_url, timeout=8.0)
                    for m_vid in re.finditer(
                        r"""<video[^>]+src=["'](https?://[^"']+)["']""",
                        embed_html,
                        re.IGNORECASE,
                    ):
                        vid_url = _decode_json_escaped_url(m_vid.group(1))
                        register_dynamic_headers(
                            vid_url,
                            {"Referer": embed_url, "User-Agent": CHROME_USER_AGENT},
                            page_url=embed_url,
                        )
                        append_candidate(
                            vid_url, "Telegram", "Telegram Embed Video", priority=1
                        )
                except Exception as exc:
                    _LOGGER.debug("Telegram embed probe failed for %s: %s", embed_url, exc)

    return results


def sniff_streams_with_playwright(
    url: str,
    *,
    timeout_ms: int = 8000,
    cancellation_token: CancellationToken | None = None,
) -> list[EmbeddedCandidate]:
    """Use headless Chromium (Playwright) to intercept dynamic XHR/Fetch .m3u8/.mpd/.mp4 streams.

    Degrades gracefully (returns empty list) if Playwright or browser binaries are unavailable.
    """
    if cancellation_token:
        cancellation_token.raise_if_cancelled()

    try:
        from playwright.sync_api import sync_playwright
    except Exception:
        return []

    captured: list[EmbeddedCandidate] = []
    seen: set[str] = set()

    def record_stream(stream_url: str, req_headers: Mapping[str, str] | None = None) -> None:
        cleaned = stream_url.strip()
        if not cleaned.startswith(("http://", "https://")) or cleaned in seen:
            return
        lower = cleaned.casefold()
        for ignored in _IGNORED_DOMAINS:
            if ignored in lower:
                return
        # Ignore tiny segment chunks if we want the manifest or full stream
        if lower.endswith(".ts") and ("segment" in lower or "frag" in lower):
            return
        seen.add(cleaned)
        register_dynamic_headers(cleaned, req_headers, page_url=url)
        host = (urlsplit(cleaned).hostname or "HeadlessSniffer").casefold()
        prio = 1 if (".m3u8" in lower or ".mpd" in lower) else 2
        captured.append(
            EmbeddedCandidate(
                url=cleaned,
                host_name=host,
                kind="Playwright Sniffed Stream",
                priority=prio,
            )
        )

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                context = browser.new_context(
                    user_agent=CHROME_USER_AGENT,
                    ignore_https_errors=True,
                )
                page = context.new_page()

                def on_request(request: Any) -> None:
                    try:
                        req_url = str(request.url or "")
                        lower = req_url.casefold()
                        if any(
                            ext in lower
                            for ext in (".m3u8", ".mpd", ".mp4", ".webm", ".mkv", ".m4v")
                        ):
                            record_stream(req_url, request.headers)
                    except Exception:
                        pass

                def on_response(response: Any) -> None:
                    try:
                        resp_url = str(response.url or "")
                        ct = str(response.headers.get("content-type") or "").casefold()
                        if any(
                            mime in ct
                            for mime in (
                                "mpegurl",
                                "dash+xml",
                                "video/mp4",
                                "video/webm",
                                "video/x-matroska",
                            )
                        ):
                            record_stream(resp_url, response.request.headers)
                    except Exception:
                        pass

                page.on("request", on_request)
                page.on("response", on_response)

                page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
                if cancellation_token:
                    cancellation_token.raise_if_cancelled()
                page.wait_for_timeout(1200)

                # Also inspect live DOM <video> and <source> elements rendered by JS
                try:
                    dom_srcs = page.eval_on_selector_all(
                        "video, video source",
                        "els => els.map(e => e.currentSrc || e.src || e.getAttribute('src')).filter(Boolean)",
                    )
                    if isinstance(dom_srcs, list):
                        for src in dom_srcs:
                            if isinstance(src, str) and src.startswith(("http://", "https://")):
                                record_stream(src, {"Referer": url, "User-Agent": CHROME_USER_AGENT})
                except Exception:
                    pass
            finally:
                browser.close()
    except Exception as exc:
        _LOGGER.debug("Playwright stream sniffer skipped/failed for %s: %s", url, exc)

    captured.sort(key=lambda c: c.priority)
    return captured


def unwrap_embedded_media(
    source_url: str,
    *,
    ydl_factory: Any,
    parameters: dict[str, Any],
    cancellation_token: CancellationToken,
    metadata_converter: Callable[[Mapping[str, Any], str], MediaMetadata],
    logger: logging.Logger | None = None,
) -> MediaMetadata:
    """Fetch page, detect embedded video players, and attempt to resolve media stream."""
    log = logger or _LOGGER
    cancellation_token.raise_if_cancelled()
    log.info("Attempting embedded video auto-unwrapper on %s", source_url)

    try:
        html_content, page_title = fetch_webpage_html(
            source_url,
            timeout=float(parameters.get("socket_timeout", 10.0)),
            cancellation_token=cancellation_token,
        )
    except Exception as exc:
        log.debug("Failed to fetch webpage HTML for unwrapping: %s", exc)
        raise DownloaderError(
            ErrorCategory.INVALID_URL,
            "Enter a valid HTTP or HTTPS media URL.",
            technical_details=f"Webpage fetch failed: {exc}",
        ) from exc

    candidates = extract_embedded_candidates(html_content, source_url)
    if not candidates:
        log.info("No static embedded media found on %s; trying Playwright stream sniffer", source_url)
        candidates = sniff_streams_with_playwright(
            source_url,
            cancellation_token=cancellation_token,
        )
    if not candidates:
        raise DownloaderError(
            ErrorCategory.INVALID_URL,
            "This webpage does not appear to contain any supported or embedded video streams.",
            technical_details=f"Scanned {len(html_content):,} bytes of HTML from {source_url}; no video elements found.",
            suggestion="Verify that the link is a video page, or open the video in your browser and copy the direct stream URL.",
        )

    log.info(
        "Found %d embedded media candidates: %s",
        len(candidates),
        [c.host_name for c in candidates],
    )

    failures: list[tuple[str, str, str]] = []  # (host_name, url, reason)

    for candidate in candidates:
        cancellation_token.raise_if_cancelled()
        log.debug("Probing candidate %s (%s)", candidate.host_name, candidate.url)
        try:
            with ydl_factory(parameters) as ydl:
                info = ydl.extract_info(candidate.url, download=False)
            if isinstance(info, Mapping):
                # SUCCESS! Convert to MediaMetadata
                metadata = metadata_converter(info, candidate.url)
                # Enrich title if original title was generic or if page has rich title
                resolved_title = metadata.title
                if (
                    not resolved_title
                    or len(resolved_title) < 5
                    or "@" in resolved_title
                    or resolved_title.endswith((".mp4", ".m3u8"))
                ) and page_title:
                    resolved_title = page_title
                # Return metadata with webpage_url pointing to original aggregator page
                return MediaMetadata(
                    media_id=metadata.media_id,
                    source_url=candidate.url,  # The actual downloadable media stream URL
                    title=resolved_title,
                    extractor=f"{metadata.extractor}+unwrapped",
                    media_type=metadata.media_type,
                    webpage_url=source_url,  # Original webpage URL
                    uploader=metadata.uploader,
                    uploader_id=metadata.uploader_id,
                    channel=metadata.channel,
                    channel_id=metadata.channel_id,
                    description=metadata.description,
                    duration_seconds=metadata.duration_seconds,
                    upload_date=metadata.upload_date,
                    view_count=metadata.view_count,
                    like_count=metadata.like_count,
                    live_status=metadata.live_status,
                    age_limit=metadata.age_limit,
                    thumbnails=metadata.thumbnails,
                    formats=metadata.formats,
                    entries=metadata.entries,
                    subtitle_languages=metadata.subtitle_languages,
                    automatic_caption_languages=metadata.automatic_caption_languages,
                    playlist_count=metadata.playlist_count,
                    estimated_size=metadata.estimated_size,
                )
        except Exception as exc:
            # Capture specific failure reason
            details = categorize_exception(exc)
            err_str = str(exc)
            if "404" in err_str or "Not Found" in err_str:
                reason = "File deleted or expired (HTTP 404)"
            elif "403" in err_str or "Forbidden" in err_str:
                reason = "Access forbidden / Cloudflare protected"
            elif "abyss" in candidate.url.lower():
                reason = "Proprietary encrypted player"
            elif details.category == ErrorCategory.AUTHENTICATION_REQUIRED:
                reason = "Login or premium membership required"
            else:
                reason = details.message or "Unsupported stream format"
            failures.append((candidate.host_name, candidate.url, reason))

    # All candidates failed
    lines = [f"• {host}: {reason}" for host, _url, reason in failures]
    summary_list = "\n".join(lines)
    raise DownloaderError(
        ErrorCategory.CONTENT_UNAVAILABLE,
        f"Detected {len(candidates)} embedded player(s) on this page, but none could be loaded.",
        technical_details=f"Embedded players probed:\n{summary_list}",
        suggestion=(
            "The embedded video files may have been removed by the hosting providers or are encrypted. "
            "If the video plays in your browser, open Developer Tools (F12 > Network), filter for '.m3u8' or 'mp4', "
            "and paste the direct stream link."
        ),
    )


__all__ = [
    "EmbeddedCandidate",
    "extract_embedded_candidates",
    "fetch_webpage_html",
    "is_candidate_webpage_for_unwrapping",
    "sniff_streams_with_playwright",
    "unwrap_embedded_media",
]
