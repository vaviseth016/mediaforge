"""Deterministic yt-dlp format selection and format-list helpers."""

from __future__ import annotations

from collections.abc import Iterable

from .models import (
    CodecPreference,
    DownloadMode,
    DownloadOptions,
    DynamicRangePreference,
    FileSizeEstimate,
    FormatInfo,
    SizeAccuracy,
    VideoContainer,
)


def build_format_selector(options: DownloadOptions) -> str:
    """Translate high-level settings into a deterministic yt-dlp expression."""

    if options.custom_format_selector:
        return options.custom_format_selector
    if options.selected_format_ids:
        return "+".join(options.selected_format_ids)
    if options.mode is DownloadMode.AUDIO:
        return "bestaudio/best"

    height_filter = (
        f"[height<={options.effective_max_height}]" if options.effective_max_height else ""
    )
    required_dynamic_filter = {
        DynamicRangePreference.REQUIRE_SDR: "[dynamic_range=SDR]",
        DynamicRangePreference.REQUIRE_HDR: "[dynamic_range!=SDR][dynamic_range!=none]",
    }.get(options.dynamic_range, "")
    preferred_dynamic_filters = {
        DynamicRangePreference.PREFER_SDR: ("[dynamic_range=SDR]", ""),
        DynamicRangePreference.PREFER_HDR: (
            "[dynamic_range!=SDR][dynamic_range!=none]",
            "",
        ),
    }.get(options.dynamic_range, (required_dynamic_filter,))

    codec_filters = {
        CodecPreference.BEST: ("",),
        CodecPreference.H264: ("[vcodec^=avc]", ""),
        CodecPreference.VP9: ("[vcodec^=vp]", ""),
        CodecPreference.AV1: ("[vcodec^=av01]", ""),
        CodecPreference.EFFICIENT: ("[vcodec^=av01]", "[vcodec^=vp]", ""),
        CodecPreference.MAXIMUM_COMPATIBILITY: ("[vcodec^=avc]", ""),
    }[options.codec_preference]
    container_filters = {
        VideoContainer.SOURCE: ("",),
        VideoContainer.MP4: ("[ext=mp4]", ""),
        VideoContainer.WEBM: ("[ext=webm]", ""),
        # Matroska is primarily a merge target; source streams rarely use it.
        VideoContainer.MKV: ("",),
    }[options.container]
    # Prefer Windows-native AAC/M4A audio (acodec^=mp4a / ext=m4a) for MP4, MKV, and SOURCE
    # containers so videos play with audible sound out-of-the-box on fresh Windows 11 PCs
    # (which do not decode Opus-in-MP4/MKV natively in Windows Media Player / Movies & TV).
    audio_filters = {
        VideoContainer.MP4: ("[acodec^=mp4a]", "[ext=m4a]", ""),
        VideoContainer.MKV: ("[acodec^=mp4a]", "[ext=m4a]", ""),
        VideoContainer.SOURCE: ("[acodec^=mp4a]", "[ext=m4a]", ""),
        VideoContainer.WEBM: ("[ext=webm]", ""),
    }.get(options.container, ("[acodec^=mp4a]", "[ext=m4a]", ""))

    selectors: list[str] = []
    for dynamic_filter in preferred_dynamic_filters:
        for codec_filter in codec_filters:
            for container_filter in container_filters:
                for audio_filter in audio_filters:
                    video = (
                        f"bestvideo*{height_filter}{dynamic_filter}{codec_filter}{container_filter}"
                    )
                    audio = f"bestaudio{audio_filter}"
                    selectors.append(f"{video}+{audio}")

    combined = f"best{height_filter}{required_dynamic_filter}"
    selectors.append(combined)
    return "/".join(dict.fromkeys(selectors))


def sort_formats(formats: Iterable[FormatInfo]) -> tuple[FormatInfo, ...]:
    """Return a stable, UI-friendly best-first ordering."""

    return tuple(
        sorted(
            formats,
            key=lambda item: (
                1 if item.has_video else 0,
                item.height or -1,
                item.fps or -1.0,
                item.total_bitrate_kbps or item.video_bitrate_kbps or -1.0,
                1 if item.has_audio else 0,
                item.audio_bitrate_kbps or -1.0,
                item.format_id,
            ),
            reverse=True,
        )
    )


def estimate_format_size(
    formats: Iterable[FormatInfo], selected_format_ids: Iterable[str]
) -> FileSizeEstimate:
    """Combine exact/estimated stream sizes without presenting guesses as exact."""

    by_id = {item.format_id: item for item in formats}
    selected = tuple(dict.fromkeys(selected_format_ids))
    if not selected or any(item not in by_id for item in selected):
        return FileSizeEstimate(None, SizeAccuracy.UNKNOWN)

    total = 0
    accuracy = SizeAccuracy.EXACT
    for format_id in selected:
        size = by_id[format_id].size
        if size.bytes is None:
            return FileSizeEstimate(None, SizeAccuracy.UNKNOWN)
        total += size.bytes
        if size.accuracy is SizeAccuracy.ESTIMATED:
            accuracy = SizeAccuracy.ESTIMATED
    return FileSizeEstimate(total, accuracy)


__all__ = ["build_format_selector", "estimate_format_size", "sort_formats"]
