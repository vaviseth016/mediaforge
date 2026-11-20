"""Final output validation independent of transfer progress counters."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

from .errors import DownloaderError, ErrorCategory

_MEDIA_EXTENSIONS = frozenset(
    {
        ".3gp",
        ".aac",
        ".flac",
        ".m4a",
        ".m4v",
        ".mkv",
        ".mov",
        ".mp3",
        ".mp4",
        ".ogg",
        ".opus",
        ".ts",
        ".wav",
        ".webm",
    }
)


@dataclass(frozen=True, slots=True)
class VerificationResult:
    paths: tuple[Path, ...]
    size_bytes: int
    ffprobe_used: bool
    checksums: dict[Path, str] = field(default_factory=dict)


_HASH_LENGTH_TO_ALGO: dict[int, str] = {
    32: "md5",
    40: "sha1",
    64: "sha256",
    128: "sha512",
}


def compute_file_checksum(path: Path | str, algorithm: str = "sha256") -> str:
    """Compute hexadecimal digest of *path* using *algorithm* (sha256, md5, sha1, sha512)."""
    algo = algorithm.strip().lower().replace("-", "")
    if algo not in {"md5", "sha1", "sha256", "sha512"}:
        raise ValueError(f"Unsupported checksum algorithm: {algorithm}")
    hasher = hashlib.new(algo)
    file_path = Path(path).expanduser()
    with file_path.open("rb") as f:
        while chunk := f.read(1024 * 1024):
            hasher.update(chunk)
    return hasher.hexdigest().lower()


def verify_file_checksum(
    path: Path | str,
    expected_hash: str,
    algorithm: str | None = None,
) -> bool:
    """Verify that *path* matches *expected_hash* (auto-detects MD5/SHA1/SHA256/SHA512 by length)."""
    cleaned = expected_hash.strip().lower()
    if ":" in cleaned:
        prefix, digest = cleaned.split(":", 1)
        algorithm = algorithm or prefix.strip()
        cleaned = digest.strip()
    if not cleaned:
        raise ValueError("Expected checksum cannot be empty")
    resolved_algo = algorithm or _HASH_LENGTH_TO_ALGO.get(len(cleaned), "sha256")
    actual = compute_file_checksum(path, resolved_algo)
    return actual == cleaned


def verify_output_files(
    paths: Iterable[Path],
    *,
    output_directory: Path,
    ffmpeg_location: Path | None = None,
    use_ffprobe: bool = True,
    expected_checksum: str | None = None,
    compute_sha256: bool = False,
) -> VerificationResult:
    """Require non-empty contained files, validate media with ffprobe, and optionally verify checksums."""

    root = output_directory.expanduser().resolve(strict=False)
    normalized: list[Path] = []
    total_size = 0
    checksums: dict[Path, str] = {}
    for raw_path in paths:
        candidate = raw_path.expanduser().resolve(strict=False)
        try:
            candidate.relative_to(root)
        except ValueError as exc:
            raise _verification_error("A reported output path was outside the destination.") from exc
        try:
            size = candidate.stat().st_size
        except OSError as exc:
            raise _verification_error(f"The output file could not be read: {candidate.name}") from exc
        if not candidate.is_file() or size <= 0:
            raise _verification_error(f"The output file is empty or incomplete: {candidate.name}")
        normalized.append(candidate)
        total_size += size

    if not normalized:
        raise _verification_error("No final output file was produced.")

    if expected_checksum and len(normalized) == 1:
        target_file = normalized[0]
        if not verify_file_checksum(target_file, expected_checksum):
            actual_sha = compute_file_checksum(target_file, "sha256")
            raise _verification_error(
                f"Checksum mismatch for {target_file.name}: expected {expected_checksum}, got {actual_sha}"
            )
        checksums[target_file] = compute_file_checksum(target_file, "sha256")
    elif compute_sha256:
        for candidate in normalized:
            checksums[candidate] = compute_file_checksum(candidate, "sha256")

    ffprobe = _find_ffprobe(ffmpeg_location) if use_ffprobe else None
    probed = False
    if ffprobe:
        for candidate in normalized:
            if candidate.suffix.casefold() not in _MEDIA_EXTENSIONS:
                continue
            _verify_media_file(ffprobe, candidate)
            probed = True
    return VerificationResult(tuple(normalized), total_size, probed, checksums)


def _find_ffprobe(ffmpeg_location: Path | None) -> str | None:
    if ffmpeg_location is not None:
        location = ffmpeg_location.expanduser().resolve(strict=False)
        directory = location if location.is_dir() else location.parent
        candidate = directory / ("ffprobe.exe" if os.name == "nt" else "ffprobe")
        if candidate.is_file():
            return str(candidate)
    return shutil.which("ffprobe")


def _verify_media_file(ffprobe: str, path: Path) -> None:
    command = [
        ffprobe,
        "-v",
        "error",
        "-show_entries",
        "stream=codec_type",
        "-of",
        "json",
        str(path),
    ]
    startupinfo = None
    creationflags = 0
    if os.name == "nt":
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = int(getattr(subprocess, "SW_HIDE", 0))
        creationflags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            check=False,
            text=True,
            timeout=20,
            startupinfo=startupinfo,
            creationflags=creationflags,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise _verification_error(f"ffprobe could not inspect {path.name}.") from exc
    if completed.returncode != 0:
        detail = (completed.stderr or "ffprobe rejected the output").strip().splitlines()[0]
        raise _verification_error(f"{path.name} is not a valid media file: {detail}")
    try:
        document = json.loads(completed.stdout or "{}")
        streams = document.get("streams", [])
    except (AttributeError, json.JSONDecodeError) as exc:
        raise _verification_error(f"ffprobe returned invalid data for {path.name}.") from exc
    if not any(
        isinstance(stream, dict) and stream.get("codec_type") in {"audio", "video"}
        for stream in streams
    ):
        raise _verification_error(f"{path.name} contains no playable audio or video stream.")


def _verification_error(detail: str) -> DownloaderError:
    return DownloaderError(
        ErrorCategory.EXTRACTOR_ERROR,
        "The downloaded file failed integrity verification.",
        technical_details=detail,
        retryable=True,
        suggestion="Retry the item. If it fails again, change format or update yt-dlp.",
    )


__all__ = [
    "VerificationResult",
    "compute_file_checksum",
    "verify_file_checksum",
    "verify_output_files",
]
