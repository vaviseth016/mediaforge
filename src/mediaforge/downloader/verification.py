"""Final output validation independent of transfer progress counters."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import subprocess
import sys
from collections.abc import Iterable
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path

from .errors import DownloaderError, ErrorCategory

_LOGGER = logging.getLogger(__name__)

_AUDIO_COMPAT_CONTAINERS = frozenset({".mp4", ".m4v", ".mov", ".mkv"})
_WINDOWS_NATIVE_AUDIO_CODECS = frozenset({"aac", "mp3"})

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


def _find_tool_binary(binary_name: str, ffmpeg_location: Path | None) -> str | None:
    exe_name = f"{binary_name}.exe" if os.name == "nt" else binary_name
    if ffmpeg_location is not None:
        location = ffmpeg_location.expanduser().resolve(strict=False)
        directory = location if location.is_dir() else location.parent
        candidate = directory / exe_name
        if candidate.is_file():
            return str(candidate)
        if location.is_file() and location.stem.casefold() == binary_name.casefold():
            return str(location)
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        for cand in (
            exe_dir / "tools" / exe_name,
            exe_dir / exe_name,
            exe_dir / "_internal" / "tools" / exe_name,
        ):
            if cand.is_file():
                return str(cand)
    return shutil.which(binary_name)


def _find_ffprobe(ffmpeg_location: Path | None) -> str | None:
    return _find_tool_binary("ffprobe", ffmpeg_location)


def _find_ffmpeg_binary(ffmpeg_location: Path | None) -> str | None:
    return _find_tool_binary("ffmpeg", ffmpeg_location)


def _windows_hidden_subprocess_kwargs() -> dict[str, object]:
    if os.name != "nt":
        return {}
    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startupinfo.wShowWindow = int(getattr(subprocess, "SW_HIDE", 0))
    return {
        "startupinfo": startupinfo,
        "creationflags": int(getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)),
    }


def ensure_windows_compatible_audio(
    path: Path,
    *,
    ffmpeg_location: Path | None = None,
) -> bool:
    """Convert non-Windows-native audio tracks (e.g. Opus/Vorbis/AC-3/E-AC-3/FLAC) inside
    MP4/M4V/MOV/MKV video files to AAC while copying video streams losslessly (``-c:v copy``).

    Fresh Windows 11 builds (including 24H2+) do not natively play Opus or AC-3 audio inside
    MP4/MKV in Windows Media Player / Movies & TV. When the audio stream is already AAC or MP3
    this probe completes in ~15 ms with zero transcoding. Returns ``True`` if audio was converted.
    """
    if not path.is_file():
        return False
    suffix = path.suffix.casefold()
    if suffix not in _AUDIO_COMPAT_CONTAINERS:
        return False

    ffprobe = _find_ffprobe(ffmpeg_location)
    ffmpeg = _find_ffmpeg_binary(ffmpeg_location)
    if not ffprobe or not ffmpeg:
        return False

    sub_kwargs = _windows_hidden_subprocess_kwargs()
    try:
        probe = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-select_streams",
                "a",
                "-show_entries",
                "stream=codec_name,channels",
                "-of",
                "json",
                str(path),
            ],
            capture_output=True,
            check=False,
            text=True,
            timeout=15,
            **sub_kwargs,  # type: ignore[arg-type]
        )
    except (OSError, subprocess.SubprocessError):
        return False
    if probe.returncode != 0:
        return False

    try:
        doc = json.loads(probe.stdout or "{}")
        streams = doc.get("streams", [])
    except (AttributeError, json.JSONDecodeError):
        return False
    if not streams:
        return False

    codecs = [
        str(s.get("codec_name") or "").strip().casefold()
        for s in streams
        if isinstance(s, dict)
    ]
    if not codecs or all(c in _WINDOWS_NATIVE_AUDIO_CODECS for c in codecs):
        return False

    max_channels = max(
        (int(s.get("channels") or 2) for s in streams if isinstance(s, dict)),
        default=2,
    )
    bitrate = "256k" if max_channels > 2 else "192k"
    temp_path = path.with_name(f"{path.stem}.mf_aac_tmp{path.suffix}")

    if suffix == ".mkv":
        commands = [
            [
                ffmpeg,
                "-y",
                "-v",
                "error",
                "-i",
                str(path),
                "-map",
                "0",
                "-c",
                "copy",
                "-c:a",
                "aac",
                "-b:a",
                bitrate,
                str(temp_path),
            ],
        ]
    else:
        commands = [
            [
                ffmpeg,
                "-y",
                "-v",
                "error",
                "-i",
                str(path),
                "-map",
                "0:v?",
                "-map",
                "0:a?",
                "-map",
                "0:s?",
                "-c:v",
                "copy",
                "-c:s",
                "mov_text",
                "-c:a",
                "aac",
                "-b:a",
                bitrate,
                "-movflags",
                "+faststart",
                str(temp_path),
            ],
            [
                ffmpeg,
                "-y",
                "-v",
                "error",
                "-i",
                str(path),
                "-map",
                "0:v:0?",
                "-map",
                "0:a?",
                "-c:v",
                "copy",
                "-c:a",
                "aac",
                "-b:a",
                bitrate,
                "-movflags",
                "+faststart",
                str(temp_path),
            ],
        ]

    try:
        for cmd in commands:
            with suppress(OSError):
                if temp_path.exists():
                    temp_path.unlink()
            try:
                completed = subprocess.run(
                    cmd,
                    capture_output=True,
                    check=False,
                    text=True,
                    timeout=300,
                    **sub_kwargs,  # type: ignore[arg-type]
                )
            except (OSError, subprocess.SubprocessError):
                continue
            if completed.returncode == 0 and temp_path.is_file() and temp_path.stat().st_size > 0:
                os.replace(temp_path, path)
                _LOGGER.info(
                    "Converted audio (%s -> aac) in %s for universal Windows playback",
                    ",".join(codecs),
                    path.name,
                )
                return True
    finally:
        with suppress(OSError):
            if temp_path.exists():
                temp_path.unlink()
    return False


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
    "ensure_windows_compatible_audio",
    "verify_file_checksum",
    "verify_output_files",
]
