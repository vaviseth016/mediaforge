"""Safe URL candidate extraction and stable duplicate detection."""

from __future__ import annotations

import html
import ipaddress
import re
from collections.abc import Iterable
from urllib.parse import SplitResult, urlsplit, urlunsplit
from urllib.request import Request, urlopen

from .errors import DownloaderError, ErrorCategory

_URL_RE = re.compile(r"(?i)(?<![\w+.-])(?:https?://|magnet:\?)[^\s<>\"'`]+")
_ALWAYS_TRAILING = ".,;:!?"
_PAIRS = {")": "(", "]": "[", "}": "{"}
_MAX_URL_LENGTH = 8192


def is_magnet_or_torrent_url(url: str) -> bool:
    """Return True if the URL is a BitTorrent magnet URI or a .torrent file URL."""
    if not url:
        return False
    candidate = url.strip()
    if candidate.casefold().startswith("magnet:?"):
        return "xt=urn:" in candidate.casefold()
    try:
        parts = urlsplit(candidate)
        if parts.scheme.casefold() in {"http", "https"} and (parts.path or "").casefold().endswith(".torrent"):
            return True
    except Exception:
        pass
    return False

_SHORT_REDIRECT_HOSTS: frozenset[str] = frozenset(
    {
        "fb.watch",
        "vt.tiktok.com",
        "vm.tiktok.com",
        "xhslink.com",
        "b23.tv",
        "dai.ly",
        "bit.ly",
        "tinyurl.com",
        "t.co",
        "redd.it",
        "pin.it",
        "shorturl.at",
        "is.gd",
        "cutt.ly",
        "rb.gy",
        "ow.ly",
    }
)

_SHORT_REDIRECT_PATH_RE = re.compile(
    r"^/(?:share/(?:r|v|p|reel)/|s/)[A-Za-z0-9_-]+",
    re.IGNORECASE,
)


def is_short_redirect_url(url: str) -> bool:
    """Return True if the URL is a known short-link or share-redirect wrapper."""
    try:
        parts = urlsplit(url.strip())
        host = (parts.hostname or "").casefold().removeprefix("www.")
    except Exception:
        return False
    if not host:
        return False
    if host in _SHORT_REDIRECT_HOSTS:
        return True
    if host in {"facebook.com", "m.facebook.com", "web.facebook.com", "instagram.com"}:
        if _SHORT_REDIRECT_PATH_RE.match(parts.path or ""):
            return True
    return False


def expand_short_url(url: str, *, timeout: float = 8.0) -> str:
    """Follow HTTP 301/302/307/308 redirects on short/share links to resolve canonical URL."""
    if not is_short_redirect_url(url):
        return url
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/131.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }
    for method in ("HEAD", "GET"):
        try:
            req = Request(url, headers=headers, method=method)
            with urlopen(req, timeout=timeout) as resp:
                resolved = str(resp.geturl() or "").strip()
                if resolved and resolved != url and is_valid_media_url(resolved):
                    return validate_media_url(resolved)
        except Exception:
            continue
    return url


def extract_url_candidates(text: str, *, limit: int = 10_000) -> tuple[str, ...]:
    """Extract valid HTTP(S) URLs from arbitrary text, preserving first-seen order."""

    if limit < 1:
        raise ValueError("limit must be positive")
    decoded = html.unescape(text)
    candidates: list[str] = []
    seen: set[str] = set()
    for match in _URL_RE.finditer(decoded):
        raw = _strip_sentence_punctuation(match.group(0))
        try:
            normalized = validate_media_url(raw)
        except (DownloaderError, ValueError):
            continue
        key = normalize_url_for_dedup(normalized)
        if key in seen:
            continue
        seen.add(key)
        candidates.append(normalized)
        if len(candidates) >= limit:
            break
    return tuple(candidates)


def deduplicate_urls(urls: Iterable[str]) -> tuple[str, ...]:
    """Validate and de-duplicate URLs without reordering the first occurrences."""

    result: list[str] = []
    seen: set[str] = set()
    for url in urls:
        normalized = validate_media_url(url)
        key = normalize_url_for_dedup(normalized)
        if key not in seen:
            seen.add(key)
            result.append(normalized)
    return tuple(result)


def validate_media_url(url: str) -> str:
    """Return a canonical HTTP(S) or Magnet URL or raise a categorized validation error."""

    candidate = url.strip()
    if not candidate or len(candidate) > _MAX_URL_LENGTH:
        raise DownloaderError(ErrorCategory.INVALID_URL)
    if any(ord(character) < 32 or ord(character) == 127 for character in candidate):
        raise DownloaderError(ErrorCategory.INVALID_URL)
    try:
        parts = urlsplit(candidate)
        scheme = parts.scheme.casefold()
        if scheme == "magnet":
            if not parts.query or "xt=urn:" not in parts.query.casefold():
                raise DownloaderError(ErrorCategory.INVALID_URL)
            return urlunsplit(("magnet", "", "", parts.query, parts.fragment))
        if scheme not in {"http", "https"} or not parts.hostname:
            raise DownloaderError(ErrorCategory.INVALID_URL)
        if parts.username is not None or parts.password is not None:
            raise DownloaderError(
                ErrorCategory.INVALID_URL,
                "URLs containing embedded credentials are not accepted.",
            )
        port = parts.port  # Access validates malformed and out-of-range ports.
        host = _canonical_host(parts.hostname)
        if not host:
            raise DownloaderError(ErrorCategory.INVALID_URL)
        netloc = f"[{host}]" if ":" in host else host
        if port is not None and not (
            (scheme == "http" and port == 80) or (scheme == "https" and port == 443)
        ):
            netloc = f"{netloc}:{port}"
        return urlunsplit((scheme, netloc, parts.path or "", parts.query, parts.fragment))
    except DownloaderError:
        raise
    except (UnicodeError, ValueError) as exc:
        raise DownloaderError(ErrorCategory.INVALID_URL, technical_details=exc) from exc


def normalize_url_for_dedup(url: str) -> str:
    """Create a stable comparison key without changing semantically relevant data."""

    canonical = validate_media_url(url)
    parts = urlsplit(canonical)
    if parts.scheme.casefold() == "magnet":
        m = re.search(r"(?i)(xt=urn:[a-z0-9]+:[a-z0-9]+)", parts.query)
        if m:
            return f"magnet:?{m.group(1).casefold()}"
        return canonical.casefold()
    path = parts.path or "/"
    # A root URL with and without a slash identifies the same resource.  Query order
    # and fragments are retained because some supported extractors use both.
    return urlunsplit(
        SplitResult(
            parts.scheme.casefold(), parts.netloc.casefold(), path, parts.query, parts.fragment
        )
    )


def is_valid_media_url(url: str) -> bool:
    try:
        validate_media_url(url)
    except (DownloaderError, ValueError):
        return False
    return True


def _canonical_host(hostname: str) -> str:
    hostname = hostname.rstrip(".")
    try:
        return ipaddress.ip_address(hostname).compressed.casefold()
    except ValueError:
        labels = hostname.split(".")
        if any(not label for label in labels):
            return ""
        ascii_host = ".".join(label.encode("idna").decode("ascii") for label in labels)
        if len(ascii_host) > 253 or any(len(label) > 63 for label in ascii_host.split(".")):
            return ""
        return ascii_host.casefold()


def _strip_sentence_punctuation(candidate: str) -> str:
    candidate = candidate.rstrip(_ALWAYS_TRAILING)
    changed = True
    while candidate and changed:
        changed = False
        closing = candidate[-1]
        opening = _PAIRS.get(closing)
        if opening and candidate.count(closing) > candidate.count(opening):
            candidate = candidate[:-1]
            candidate = candidate.rstrip(_ALWAYS_TRAILING)
            changed = True
    return candidate


__all__ = [
    "deduplicate_urls",
    "expand_short_url",
    "extract_url_candidates",
    "is_magnet_or_torrent_url",
    "is_short_redirect_url",
    "is_valid_media_url",
    "normalize_url_for_dedup",
    "validate_media_url",
]
