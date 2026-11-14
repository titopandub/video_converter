#!/usr/bin/env python3
"""Compare original vs converted video stats and suggest a CRF correction.

Usage:
  python diagnostic.py original.mkv converted.mkv
  python diagnostic.py original.mkv converted.mkv --crf 35
"""

from __future__ import annotations

import argparse
import math
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional, Sequence

from media import ProbeError, ToolError, find_ffprobe, probe_media, video_stream
from settings import DEFAULT_CONFIG


@dataclass
class Stats:
    codec: Optional[str]
    profile: Optional[str]
    pix_fmt: Optional[str]
    size_mb: float
    duration: float
    bitrate_kbps: int
    vbitrate_kbps: int
    estimated_vbitrate: bool


def extract_stats(data: Dict[str, Any]) -> Stats:
    """Pull the fields diagnostic needs out of ffprobe JSON.

    Raises:
        ValueError: if there is no video stream.
    """
    stream = video_stream(data)
    if stream is None:
        raise ValueError("no video stream found")

    fmt = data.get("format") or {}
    size = int(fmt.get("size") or 0)
    duration = float(fmt.get("duration") or 0)
    bitrate = int(fmt.get("bit_rate") or 0)
    if bitrate == 0 and size > 0 and duration > 0:
        bitrate = int(size * 8 / duration)

    vbitrate = int(stream.get("bit_rate") or 0)
    estimated = False
    if vbitrate == 0:
        vbitrate = bitrate
        estimated = vbitrate > 0

    return Stats(
        codec=stream.get("codec_name"),
        profile=stream.get("profile"),
        pix_fmt=stream.get("pix_fmt"),
        size_mb=size / (1024 * 1024),
        duration=duration,
        bitrate_kbps=bitrate // 1000,
        vbitrate_kbps=vbitrate // 1000,
        estimated_vbitrate=estimated,
    )


def suggest_crf(
    current_crf: int, original_vbitrate: int, converted_vbitrate: int
) -> Optional[int]:
    """Suggest a higher CRF when the converted video needs more bitrate.

    Roughly +6 CRF halves x265 bitrate, so the correction scales with
    log2(converted / original). Returns None when no correction is needed
    (or when bitrates are unknown).
    """
    if original_vbitrate <= 0 or converted_vbitrate <= original_vbitrate:
        return None
    overshoot = converted_vbitrate / original_vbitrate
    delta = max(1, round(6 * math.log2(overshoot)))
    return min(current_crf + delta, 51)


def _value(value: Optional[object]) -> str:
    return "?" if value is None else str(value)


def format_size_change(diff_mb: float) -> str:
    """Signed size delta, in KB for sub-megabyte changes."""
    if abs(diff_mb) < 1.0:
        return f"{diff_mb * 1024:+.0f} KB"
    return f"{diff_mb:+.1f} MB"


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="diagnostic.py",
        description="Compare original vs converted video stats.",
    )
    parser.add_argument("original", type=Path, help="original video file")
    parser.add_argument("converted", type=Path, help="converted video file")
    parser.add_argument(
        "--crf",
        type=int,
        default=DEFAULT_CONFIG.crf,
        help=f"CRF used for the converted file (default: {DEFAULT_CONFIG.crf})",
    )
    args = parser.parse_args(argv)

    if not 0 <= args.crf <= 51:
        parser.error("--crf must be between 0 and 51")

    for label, path in (("original", args.original), ("converted", args.converted)):
        if not path.is_file():
            print(f"[ERROR] {label} not found: {path}", file=sys.stderr)
            return 2

    try:
        ffprobe = find_ffprobe()
        original = extract_stats(
            probe_media(ffprobe, args.original, "-show_streams", "-show_format")
        )
        converted = extract_stats(
            probe_media(ffprobe, args.converted, "-show_streams", "-show_format")
        )
    except (ToolError, ProbeError, ValueError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    size_diff = converted.size_mb - original.size_mb
    size_change = format_size_change(size_diff)
    ratio = (converted.size_mb / original.size_mb * 100) if original.size_mb > 0 else None

    print()
    print(f"{'':22}{'ORIGINAL':>14}{'CONVERTED':>14}")
    print("-" * 50)
    print(f"{'Codec':22}{_value(original.codec):>14}{_value(converted.codec):>14}")
    print(f"{'Profile':22}{_value(original.profile):>14}{_value(converted.profile):>14}")
    print(f"{'Pixel fmt':22}{_value(original.pix_fmt):>14}{_value(converted.pix_fmt):>14}")
    print(f"{'Size (MB)':22}{original.size_mb:>14.1f}{converted.size_mb:>14.1f}")
    print(
        f"{'Total bitrate (kbps)':22}"
        f"{original.bitrate_kbps:>14}{converted.bitrate_kbps:>14}"
    )
    print(
        f"{'Video bitrate (kbps)':22}"
        f"{original.vbitrate_kbps:>14}{converted.vbitrate_kbps:>14}"
    )
    print(f"{'Duration (s)':22}{original.duration:>14.1f}{converted.duration:>14.1f}")
    print("-" * 50)
    if ratio is None:
        print(f"{'Size change':22}{size_change:>14}")
    else:
        print(
            f"{'Size change':22}{size_change:>14}  "
            f"({ratio:.1f}% of original)"
        )

    if original.estimated_vbitrate or converted.estimated_vbitrate:
        print("\n* Video bitrate was not exposed by ffprobe; total bitrate used instead.")

    if converted.size_mb > original.size_mb:
        print(f"\n[!] Converted file is LARGER by {size_change.lstrip('+')}")
        suggestion = suggest_crf(
            args.crf, original.vbitrate_kbps, converted.vbitrate_kbps
        )
        if suggestion is None:
            print(
                "    Video bitrate is not higher; the size difference likely comes "
                "from audio or container overhead."
            )
        else:
            print(
                f"    Video bitrate: {original.vbitrate_kbps} -> "
                f"{converted.vbitrate_kbps} kbps"
            )
            print(f"\n    Suggested fix (converted at CRF {args.crf}):")
            print(f"    -> python convert.py --crf {suggestion} ...")
            print("    -> Or the source was already well compressed; consider skipping it")

    return 0


if __name__ == "__main__":
    sys.exit(main())
