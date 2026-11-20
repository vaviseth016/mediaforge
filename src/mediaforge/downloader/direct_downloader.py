"""IDM-style high-performance multi-connection generic file downloader.

Enables MediaForge Downloader to download any arbitrary file (ISO, PDF, ZIP, RAR,
7Z, EXE, MSI, APK, DMG, TAR, GZ, BIN, etc.) with multi-segmented HTTP Range
connections, dynamic speed and ETA calculation, cooperative cancellation, and
cookie/header pass-through.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import http.cookiejar
import json
import logging
import os
from pathlib import Path
import re
import threading
import time
from typing import Any
from urllib.error import HTTPError
from urllib.parse import parse_qs, unquote, urlsplit
import urllib.request

from .content_types import (
    GENERIC_FILE_EXTENSIONS,
    ContentTypeProbeResult,
    extension_for_content_type,
    is_generic_file,
    probe_url_content_type,
)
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
    OverwritePolicy,
    ResultStatus,
    utc_now,
)
from .paths import sanitize_filename, unique_path
from .progress import CancellationToken, ProgressCallback, ProgressEvent
from .site_headers import CHROME_USER_AGENT, get_site_headers, rotate_user_agent

logger = logging.getLogger(__name__)


class _RangeNotSupportedError(Exception):
    """Raised when a server ignores HTTP Range and returns 200 OK instead of 206."""

# Buffer size per read operation in bytes (64 KB)
CHUNK_BUFFER_SIZE = 64 * 1024

# Minimum file size to activate multi-segmented range chunking (256 KB)
MIN_MULTI_CONNECTION_SIZE = 256 * 1024

# Maximum concurrent connections per file
MAX_CONCURRENT_SEGMENTS = 16


def is_direct_file_candidate(url: str, content_type: str = "") -> bool:
    """Return True if the URL or Content-Type points to a generic non-media file."""
    if not url:
        return False

    if content_type and is_generic_file(content_type, url):
        return True

    # Check URL path
    try:
        path = urlsplit(url).path.lower()
        ext = path.rsplit(".", 1)[-1] if "." in path else ""
        if ext in GENERIC_FILE_EXTENSIONS:
            return True

        # Check query parameters (e.g. ?file=archive.zip or &filename=ubuntu.iso)
        query = urlsplit(url).query.lower()
        if query:
            qs = parse_qs(query)
            for vals in qs.values():
                for v in vals:
                    v_ext = v.rsplit(".", 1)[-1] if "." in v else ""
                    if v_ext in GENERIC_FILE_EXTENSIONS:
                        return True
    except Exception:
        pass

    return False


def parse_content_disposition(header_value: str) -> str | None:
    """Extract filename from Content-Disposition header conforming to RFC 6266 / RFC 5987."""
    if not header_value:
        return None

    # Try RFC 5987 filename*=UTF-8''filename.ext
    m_rfc = re.search(r"filename\*\s*=\s*([^;'\"]+)''([^;]+)", header_value, re.IGNORECASE)
    if m_rfc:
        try:
            encoding = m_rfc.group(1).strip()
            raw_val = m_rfc.group(2).strip()
            return unquote(raw_val, encoding=encoding or "utf-8")
        except Exception:
            pass

    # Standard filename="name.ext" or filename=name.ext
    m_std = re.search(r'filename\s*=\s*(?:"([^"]+)"|([^;\s]+))', header_value, re.IGNORECASE)
    if m_std:
        val = m_std.group(1) or m_std.group(2)
        if val:
            return unquote(val.strip().strip('"\''))

    return None


class DirectFileAnalyzer:
    """Lightweight analyzer for arbitrary binary, document, and archive files."""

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
        token = cancellation_token or CancellationToken()
        token.raise_if_cancelled()

        if progress_callback:
            progress_callback(
                ProgressEvent(
                    request_id=utc_now().microsecond,  # dummy id
                    stage=DownloadStage.ANALYZING,
                    message="Inspecting remote file headers…",
                )
            )

        probe = probe_url_content_type(
            url,
            timeout_seconds=options.socket_timeout_seconds if options else 10.0,
        )
        return self.metadata_from_probe(probe, url)

    @classmethod
    def metadata_from_probe(
        cls,
        probe: ContentTypeProbeResult,
        url: str,
        display_title: str | None = None,
    ) -> MediaMetadata:
        """Construct MediaMetadata from a probed generic file response."""
        resp_headers = probe.headers or {}
        cd = resp_headers.get("content-disposition", "") or resp_headers.get("Content-Disposition", "")
        extracted_name = parse_content_disposition(cd)

        ext = probe.extension
        if not ext:
            try:
                path = urlsplit(url).path
                if "." in path:
                    ext = path.rsplit(".", 1)[-1].lower()
            except Exception:
                pass
        ext = ext or "bin"

        if display_title:
            title = display_title.strip()
        elif extracted_name:
            p = Path(extracted_name)
            title = p.stem if p.suffix else extracted_name
        else:
            try:
                path = urlsplit(url).path.strip("/")
                title = path.split("/")[-1] if path else "download"
                if "." in title:
                    title = title.rsplit(".", 1)[0]
            except Exception:
                title = "download"

        title = sanitize_filename(title, fallback="download")
        total_size = probe.content_length

        formats = (
            FormatInfo(
                format_id="direct",
                extension=ext,
                filesize=total_size,
                description=f"Direct Download ({ext.upper()})",
            ),
        )

        return MediaMetadata(
            media_id=url,
            source_url=url,
            title=title,
            extractor="direct_file",
            webpage_url=url,
            media_type=MediaType.FILE,
            formats=formats,
        )


class DirectFileDownloader:
    """High-performance multi-connection HTTP Range file downloader (IDM-style).

    Features:
      * Parallel multi-chunk Range download (up to 16 concurrent socket connections)
      * Automatic range capability probing and single-connection fallback
      * Dynamic realtime speed and ETA calculations
      * Cooperative cancellation with clean socket unwinding
      * Pre-allocated file write with thread-safe offset seeking
      * Full cookie jar, browser cookie, and custom headers pass-through
    """

    def __init__(
        self,
        *,
        logger_instance: logging.Logger | None = None,
    ) -> None:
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

        part_path: Path | None = None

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

        emit(
            ProgressEvent(
                request_id=request.request_id,
                stage=DownloadStage.ANALYZING,
                message="Connecting to file host…",
            )
        )

        # Build request headers
        headers: dict[str, str] = {
            "User-Agent": CHROME_USER_AGENT,
            "Accept": "*/*",
            "Accept-Encoding": "identity",
        }
        site_hdrs = get_site_headers(request.url)
        headers.update(site_hdrs)

        # Cookie handling
        cookie_jar: http.cookiejar.CookieJar | None = None
        if request.options.cookies and request.options.cookies.file_path:
            cookie_path = Path(request.options.cookies.file_path)
            if cookie_path.exists():
                try:
                    cj = http.cookiejar.MozillaCookieJar(str(cookie_path))
                    cj.load(ignore_discard=True, ignore_expires=True)
                    cookie_jar = cj
                except Exception as exc:
                    self.logger.warning("Failed to load cookie file %s: %s", cookie_path, exc)

        opener = urllib.request.build_opener()
        if cookie_jar:
            opener.add_handler(urllib.request.HTTPCookieProcessor(cookie_jar))

        # 1. Probe remote file headers
        probe_req = urllib.request.Request(request.url, headers=headers, method="HEAD")
        resp_headers: dict[str, str] = {}
        status_code = 0
        total_size: int | None = None
        content_disposition = ""
        accepts_ranges = False

        final_url = request.url
        try:
            with opener.open(probe_req, timeout=request.options.socket_timeout_seconds) as resp:
                status_code = resp.status
                resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                content_disposition = resp.headers.get("Content-Disposition", "")
                final_url = getattr(resp, "url", None) or request.url
                cl = resp.headers.get("Content-Length")
                if cl and cl.isdigit():
                    total_size = int(cl)
                accepts_ranges = "bytes" in resp_headers.get("accept-ranges", "").lower()
        except HTTPError as exc:
            # Fallback to Range GET if HEAD is forbidden, rate-limited, or unsupported (e.g. CDNs)
            if exc.code in (400, 403, 405, 429, 501):
                if exc.code in (403, 429):
                    headers["User-Agent"] = rotate_user_agent(request.url)
                try:
                    get_hdrs = dict(headers)
                    get_hdrs["Range"] = "bytes=0-1024"
                    r_req = urllib.request.Request(request.url, headers=get_hdrs, method="GET")
                    with opener.open(r_req, timeout=request.options.socket_timeout_seconds) as resp:
                        status_code = resp.status
                        resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                        final_url = getattr(resp, "url", None) or request.url
                        content_disposition = resp.headers.get("Content-Disposition", "")
                        cr = resp.headers.get("Content-Range", "")
                        m = re.search(r"/(\d+)$", cr)
                        if m:
                            total_size = int(m.group(1))
                            accepts_ranges = True
                        else:
                            cl = resp.headers.get("Content-Length")
                            if cl and cl.isdigit():
                                total_size = int(cl)
                            accepts_ranges = resp.status == 206
                except Exception as inner_exc:
                    return self._fail_result(request, started_at, inner_exc)
            else:
                return self._fail_result(request, started_at, exc)
        except Exception as exc:
            return self._fail_result(request, started_at, exc)

        token.raise_if_cancelled()

        # 2. Determine target filename and path
        filename = self._determine_filename(
            request, content_disposition, resp_headers, final_url=final_url
        )
        output_dir = Path(request.options.output_directory).expanduser()
        output_dir.mkdir(parents=True, exist_ok=True)
        target_path = output_dir / filename

        # Handle OverwritePolicy
        if target_path.exists():
            if request.options.overwrite_policy is OverwritePolicy.SKIP:
                if total_size is None or target_path.stat().st_size == total_size:
                    emit(
                        ProgressEvent(
                            request_id=request.request_id,
                            stage=DownloadStage.COMPLETED,
                            percent=100.0,
                            downloaded_bytes=target_path.stat().st_size,
                            total_bytes=target_path.stat().st_size,
                            message="Already downloaded (skipped)",
                            filename=target_path,
                        )
                    )
                    return DownloadResult(
                        request_id=request.request_id,
                        source_url=request.url,
                        status=ResultStatus.SKIPPED,
                        started_at=started_at,
                        finished_at=utc_now(),
                        output_files=(target_path,),
                        bytes_downloaded=0,
                        skipped_count=1,
                    )
            elif request.options.overwrite_policy is OverwritePolicy.RENAME:
                target_path = unique_path(target_path)

        part_path = target_path.with_name(f"{target_path.name}.mediaforge_part")
        state_path = target_path.with_name(f"{target_path.name}.mediaforge_state")

        # 3. Determine segmentation
        num_connections = 1
        if (
            accepts_ranges
            and total_size is not None
            and total_size >= MIN_MULTI_CONNECTION_SIZE
        ):
            configured = request.options.concurrent_fragments or 8
            num_connections = min(max(1, configured), MAX_CONCURRENT_SEGMENTS)
            # Ensure each connection has at least 64 KB
            num_connections = min(num_connections, max(1, total_size // (64 * 1024)))

        self.logger.info(
            "DirectFileDownloader: Starting download of %s (%s bytes) using %d connection(s)",
            filename,
            total_size if total_size is not None else "unknown",
            num_connections,
        )

        # 4. Execute download (multi-connection or single stream)
        try:
            if num_connections > 1 and total_size is not None:
                try:
                    self._download_multi_connection(
                        opener=opener,
                        url=final_url,
                        base_headers=headers,
                        part_path=part_path,
                        state_path=state_path,
                        total_size=total_size,
                        num_connections=num_connections,
                        request=request,
                        token=token,
                        emit=emit,
                    )
                except _RangeNotSupportedError as range_exc:
                    self.logger.warning(
                        "Server ignored HTTP Range during multi-segment transfer (%s); "
                        "falling back cleanly to single-connection stream.",
                        range_exc,
                    )
                    for p in (part_path, state_path):
                        if p and p.exists():
                            try:
                                p.unlink()
                            except OSError:
                                pass
                    num_connections = 1
                    self._download_single_connection(
                        opener=opener,
                        url=final_url,
                        base_headers=headers,
                        part_path=part_path,
                        total_size=total_size,
                        accepts_ranges=False,
                        request=request,
                        token=token,
                        emit=emit,
                    )
            else:
                self._download_single_connection(
                    opener=opener,
                    url=final_url,
                    base_headers=headers,
                    part_path=part_path,
                    total_size=total_size,
                    accepts_ranges=accepts_ranges,
                    request=request,
                    token=token,
                    emit=emit,
                )

            token.raise_if_cancelled()

            # Atomic rename from .part to final file and remove state file
            if target_path.exists():
                try:
                    target_path.unlink()
                except Exception:
                    pass
            part_path.rename(target_path)
            if state_path.exists():
                try:
                    state_path.unlink()
                except Exception:
                    pass

            final_size = target_path.stat().st_size
            emit(
                ProgressEvent(
                    request_id=request.request_id,
                    stage=DownloadStage.COMPLETED,
                    percent=100.0,
                    downloaded_bytes=final_size,
                    total_bytes=final_size,
                    message="Download complete",
                    filename=target_path,
                    connection_count=num_connections,
                )
            )

            metadata = MediaMetadata(
                media_id=request.url,
                source_url=request.url,
                title=target_path.stem,
                extractor="direct_file",
                webpage_url=request.url,
                media_type=MediaType.FILE,
                formats=(
                    FormatInfo(
                        format_id="direct",
                        extension=target_path.suffix.lstrip("."),
                        filesize=final_size,
                        description=f"Direct Download ({target_path.suffix.upper().lstrip('.')})",
                    ),
                ),
            )

            return DownloadResult(
                request_id=request.request_id,
                source_url=request.url,
                status=ResultStatus.COMPLETED,
                started_at=started_at,
                finished_at=utc_now(),
                output_files=(target_path,),
                metadata=metadata,
                bytes_downloaded=final_size,
            )

        except DownloadCancelled:
            if not request.options.continue_partial:
                for p in (part_path, state_path):
                    if p and p.exists():
                        try:
                            p.unlink()
                        except Exception:
                            pass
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
        except Exception as exc:
            if not request.options.continue_partial:
                for p in (part_path, state_path):
                    if p and p.exists():
                        try:
                            p.unlink()
                        except Exception:
                            pass
            return self._fail_result(request, started_at, exc)

    async def download_async(
        self,
        request: DownloadRequest,
        *,
        progress_callback: ProgressCallback | None = None,
        cancellation_token: CancellationToken | None = None,
    ) -> DownloadResult:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            None,
            lambda: self.download(
                request,
                progress_callback=progress_callback,
                cancellation_token=cancellation_token,
            ),
        )

    def _download_multi_connection(
        self,
        *,
        opener: urllib.request.OpenerDirector,
        url: str,
        base_headers: dict[str, str],
        part_path: Path,
        state_path: Path | None = None,
        total_size: int,
        num_connections: int,
        request: DownloadRequest,
        token: CancellationToken,
        emit: Any,
    ) -> None:
        """Download a file using parallel range segments with thread-safe file writes and resume state."""
        # Segment ranges
        chunk_size = total_size // num_connections
        segments: list[tuple[int, int, int]] = []
        for i in range(num_connections):
            start = i * chunk_size
            end = (i + 1) * chunk_size - 1 if i < num_connections - 1 else total_size - 1
            segments.append((i, start, end))

        segment_positions: dict[int, int] = {i: start for (i, start, _end) in segments}
        resumed = False

        if (
            request.options.continue_partial
            and part_path.is_file()
            and state_path is not None
            and state_path.is_file()
        ):
            try:
                if part_path.stat().st_size == total_size:
                    state_data = json.loads(state_path.read_text(encoding="utf-8"))
                    if (
                        state_data.get("total_size") == total_size
                        and state_data.get("num_connections") == num_connections
                        and isinstance(state_data.get("positions"), dict)
                    ):
                        saved_pos = state_data["positions"]
                        for i, start, end in segments:
                            raw_val = saved_pos.get(str(i), start)
                            segment_positions[i] = max(start, min(end + 1, int(raw_val)))
                        resumed = True
            except Exception as exc:
                self.logger.debug("Could not restore multi-segment state: %s", exc)
                resumed = False

        if not resumed:
            segment_positions = {i: start for (i, start, _end) in segments}
            with open(part_path, "wb") as f:
                if total_size > 0:
                    f.seek(total_size - 1)
                    f.write(b"\0")

        file_handle = open(part_path, "r+b")
        file_lock = threading.Lock()
        counter_lock = threading.Lock()
        state_lock = threading.Lock()
        range_abort = threading.Event()

        downloaded_bytes = sum(
            max(0, segment_positions[i] - start) for (i, start, _end) in segments
        )
        last_progress_time = time.monotonic()
        last_state_save_time = last_progress_time
        last_downloaded = downloaded_bytes
        current_speed = 0.0

        def save_state(snapshot_positions: dict[int, int]) -> None:
            if not request.options.continue_partial or state_path is None:
                return
            try:
                payload = {
                    "total_size": total_size,
                    "num_connections": num_connections,
                    "positions": {str(k): v for k, v in snapshot_positions.items()},
                }
                tmp_state = state_path.with_name(f".{state_path.name}.tmp")
                with state_lock:
                    tmp_state.write_text(json.dumps(payload), encoding="utf-8")
                    os.replace(tmp_state, state_path)
            except Exception:
                pass

        def worker(seg_idx: int, start_byte: int, end_byte: int) -> None:
            nonlocal downloaded_bytes, last_progress_time, last_state_save_time, last_downloaded, current_speed
            curr_pos = segment_positions.get(seg_idx, start_byte)
            max_retries = request.options.retries or 5
            attempt = 0
            worker_headers = dict(base_headers)

            while curr_pos <= end_byte:
                token.raise_if_cancelled()
                if range_abort.is_set():
                    return
                attempt += 1
                try:
                    req_headers = dict(worker_headers)
                    req_headers["Range"] = f"bytes={curr_pos}-{end_byte}"
                    req = urllib.request.Request(url, headers=req_headers, method="GET")

                    with opener.open(req, timeout=request.options.socket_timeout_seconds) as resp:
                        raw_status = getattr(resp, "status", None)
                        if raw_status is None:
                            raw_status = getattr(resp, "code", None)
                        resp_headers_lower = (
                            {k.lower(): v for k, v in resp.headers.items()}
                            if hasattr(resp, "headers") and resp.headers is not None
                            else {}
                        )
                        if (
                            raw_status is not None
                            and raw_status != 206
                            and "content-range" not in resp_headers_lower
                        ):
                            range_abort.set()
                            raise _RangeNotSupportedError(
                                f"Expected HTTP 206 Partial Content for segment {seg_idx + 1}, got HTTP {raw_status}"
                            )

                        while curr_pos <= end_byte:
                            token.raise_if_cancelled()
                            if range_abort.is_set():
                                return
                            to_read = min(CHUNK_BUFFER_SIZE, end_byte - curr_pos + 1)
                            buf = resp.read(to_read)
                            if not buf:
                                break

                            with file_lock:
                                file_handle.seek(curr_pos)
                                file_handle.write(buf)

                            read_len = len(buf)
                            curr_pos += read_len

                            event_to_emit: ProgressEvent | None = None
                            positions_to_save: dict[int, int] | None = None
                            with counter_lock:
                                segment_positions[seg_idx] = curr_pos
                                downloaded_bytes += read_len
                                now = time.monotonic()
                                delta_time = now - last_progress_time
                                if (
                                    delta_time >= 0.15
                                    or downloaded_bytes == total_size
                                    or (last_downloaded == 0 and downloaded_bytes > 0)
                                ):
                                    delta_bytes = downloaded_bytes - last_downloaded
                                    current_speed = delta_bytes / delta_time if delta_time > 0 else 0.0
                                    last_progress_time = now
                                    last_downloaded = downloaded_bytes

                                    if now - last_state_save_time >= 1.0 or downloaded_bytes == total_size:
                                        last_state_save_time = now
                                        positions_to_save = dict(segment_positions)

                                    rem_bytes = max(0, total_size - downloaded_bytes)
                                    eta = (rem_bytes / current_speed) if current_speed > 0 else None
                                    pct = (downloaded_bytes / total_size) * 100.0
                                    event_to_emit = ProgressEvent(
                                        request_id=request.request_id,
                                        stage=DownloadStage.DOWNLOADING,
                                        downloaded_bytes=downloaded_bytes,
                                        total_bytes=total_size,
                                        speed_bytes_per_second=current_speed,
                                        eta_seconds=eta,
                                        percent=min(100.0, pct),
                                        filename=part_path,
                                        connection_count=num_connections,
                                        transfer_engine="MediaForge Multi-Segment (IDM-style)",
                                        transfer_protocol="HTTP/Range",
                                    )

                            if positions_to_save is not None:
                                save_state(positions_to_save)
                            if event_to_emit is not None:
                                emit(event_to_emit)
                    break
                except (DownloadCancelled, _RangeNotSupportedError):
                    raise
                except Exception as exc:
                    if isinstance(exc, HTTPError) and exc.code in (403, 429):
                        worker_headers["User-Agent"] = rotate_user_agent(url)
                    if attempt >= max_retries:
                        raise DownloaderError(
                            ErrorCategory.NETWORK_ERROR,
                            f"Segment {seg_idx + 1} failed after {attempt} retries: {exc}",
                        ) from exc
                    time.sleep(min(2.0, 0.2 * (2 ** (attempt - 1))))

        try:
            with concurrent.futures.ThreadPoolExecutor(max_workers=num_connections) as executor:
                futures = [
                    executor.submit(worker, s_idx, s_start, s_end)
                    for (s_idx, s_start, s_end) in segments
                ]
                for f in concurrent.futures.as_completed(futures):
                    token.raise_if_cancelled()
                    f.result()
        finally:
            if not range_abort.is_set():
                with counter_lock:
                    final_positions = dict(segment_positions)
                save_state(final_positions)
            try:
                file_handle.flush()
                file_handle.close()
            except Exception:
                pass

    def _download_single_connection(
        self,
        *,
        opener: urllib.request.OpenerDirector,
        url: str,
        base_headers: dict[str, str],
        part_path: Path,
        total_size: int | None,
        accepts_ranges: bool = False,
        request: DownloadRequest,
        token: CancellationToken,
        emit: Any,
    ) -> None:
        """Download a file using a single streaming connection, supporting HTTP Range resume."""
        existing_bytes = 0
        if (
            request.options.continue_partial
            and accepts_ranges
            and part_path.is_file()
        ):
            try:
                existing_bytes = part_path.stat().st_size
                if total_size is not None and existing_bytes >= total_size:
                    existing_bytes = 0
            except Exception:
                existing_bytes = 0

        req_headers = dict(base_headers)
        if existing_bytes > 0:
            req_headers["Range"] = f"bytes={existing_bytes}-"

        req = urllib.request.Request(url, headers=req_headers, method="GET")
        last_progress_time = time.monotonic()
        current_speed = 0.0

        with opener.open(req, timeout=request.options.socket_timeout_seconds) as resp:
            status_code = getattr(resp, "status", None) or getattr(resp, "code", 200)
            resp_headers_lower = {k.lower(): v for k, v in resp.headers.items()} if hasattr(resp, "headers") else {}
            is_partial = status_code == 206 or "content-range" in resp_headers_lower

            if existing_bytes > 0 and is_partial:
                file_mode = "ab"
                downloaded_bytes = existing_bytes
            else:
                file_mode = "wb"
                downloaded_bytes = 0

            last_downloaded = downloaded_bytes

            with open(part_path, file_mode) as f:
                while True:
                    token.raise_if_cancelled()
                    buf = resp.read(CHUNK_BUFFER_SIZE)
                    if not buf:
                        break

                    f.write(buf)
                    downloaded_bytes += len(buf)

                    now = time.monotonic()
                    delta_time = now - last_progress_time
                    if delta_time >= 0.15 or (total_size and downloaded_bytes == total_size) or (last_downloaded == 0 and downloaded_bytes > 0):
                        delta_bytes = downloaded_bytes - last_downloaded
                        current_speed = delta_bytes / delta_time if delta_time > 0 else 0.0
                        last_progress_time = now
                        last_downloaded = downloaded_bytes

                        pct = (
                            min(100.0, (downloaded_bytes / total_size) * 100.0)
                            if total_size
                            else None
                        )
                        rem_bytes = (total_size - downloaded_bytes) if total_size else None
                        eta = (rem_bytes / current_speed) if (rem_bytes and current_speed > 0) else None

                        emit(
                            ProgressEvent(
                                request_id=request.request_id,
                                stage=DownloadStage.DOWNLOADING,
                                downloaded_bytes=downloaded_bytes,
                                total_bytes=total_size,
                                speed_bytes_per_second=current_speed,
                                eta_seconds=eta,
                                percent=pct,
                                filename=part_path,
                                connection_count=1,
                                transfer_engine="MediaForge Stream",
                                transfer_protocol="HTTP",
                            )
                        )

    def _determine_filename(
        self,
        request: DownloadRequest,
        content_disposition: str,
        resp_headers: dict[str, str],
        final_url: str = "",
    ) -> str:
        """Determine a clean, sanitized output filename."""
        if request.display_title:
            title = request.display_title.strip()
            # If title lacks extension, attempt to append matching extension
            if "." not in title:
                ct = resp_headers.get("content-type", "")
                ext = extension_for_content_type(ct)
                if ext:
                    title = f"{title}.{ext}"
            return sanitize_filename(title, fallback="download")

        # Check Content-Disposition
        cd_name = parse_content_disposition(content_disposition)
        if cd_name:
            return sanitize_filename(cd_name, fallback="download")

        # Fallback to final_url or request.url path basename
        for candidate_url in (final_url, request.url):
            if not candidate_url:
                continue
            try:
                path = unquote(urlsplit(candidate_url).path.strip("/"))
                if path:
                    base = path.split("/")[-1]
                    if base and "." in base:
                        return sanitize_filename(base, fallback="download")
            except Exception:
                pass

        ct = resp_headers.get("content-type", "")
        ext = extension_for_content_type(ct) or "bin"
        return f"download.{ext}"

    def _fail_result(
        self,
        request: DownloadRequest,
        started_at: Any,
        exc: Exception,
    ) -> DownloadResult:
        self.logger.error("DirectFileDownloader failed for %s: %s", request.url, exc)
        details = categorize_exception(exc)
        return DownloadResult(
            request_id=request.request_id,
            source_url=request.url,
            status=ResultStatus.FAILED,
            started_at=started_at,
            finished_at=utc_now(),
            error=details,
        )
