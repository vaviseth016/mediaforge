"""KissKH drama and episode stream resolver for MediaForge Downloader.

Supports kisskh.co, kisskh.do, kisskh.is, kisskh.me, kisskh.nl, and related mirrors.
Provides:
  - Series metadata parsing (drama title, poster, episodes list)
  - Ultra-fast token signing (via bundled JS signer or Playwright fallback)
  - Direct HLS .m3u8 stream resolution and subtitle discovery
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from urllib.parse import parse_qs, urlparse
import urllib.request

from .errors import DownloaderError, ErrorCategory
from .models import (
    MediaEntry,
    MediaMetadata,
    MediaType,
    ThumbnailInfo,
)

logger = logging.getLogger(__name__)

# Supported KissKH domains
KISSKH_DOMAIN_PATTERN = re.compile(
    r"^https?://(?:www\.)?kisskh\.(?:co|do|is|me|nl|ws|tv|com)/?",
    re.IGNORECASE,
)


def _signer_js_path() -> Path:
    candidates = [
        (Path(sys._MEIPASS) / "mediaforge" / "resources" / "kisskh_signer.js")
        if hasattr(sys, "_MEIPASS")
        else None,
        Path(sys.executable).resolve().parent / "_internal" / "mediaforge" / "resources" / "kisskh_signer.js",
        Path(__file__).resolve().parent.parent / "resources" / "kisskh_signer.js",
    ]
    for candidate in candidates:
        if candidate is not None and candidate.is_file():
            return candidate
    return Path(__file__).resolve().parent.parent / "resources" / "kisskh_signer.js"


def _find_node() -> str | None:
    if resolved := shutil.which("node"):
        return resolved
    exe_dir = Path(sys.executable).resolve().parent
    candidates: list[Path] = [
        exe_dir / "tools" / "node.exe",
        exe_dir / "node.exe",
        exe_dir / "_internal" / "tools" / "node.exe",
        exe_dir / "_internal" / "node.exe",
    ]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.extend([Path(meipass) / "tools" / "node.exe", Path(meipass) / "node.exe"])
    if not getattr(sys, "frozen", False):
        candidates.append(
            Path(__file__).resolve().parent.parent.parent.parent / "packaging" / "tools" / "node.exe"
        )
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate.resolve())
    return None


_SIGNER_JS_PATH = _signer_js_path()


def is_kisskh_url(url: str) -> bool:
    """Return True if URL belongs to any KissKH mirror domain."""
    return bool(KISSKH_DOMAIN_PATTERN.match(url.strip()))


def parse_kisskh_url(url: str) -> tuple[str, int | None, int | None, str | None, int | None]:
    """Parse a KissKH URL into (domain, drama_id, episode_id, title_slug, episode_number).

    Examples:
        https://kisskh.do/Drama/Against-The-Current?id=10903
        -> ('kisskh.do', 10903, None, 'Against-The-Current', None)

        https://kisskh.co/Drama/Against-The-Current/Episode-1?id=10903&ep=223821
        -> ('kisskh.co', 10903, 223821, 'Against-The-Current', 1)
    """
    parsed = urlparse(url)
    domain = parsed.netloc.lower().removeprefix("www.")
    query = parse_qs(parsed.query)

    drama_id = None
    if "id" in query and query["id"][0].isdigit():
        drama_id = int(query["id"][0])

    episode_id = None
    if "ep" in query and query["ep"][0].isdigit():
        episode_id = int(query["ep"][0])

    # Extract title slug from path: /Drama/<slug>/...
    slug = None
    parts = [p for p in parsed.path.split("/") if p]
    if len(parts) >= 2 and parts[0].casefold() == "drama":
        slug = parts[1]

    ep_num = None
    m = re.search(r"Episode-(\d+)", parsed.path, re.IGNORECASE)
    if m:
        ep_num = int(m.group(1))

    return domain, drama_id, episode_id, slug, ep_num


class KissKHResolver:
    """Resolves KissKH drama series and individual episode streams."""

    @staticmethod
    def _make_api_request(url: str, referer: str = "https://kisskh.co/") -> dict:
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
            "Referer": referer,
            "Accept": "application/json, text/plain, */*",
        }
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read().decode("utf-8"))

    @classmethod
    def get_drama_metadata(
        cls,
        drama_id: int,
        domain: str = "kisskh.co",
        original_url: str = "",
    ) -> MediaMetadata:
        """Fetch drama details from KissKH API and return a MediaMetadata collection."""
        api_url = f"https://{domain}/api/DramaList/Drama/{drama_id}?isq=false"
        try:
            data = cls._make_api_request(api_url, referer=f"https://{domain}/")
        except Exception as exc:
            raise DownloaderError(
                ErrorCategory.EXTRACTOR_ERROR,
                f"Failed to fetch drama information from KissKH ({domain}): {exc}",
            ) from exc

        title = str(data.get("title") or "KissKH Drama").strip()
        description = str(data.get("description") or "").strip()
        thumbnail_url = data.get("thumbnail")
        raw_episodes = data.get("episodes") or []

        # Sort episodes ascending by episode number
        def ep_key(item: dict) -> float:
            try:
                return float(item.get("number", 0))
            except (ValueError, TypeError):
                return 0.0

        sorted_episodes = sorted(raw_episodes, key=ep_key)
        slug = title.replace(" ", "-")

        entries: list[MediaEntry] = []
        for i, ep in enumerate(sorted_episodes, 1):
            ep_id = ep.get("id")
            ep_num = ep.get("number", i)
            # Standard episode display title
            ep_title = f"{title} - Episode {int(ep_num) if ep_num == int(ep_num) else ep_num}"
            ep_url = (
                f"https://{domain}/Drama/{slug}/Episode-{int(ep_num)}"
                f"?id={drama_id}&ep={ep_id}&page=0&pageSize=100"
            )
            entries.append(
                MediaEntry(
                    media_id=str(ep_id),
                    title=ep_title,
                    url=ep_url,
                    index=i,
                    media_type=MediaType.VIDEO,
                )
            )

        thumbnails = (
            (ThumbnailInfo(url=thumbnail_url, identifier="poster"),)
            if thumbnail_url
            else ()
        )

        return MediaMetadata(
            media_id=f"kisskh-{drama_id}",
            source_url=original_url or f"https://{domain}/Drama/{slug}?id={drama_id}",
            title=title,
            extractor="kisskh",
            media_type=MediaType.PLAYLIST,
            webpage_url=original_url or f"https://{domain}/Drama/{slug}?id={drama_id}",
            description=description,
            thumbnails=thumbnails,
            entries=tuple(entries),
            playlist_count=len(entries),
        )

    @classmethod
    def generate_kkeys(
        cls,
        episode_id: int,
        drama_id: int = 0,
        episode_num: int = 1,
        drama_title: str = "",
        domain: str = "kisskh.co",
    ) -> dict[str, str]:
        """Generate kkey tokens for stream and subtitle endpoints.

        1. Checks environment variables (KISSKH_STREAM_KEY, KISSKH_SUB_KEY).
        2. Fast path: Runs bundled Node.js signer script (~30ms).
        3. Fallback: Uses Playwright with local Chrome/Edge if Node is not available.
        """
        env_stream = os.getenv("KISSKH_STREAM_KEY")
        env_sub = os.getenv("KISSKH_SUB_KEY")
        if env_stream and env_sub:
            return {"streamKey": env_stream, "subKey": env_sub}

        # Fast path: Node.js signer
        node_bin = _find_node()
        if node_bin and _SIGNER_JS_PATH.exists():
            try:
                proc = subprocess.run(
                    [node_bin, str(_SIGNER_JS_PATH), str(episode_id)],
                    capture_output=True,
                    text=True,
                    timeout=5,
                    check=True,
                    creationflags=int(getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)) if os.name == "nt" else 0,
                )
                output = proc.stdout.strip()
                keys = json.loads(output)
                if "streamKey" in keys:
                    return keys
            except Exception as exc:
                logger.debug("Node signer failed: %s; trying Playwright fallback", exc)

        # Fallback: Playwright
        try:
            from playwright.sync_api import sync_playwright

            title_slug = drama_title.replace(" ", "-") if drama_title else "Drama"
            ep_url = (
                f"https://{domain}/Drama/{title_slug}/Episode-{episode_num}"
                f"?id={drama_id}&ep={episode_id}&page=0&pageSize=100"
            )
            captured: dict[str, str] = {}
            with sync_playwright() as p:
                # Prefer system Chrome or Edge for fast startup without downloading Chromium
                browser = None
                for channel in ("chrome", "msedge", None):
                    try:
                        kwargs = {"headless": True}
                        if channel:
                            kwargs["channel"] = channel
                        browser = p.chromium.launch(**kwargs)
                        break
                    except Exception:
                        continue
                if browser is None:
                    raise DownloaderError(
                        ErrorCategory.DEPENDENCY_MISSING,
                        "No supported browser available for Playwright fallback.",
                    )

                page = browser.new_page()

                def on_req(req):
                    url = req.url
                    if "/api/DramaList/Episode/" in url and "kkey=" in url:
                        q = parse_qs(urlparse(url).query)
                        if "kkey" in q:
                            captured["streamKey"] = q["kkey"][0]
                    elif "/api/Sub/" in url and "kkey=" in url:
                        q = parse_qs(urlparse(url).query)
                        if "kkey" in q:
                            captured["subKey"] = q["kkey"][0]

                page.on("request", on_req)
                page.goto(ep_url, wait_until="networkidle", timeout=20000)
                browser.close()

            if "streamKey" in captured:
                return captured
        except Exception as exc:
            logger.warning("Playwright fallback key generation failed: %s", exc)

        raise DownloaderError(
            ErrorCategory.EXTRACTOR_ERROR,
            f"Could not generate KissKH security token for episode {episode_id}.",
        )

    @classmethod
    def resolve_episode(
        cls,
        episode_id: int,
        drama_id: int | None = None,
        drama_title: str = "",
        episode_num: float = 1.0,
        domain: str = "kisskh.co",
    ) -> tuple[str, list[dict[str, str]]]:
        """Resolve an episode's HLS .m3u8 stream URL and available subtitles.

        Returns (video_m3u8_url, subtitles_list).
        """
        keys = cls.generate_kkeys(
            episode_id=episode_id,
            drama_id=drama_id or 0,
            episode_num=int(episode_num),
            drama_title=drama_title,
            domain=domain,
        )
        stream_key = keys["streamKey"]
        sub_key = keys.get("subKey", "")

        api_url = (
            f"https://{domain}/api/DramaList/Episode/{episode_id}.png"
            f"?err=false&ts=null&time=null&kkey={stream_key}"
        )
        data = cls._make_api_request(api_url, referer=f"https://{domain}/")
        video_url = data.get("Video")
        if not video_url:
            raise DownloaderError(
                ErrorCategory.EXTRACTOR_ERROR,
                f"KissKH did not return a valid video stream for episode {episode_id}.",
            )

        # Retrieve subtitles if available
        subtitles: list[dict[str, str]] = []
        if sub_key:
            try:
                sub_api = f"https://{domain}/api/Sub/{episode_id}?kkey={sub_key}"
                sub_data = cls._make_api_request(sub_api, referer=f"https://{domain}/")
                if isinstance(sub_data, list):
                    for sub in sub_data:
                        src = sub.get("src")
                        if src:
                            subtitles.append(
                                {
                                    "url": src,
                                    "lang": sub.get("land", "en"),
                                    "label": sub.get("label", "English"),
                                }
                            )
            except Exception as exc:
                logger.debug("Subtitle retrieval failed: %s", exc)

        return video_url, subtitles
