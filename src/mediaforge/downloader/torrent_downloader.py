"""BitTorrent and Magnet URI downloader powered by aria2c.

Provides native P2P BitTorrent (`.torrent` and `magnet:?xt=urn:btih:...`) analysis
and downloading with DHT, peer tracking, real-time progress parsing, speed limits,
and cooperative cancellation.
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
import logging
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
from urllib.parse import parse_qs, unquote, urlsplit
from uuid import NAMESPACE_URL, uuid5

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
    FormatInfo,
    MediaMetadata,
    MediaType,
    ResultStatus,
    utc_now,
)
from .paths import sanitize_filename
from .progress import CancellationToken, ProgressCallback, ProgressEvent
from .urls import is_magnet_or_torrent_url

logger = logging.getLogger(__name__)

_SIZE_UNITS: dict[str, float] = {
    "b": 1.0,
    "k": 1024.0,
    "kb": 1000.0,
    "kib": 1024.0,
    "m": 1024.0**2,
    "mb": 1000.0**2,
    "mib": 1024.0**2,
    "g": 1024.0**3,
    "gb": 1000.0**3,
    "gib": 1024.0**3,
    "t": 1024.0**4,
    "tb": 1000.0**4,
    "tib": 1024.0**4,
}

_ARIA2_PROGRESS_RE = re.compile(
    r"\[#[0-9a-fA-F]+\s+"
    r"(?P<done>[0-9.]+[A-Za-z]+)/(?P<total>[0-9.]+[A-Za-z]+)"
    r"\((?P<pct>\d+)%\)"
    r"(?:.*?CN:(?P<cn>\d+))?"
    r"(?:.*?DL:(?P<dl>[0-9.]+[A-Za-z]+))?"
    r"(?:.*?ETA:(?P<eta>[0-9hms]+))?"
)

_ARIA2_COMPLETE_RE = re.compile(r"^Download complete:\s*(.+)$", re.IGNORECASE)


def is_torrent_candidate(url: str) -> bool:
    """Return True if the URL is a Magnet URI or a direct `.torrent` link."""
    return is_magnet_or_torrent_url(url)


def parse_magnet_info(url: str) -> tuple[str, str]:
    """Extract `(display_name, info_hash)` from a Magnet URI or `.torrent` URL."""
    candidate = (url or "").strip()
    if candidate.casefold().startswith("magnet:?"):
        parts = urlsplit(candidate)
        qs = parse_qs(parts.query)
        info_hash = ""
        for xt in qs.get("xt", []):
            m = re.search(r"urn:bt[im]h:([A-Za-z0-9]+)", xt, re.IGNORECASE)
            if m:
                info_hash = m.group(1).lower()
                break
        dn_list = qs.get("dn", [])
        raw_name = unquote(dn_list[0]).strip() if dn_list else ""
        display_name = sanitize_filename(
            raw_name or (f"torrent-{info_hash[:12]}" if info_hash else "magnet-download"),
            fallback="magnet-download",
        )
        return display_name, info_hash or uuid5(NAMESPACE_URL, candidate).hex[:16]

    try:
        parts = urlsplit(candidate)
        leaf = unquote((parts.path or "").rstrip("/").split("/")[-1])
        if leaf.casefold().endswith(".torrent"):
            leaf = leaf[:-8]
        display_name = sanitize_filename(leaf or "torrent-download", fallback="torrent-download")
    except Exception:
        display_name = "torrent-download"
    return display_name, uuid5(NAMESPACE_URL, candidate).hex[:16]


def find_aria2c_binary(configured_path: str | Path | None = None) -> str | None:
    """Locate the `aria2c` executable from options, bundled tools, or system PATH."""
    if configured_path:
        cand = Path(str(configured_path)).expanduser()
        if cand.is_file():
            return str(cand)
        resolved = shutil.which(str(configured_path))
        if resolved:
            return resolved

    candidates: list[Path] = []
    exe_dir = Path(sys.executable).resolve().parent
    candidates.extend(
        [
            exe_dir / "tools" / "aria2c.exe",
            exe_dir / "aria2c.exe",
            exe_dir / "_internal" / "tools" / "aria2c.exe",
            exe_dir / "_internal" / "aria2c.exe",
        ]
    )
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.extend(
            [
                Path(meipass) / "tools" / "aria2c.exe",
                Path(meipass) / "aria2c.exe",
            ]
        )

    repo_root = Path(__file__).resolve().parents[3]
    candidates.extend(
        [
            repo_root / "packaging" / "tools" / "aria2c.exe",
            repo_root / "tools" / "aria2c.exe",
        ]
    )
    for cand in candidates:
        if cand.is_file():
            return str(cand)

    return shutil.which("aria2c") or shutil.which("aria2c.exe")


def _parse_human_bytes(token: str | None) -> int | None:
    if not token:
        return None
    m = re.match(r"^([0-9.]+)\s*([A-Za-z]*)$", token.strip())
    if not m:
        return None
    try:
        val = float(m.group(1))
        unit = (m.group(2) or "b").casefold()
        mult = _SIZE_UNITS.get(unit, 1.0)
        return int(val * mult)
    except Exception:
        return None


def _parse_eta_seconds(token: str | None) -> float | None:
    if not token:
        return None
    total = 0
    found = False
    for amount, unit in re.findall(r"(\d+)([hms])", token.casefold()):
        found = True
        v = int(amount)
        if unit == "h":
            total += v * 3600
        elif unit == "m":
            total += v * 60
        elif unit == "s":
            total += v
    return float(total) if found else None


class TorrentAnalyzer:
    """Analyzer for BitTorrent `.torrent` files and `magnet:?` URIs."""

    def __init__(self, logger_instance: logging.Logger | None = None) -> None:
        self.logger = logger_instance or logger

    def analyze(
        self,
        url: str,
        *,
        options: AnalysisOptions | None = None,
        cancellation_token: CancellationToken | None = None,
        progress_callback: ProgressCallback | None = None,
    ) -> MediaMetadata:
        del options
        token = cancellation_token or CancellationToken()
        token.raise_if_cancelled()
        req_id = uuid5(NAMESPACE_URL, url)
        if progress_callback:
            progress_callback(
                ProgressEvent(
                    request_id=req_id,
                    stage=DownloadStage.ANALYZING,
                    percent=40.0,
                    message="Parsing BitTorrent / Magnet metadata…",
                )
            )
        title, info_hash = parse_magnet_info(url)
        formats = (
            FormatInfo(
                format_id="bittorrent",
                extension="torrent",
                description="BitTorrent P2P Transfer (aria2c)",
                protocol="bittorrent",
            ),
        )
        metadata = MediaMetadata(
            media_id=info_hash,
            source_url=url,
            title=title,
            extractor="bittorrent",
            media_type=MediaType.FILE,
            webpage_url=url if not url.casefold().startswith("magnet:") else None,
            formats=formats,
        )
        if progress_callback:
            progress_callback(
                ProgressEvent(
                    request_id=req_id,
                    stage=DownloadStage.FINALIZING,
                    percent=100.0,
                    message="BitTorrent metadata ready",
                )
            )
        return metadata


class TorrentDownloader:
    """BitTorrent & Magnet downloader executing `aria2c` with real-time telemetry."""

    def __init__(self, *, logger_instance: logging.Logger | None = None) -> None:
        self.logger = logger_instance or logger

    def download(
        self,
        request: DownloadRequest,
        *,
        progress_callback: ProgressCallback | None = None,
        cancellation_token: CancellationToken | None = None,
    ) -> DownloadResult:
        started_at = utc_now()
        token = cancellation_token or CancellationToken()

        def emit(event: ProgressEvent) -> None:
            if progress_callback:
                try:
                    progress_callback(event)
                except Exception:
                    pass

        if token.is_cancelled:
            return DownloadResult(
                request_id=request.request_id,
                source_url=request.url,
                status=ResultStatus.CANCELLED,
                started_at=started_at,
                finished_at=utc_now(),
                error=ErrorDetails(
                    category=ErrorCategory.CANCELLED,
                    message=token.reason or "Download was cancelled by user.",
                ),
            )

        aria2_bin = find_aria2c_binary(request.options.external_downloader)
        if not aria2_bin:
            err = ErrorDetails(
                category=ErrorCategory.DEPENDENCY_MISSING,
                message="aria2c is required for BitTorrent/Magnet downloads but was not found.",
                suggestion="Ensure aria2c.exe is installed or bundled in packaging/tools.",
            )
            emit(
                ProgressEvent(
                    request_id=request.request_id,
                    stage=DownloadStage.FAILED,
                    message=err.message,
                )
            )
            return DownloadResult(
                request_id=request.request_id,
                source_url=request.url,
                status=ResultStatus.FAILED,
                started_at=started_at,
                finished_at=utc_now(),
                error=err,
            )

        output_dir = Path(request.options.output_directory).expanduser()
        output_dir.mkdir(parents=True, exist_ok=True)
        existing_snapshot = set(output_dir.iterdir()) if output_dir.is_dir() else set()

        cmd: list[str] = [
            aria2_bin,
            f"--dir={output_dir}",
            "--seed-time=0",
            "--summary-interval=1",
            "--console-log-level=notice",
            "--allow-overwrite=true",
            "--bt-stop-timeout=60",
            "--enable-dht=true",
            "--bt-enable-lpd=true",
            "--enable-peer-exchange=true",
            "--continue=true",
        ]
        if request.options.rate_limit_bytes_per_second:
            cmd.append(
                f"--max-overall-download-limit={int(request.options.rate_limit_bytes_per_second)}"
            )
        if request.options.proxy_url:
            cmd.append(f"--all-proxy={request.options.proxy_url}")
        cmd.extend(["--", request.url])

        emit(
            ProgressEvent(
                request_id=request.request_id,
                stage=DownloadStage.DOWNLOADING,
                percent=0.0,
                message="Connecting to BitTorrent peers & DHT…",
                connection_count=1,
                transfer_engine="aria2c (BitTorrent)",
                transfer_protocol="BitTorrent/DHT",
            )
        )

        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        completed_paths: list[Path] = []
        last_bytes = 0

        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=creationflags,
            )
            stop_watcher = threading.Event()

            def _watch_cancel() -> None:
                while not stop_watcher.wait(0.25):
                    if token.is_cancelled:
                        with suppress(Exception):
                            proc.terminate()
                        break

            watcher = threading.Thread(
                target=_watch_cancel, name="mediaforge-torrent-cancel", daemon=True
            )
            watcher.start()
            try:
                assert proc.stdout is not None
                for raw_line in proc.stdout:
                    if token.is_cancelled:
                        proc.terminate()
                        raise DownloadCancelled(token.reason or "Cancelled by user")
                    line = raw_line.strip()
                    if not line:
                        continue

                    m_comp = _ARIA2_COMPLETE_RE.match(line)
                    if m_comp:
                        cand_path = Path(m_comp.group(1).strip())
                        if cand_path.exists() and cand_path.suffix.casefold() != ".torrent":
                            completed_paths.append(cand_path)
                        continue

                    m_prog = _ARIA2_PROGRESS_RE.search(line)
                    if m_prog:
                        done_b = _parse_human_bytes(m_prog.group("done")) or last_bytes
                        total_b = _parse_human_bytes(m_prog.group("total"))
                        pct = float(m_prog.group("pct") or 0.0)
                        peers = int(m_prog.group("cn") or 1)
                        speed_b = _parse_human_bytes(m_prog.group("dl"))
                        eta_s = _parse_eta_seconds(m_prog.group("eta"))
                        last_bytes = max(last_bytes, done_b)
                        emit(
                            ProgressEvent(
                                request_id=request.request_id,
                                stage=DownloadStage.DOWNLOADING,
                                downloaded_bytes=done_b,
                                total_bytes=total_b,
                                speed_bytes_per_second=float(speed_b) if speed_b else None,
                                eta_seconds=eta_s,
                                percent=min(100.0, pct),
                                connection_count=max(1, peers),
                                transfer_engine="aria2c (BitTorrent)",
                                transfer_protocol="BitTorrent/DHT",
                            )
                        )
                return_code = proc.wait(timeout=10)
            finally:
                stop_watcher.set()
                if proc.poll() is None:
                    proc.kill()

            token.raise_if_cancelled()

            if return_code != 0 and not completed_paths:
                raise DownloaderError(
                    ErrorCategory.NETWORK_ERROR,
                    f"BitTorrent transfer exited with status code {return_code}.",
                )

            if not completed_paths:
                current_items = set(output_dir.iterdir()) if output_dir.is_dir() else set()
                new_items = [
                    p
                    for p in (current_items - existing_snapshot)
                    if p.suffix.casefold() not in {".aria2", ".torrent"}
                ]
                completed_paths.extend(sorted(new_items, key=str))

            total_downloaded = 0
            for p in completed_paths:
                if p.is_file():
                    total_downloaded += p.stat().st_size
                elif p.is_dir():
                    total_downloaded += sum(
                        f.stat().st_size for f in p.rglob("*") if f.is_file()
                    )
            if total_downloaded == 0:
                total_downloaded = last_bytes

            title, info_hash = parse_magnet_info(request.url)
            metadata = MediaMetadata(
                media_id=info_hash,
                source_url=request.url,
                title=request.display_title or title,
                extractor="bittorrent",
                media_type=MediaType.FILE,
            )

            emit(
                ProgressEvent(
                    request_id=request.request_id,
                    stage=DownloadStage.COMPLETED,
                    percent=100.0,
                    downloaded_bytes=total_downloaded,
                    total_bytes=total_downloaded,
                    message="BitTorrent download complete",
                    filename=completed_paths[0] if completed_paths else None,
                    transfer_engine="aria2c (BitTorrent)",
                    transfer_protocol="BitTorrent/DHT",
                )
            )
            return DownloadResult(
                request_id=request.request_id,
                source_url=request.url,
                status=ResultStatus.COMPLETED,
                started_at=started_at,
                finished_at=utc_now(),
                output_files=tuple(completed_paths),
                metadata=metadata,
                bytes_downloaded=total_downloaded,
            )
        except DownloadCancelled as exc:
            return DownloadResult(
                request_id=request.request_id,
                source_url=request.url,
                status=ResultStatus.CANCELLED,
                started_at=started_at,
                finished_at=utc_now(),
                error=exc.details,
            )
        except Exception as exc:
            details = categorize_exception(exc)
            emit(
                ProgressEvent(
                    request_id=request.request_id,
                    stage=DownloadStage.FAILED,
                    message=details.message,
                )
            )
            return DownloadResult(
                request_id=request.request_id,
                source_url=request.url,
                status=ResultStatus.FAILED,
                started_at=started_at,
                finished_at=utc_now(),
                error=details,
            )

    async def download_async(
        self,
        request: DownloadRequest,
        *,
        progress_callback: ProgressCallback | None = None,
        cancellation_token: CancellationToken | None = None,
    ) -> DownloadResult:
        return await asyncio.to_thread(
            self.download,
            request,
            progress_callback=progress_callback,
            cancellation_token=cancellation_token,
        )


__all__ = [
    "TorrentAnalyzer",
    "TorrentDownloader",
    "find_aria2c_binary",
    "is_torrent_candidate",
    "parse_magnet_info",
]
