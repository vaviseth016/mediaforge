"""FlickReels drama and episode stream resolver for MediaForge Downloader.

Supports flickreels.net and related CDN domains (farsunpteltd.net).
Provides:
  - Series metadata parsing (drama title, cover poster, full chapter/episode list)
  - MD5 signature generation using the platform's API salt
  - HLS stream resolution (.m3u8) for individual episodes
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
import re
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
import urllib.request

from .errors import DownloaderError, ErrorCategory
from .models import (
    FormatInfo,
    MediaEntry,
    MediaMetadata,
    MediaType,
    ThumbnailInfo,
)
from .site_headers import CHROME_USER_AGENT

logger = logging.getLogger(__name__)

# FlickReels API MD5 signing salt
FLICKREELS_SALT = "nW8GqjbdSYRI"

# Supported FlickReels domains
FLICKREELS_DOMAIN_PATTERN = re.compile(
    r"^https?://(?:www\.)?(?:flickreels\.net|farsunpteltd\.net)/?",
    re.IGNORECASE,
)

# Regex to parse FlickReels playlist and episode paths:
# /playlist/{slug}/{playlet_id}/episode-{chapter_num}
# /playlist/{slug}/{playlet_id}
# /playlist/{playlet_id}/episode-{chapter_num}
# /playlist/{playlet_id}
_URL_REGEX = re.compile(
    r"^/playlist(?:/(?P<slug>[^/]+))?/(?P<playlet_id>\d+)(?:/episode-(?P<ep_num>\d+))?",
    re.IGNORECASE,
)


def is_flickreels_url(url: str) -> bool:
    """Return True if URL belongs to FlickReels or its official mirrors."""
    clean = url.strip()
    return bool(FLICKREELS_DOMAIN_PATTERN.match(clean))


def parse_flickreels_url(url: str) -> tuple[str, str | None, int | None, str | None]:
    """Parse a FlickReels URL into (domain, playlet_id, episode_num, slug).

    Examples:
        https://www.flickreels.net/playlist/mancinis-forbidden-bride/2863
        -> ('flickreels.net', '2863', None, 'mancinis-forbidden-bride')

        https://www.flickreels.net/playlist/mancinis-forbidden-bride/2863/episode-1
        -> ('flickreels.net', '2863', 1, 'mancinis-forbidden-bride')

        https://www.flickreels.net/playlist/2863/episode-5
        -> ('flickreels.net', '2863', 5, None)
    """
    parsed = urlparse(url)
    domain = parsed.netloc.lower().removeprefix("www.")
    path = parsed.path

    match = _URL_REGEX.match(path)
    if not match:
        # Fallback search if path is structured slightly differently
        playlet_m = re.search(r"/(?:playlist|playlet)/(\d+)", path, re.IGNORECASE)
        playlet_id = playlet_m.group(1) if playlet_m else None
        ep_m = re.search(r"episode-(\d+)", path, re.IGNORECASE)
        ep_num = int(ep_m.group(1)) if ep_m else None
        return domain, playlet_id, ep_num, None

    playlet_id = match.group("playlet_id")
    slug = match.group("slug")
    # If slug is digits and playlet_id is None, fix up
    if slug and slug.isdigit() and not playlet_id:
        playlet_id = slug
        slug = None

    ep_num_str = match.group("ep_num")
    ep_num = int(ep_num_str) if ep_num_str else None

    return domain, playlet_id, ep_num, slug


@dataclass(frozen=True, slots=True)
class FlickReelsEpisodeInfo:
    """Details for a single episode in a FlickReels playlet."""

    chapter_id: str
    chapter_num: int
    chapter_title: str
    is_lock: bool
    cover_url: str | None = None
    duration_seconds: int = 0
    introduce: str = ""


class FlickreelsResolver:
    """Resolves FlickReels drama series playlists and individual episode streams."""

    API_HOST: str = "https://apiweb.flickreels.net"

    @classmethod
    def generate_signature(cls, data: dict[str, Any]) -> str:
        """Calculate the required MD5 signature for FlickReels API requests."""
        sorted_dict = {k: data[k] for k in sorted(data.keys()) if data[k] is not None}
        qs = "&".join(f"{k}={v}" for k, v in sorted_dict.items()) + f"&signSalt={FLICKREELS_SALT}"
        return hashlib.md5(qs.encode("utf-8")).hexdigest().lower()

    @classmethod
    def _make_api_request(
        cls,
        endpoint: str,
        data: dict[str, Any],
        cookies: str | None = None,
        referer: str = "https://www.flickreels.net/",
    ) -> dict[str, Any]:
        """Make an authenticated/signed POST request to apiweb.flickreels.net."""
        signature = cls.generate_signature(data)
        url = f"{cls.API_HOST}{endpoint}"
        headers = {
            "User-Agent": CHROME_USER_AGENT,
            "Content-Type": "application/json",
            "Referer": referer,
            "Origin": "https://www.flickreels.net",
            "Accept": "application/json",
            "sign": signature,
            "Web-System": "pc",
        }
        if cookies:
            headers["Cookie"] = cookies

        body = json.dumps(data).encode("utf-8")
        req = urllib.request.Request(url, data=body, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                result = json.loads(resp.read().decode("utf-8"))
                if not isinstance(result, dict):
                    raise DownloaderError(
                        ErrorCategory.EXTRACTOR_ERROR,
                        message=f"Unexpected response from FlickReels ({endpoint})",
                    )
                return result
        except HTTPError as exc:
            raise DownloaderError(
                ErrorCategory.NETWORK_ERROR,
                message=f"FlickReels API HTTP {exc.code} for {endpoint}: {exc.reason}",
            ) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise DownloaderError(
                ErrorCategory.NETWORK_ERROR,
                message=f"FlickReels network failure ({endpoint}): {exc}",
            ) from exc

    @classmethod
    def get_series_metadata(
        cls,
        playlet_id: str | int,
        original_url: str = "",
        domain: str = "flickreels.net",
    ) -> MediaMetadata:
        """Fetch series details from FlickReels API and return a MediaMetadata collection."""
        res = cls._make_api_request(
            "/web/playlet/chapterList",
            {"playlet_id": str(playlet_id)},
            referer=original_url or f"https://www.{domain}/playlist/{playlet_id}",
        )
        data = res.get("data")
        if not isinstance(data, dict):
            msg = res.get("msg") or "Invalid response"
            raise DownloaderError(
                ErrorCategory.EXTRACTOR_ERROR,
                message=f"Failed to fetch FlickReels series {playlet_id}: {msg}",
            )

        title = str(data.get("title") or f"FlickReels Drama {playlet_id}").strip()
        description = str(data.get("introduce") or "").strip()
        cover_url = data.get("cover")
        raw_list = data.get("list") or []

        # Derive title slug
        slug = re.sub(r"[^\w\-]+", "-", title.lower()).strip("-")

        entries: list[MediaEntry] = []
        for i, item in enumerate(raw_list, start=1):
            if not isinstance(item, dict):
                continue
            chap_num = int(item.get("chapter_num") or i)
            chap_id = str(item.get("chapter_id") or "")
            chap_title = str(item.get("chapter_title") or f"{title} - Episode {chap_num}").strip()

            ep_url = f"https://www.{domain}/playlist/{slug}/{playlet_id}/episode-{chap_num}"
            entries.append(
                MediaEntry(
                    media_id=chap_id or f"{playlet_id}_{chap_num}",
                    title=chap_title,
                    url=ep_url,
                    index=chap_num,
                    media_type=MediaType.VIDEO,
                )
            )

        thumbnails = (
            (ThumbnailInfo(url=cover_url, identifier="poster"),)
            if cover_url
            else ()
        )

        webpage_url = original_url or f"https://www.{domain}/playlist/{slug}/{playlet_id}"

        return MediaMetadata(
            media_id=f"flickreels-{playlet_id}",
            source_url=original_url or webpage_url,
            title=title,
            extractor="flickreels",
            media_type=MediaType.PLAYLIST,
            webpage_url=webpage_url,
            description=description,
            thumbnails=thumbnails,
            entries=tuple(entries),
            playlist_count=len(entries),
        )

    @classmethod
    def resolve_episode(
        cls,
        playlet_id: str | int,
        episode_num_or_id: int | str,
        cookies: str | None = None,
    ) -> tuple[str, dict[str, Any]]:
        """Resolve a specific episode's direct HLS stream (.m3u8).

        Returns (hls_url, extra_data).
        """
        candidate_str = str(episode_num_or_id)
        chapter_id: str | None = None
        chapter_title: str = ""
        chapter_cover: str | None = None
        duration: int = 0

        # In FlickReels, chapter IDs are unique 4+ digit numeric strings (e.g. 201756),
        # while episode numbers are 1, 2, ... 100. If >= 1000, treat directly as chapter_id.
        if candidate_str.isdigit() and int(candidate_str) >= 1000:
            chapter_id = candidate_str
        else:
            # Query chapterList to find chapter_id matching the episode number
            chap_target = int(candidate_str) if candidate_str.isdigit() else 1
            res = cls._make_api_request(
                "/web/playlet/chapterList",
                {"playlet_id": str(playlet_id)},
            )
            data = res.get("data") or {}
            for item in data.get("list") or []:
                if int(item.get("chapter_num", -1)) == chap_target:
                    chapter_id = str(item.get("chapter_id"))
                    chapter_title = str(item.get("chapter_title") or "")
                    chapter_cover = item.get("chapter_cover")
                    duration = int(item.get("duration") or 0)
                    break

        if not chapter_id:
            raise DownloaderError(
                ErrorCategory.EXTRACTOR_ERROR,
                message=f"Could not locate chapter_id for FlickReels playlet {playlet_id}, episode {episode_num_or_id}",
            )

        # Call /web/playlet/play
        play_res = cls._make_api_request(
            "/web/playlet/play",
            {
                "playlet_id": str(playlet_id),
                "chapter_id": str(chapter_id),
                "guid": "pc-client-guid",
                "os": 3,
            },
            cookies=cookies,
        )

        play_data = play_res.get("data")
        if not isinstance(play_data, dict):
            raise DownloaderError(
                ErrorCategory.EXTRACTOR_ERROR,
                message=f"FlickReels play API returned no data: {play_res.get('msg')}",
            )

        hls_url = play_data.get("hls_url")
        if not hls_url:
            is_pay = play_data.get("is_pay_chapter") or play_data.get("is_need_pay")
            if is_pay == 1:
                raise DownloaderError(
                    ErrorCategory.EXTRACTOR_ERROR,
                    message=f"FlickReels episode {episode_num_or_id} is a paid/locked episode. "
                    "Log into your FlickReels account in your browser to import active cookies into MediaForge.",
                )
            raise DownloaderError(
                ErrorCategory.EXTRACTOR_ERROR,
                message=f"No HLS stream available for FlickReels episode {episode_num_or_id}",
            )

        extra = {
            "chapter_id": chapter_id,
            "chapter_title": play_data.get("chapter_title") or chapter_title,
            "duration": play_data.get("total_duration") or duration,
            "chapter_cover": play_data.get("chapter_cover") or chapter_cover,
        }
        return str(hls_url), extra

    @classmethod
    def get_episode_metadata(
        cls,
        playlet_id: str | int,
        episode_num: int,
        original_url: str = "",
        cookies: str | None = None,
        slug: str | None = None,
    ) -> MediaMetadata:
        """Resolve an individual episode into complete MediaMetadata for download/analysis."""
        hls_url, extra = cls.resolve_episode(playlet_id, episode_num, cookies=cookies)
        chapter_title = extra.get("chapter_title") or f"Episode {episode_num}"
        cover = extra.get("chapter_cover")
        duration = float(extra.get("duration") or 0.0)

        formats = (
            FormatInfo(
                format_id="hls-auto",
                extension="mp4",
                description="HLS Stream (Auto Quality)",
                video_codec="h264",
                audio_codec="aac",
            ),
        )

        thumbnails = (
            (ThumbnailInfo(url=cover, identifier="episode_cover"),)
            if cover
            else ()
        )

        return MediaMetadata(
            media_id=f"flickreels-{playlet_id}-{episode_num}",
            source_url=hls_url,
            title=chapter_title,
            extractor="flickreels",
            media_type=MediaType.VIDEO,
            webpage_url=original_url or f"https://www.flickreels.net/playlist/{slug or 'series'}/{playlet_id}/episode-{episode_num}",
            duration_seconds=duration if duration > 0 else None,
            thumbnails=thumbnails,
            formats=formats,
        )


__all__ = [
    "FLICKREELS_DOMAIN_PATTERN",
    "FLICKREELS_SALT",
    "FlickReelsEpisodeInfo",
    "FlickreelsResolver",
    "is_flickreels_url",
    "parse_flickreels_url",
]
