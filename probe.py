#!/usr/bin/env python3
"""Inspect a video stream and print a matching libx265 transcode command.

Usage:
  python probe.py file.mkv
  python probe.py file.mkv --crf 30 --preset medium
"""

from __future__ import annotations

import argparse
import re
import shlex
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from media import ProbeError, ToolError, find_ffprobe, probe_media, video_stream
from settings import DEFAULT_CONFIG


@dataclass
class StreamParams:
    codec: str
    width: Optional[int]
    height: Optional[int]
    pix_fmt: str
    profile: str
    level_raw: Optional[int]
    level: Optional[str]
    fps: str
    bit_rate: Optional[int]
    encoder: str
    encoder_options: str
    color_range: Optional[str]
    color_space: Optional[str]
    color_transfer: Optional[str]
    color_primaries: Optional[str]


def level_to_string(raw: Optional[int], codec: str = "hevc") -> Optional[str]:
    """Convert a codec's raw level value to a display level.

    HEVC stores level_idc as ``30 * major + 3 * minor`` (153 -> "5.1"),
    H.264 stores it as ``10 * major + minor`` (40 -> "4.0", 9 -> "1b").
    Other codecs have no mapping and return None.
    """
    if not raw or raw <= 0:
        return None

    raw = int(raw)
    if codec == "hevc":
        major, remainder = divmod(raw, 30)
        return f"{major}.{remainder // 3}"
    if codec == "h264":
        if raw == 9:
            return "1b"
        return f"{raw // 10}.{raw % 10}"
    return None


def profile_for(pix_fmt: str) -> str:
    """Pick the HEVC profile that matches the pixel format's bit depth."""
    if "12" in pix_fmt:
        return "main12"
    if "10" in pix_fmt:
        return "main10"
    return "main"


def extract_params(data: Dict[str, Any]) -> StreamParams:
    """Turn ffprobe JSON into the values shown in the report.

    Raises:
        ValueError: if there is no video stream.
    """
    stream = video_stream(data)
    if stream is None:
        raise ValueError("no video stream found")

    fmt = data.get("format") or {}
    tags = stream.get("tags") or {}
    level_raw = stream.get("level")
    codec = stream.get("codec_name") or ""
    bit_rate = stream.get("bit_rate") or fmt.get("bit_rate")
    pix_fmt = stream.get("pix_fmt") or DEFAULT_CONFIG.pix_fmt

    return StreamParams(
        codec=codec,
        width=stream.get("width"),
        height=stream.get("height"),
        pix_fmt=pix_fmt,
        profile=profile_for(pix_fmt),
        level_raw=int(level_raw) if level_raw else None,
        level=level_to_string(level_raw, codec),
        fps=stream.get("r_frame_rate") or "unknown",
        bit_rate=int(bit_rate) if bit_rate else None,
        encoder=str(tags.get("encoder") or ""),
        encoder_options=str(
            tags.get("ENCODER_OPTIONS") or tags.get("encoder_options") or ""
        ),
        color_range=stream.get("color_range"),
        color_space=stream.get("color_space"),
        color_transfer=stream.get("color_transfer"),
        color_primaries=stream.get("color_primaries"),
    )


def crf_from_tags(encoder_options: str) -> Optional[int]:
    """Extract ``crf=NN`` from an embedded encoder-options tag, if present."""
    match = re.search(r"(?:^|\s)crf=(\d+)", encoder_options)
    return int(match.group(1)) if match else None


def suggest_command(
    params: StreamParams,
    src: Path,
    crf: int,
    preset: str,
    output: Path,
) -> List[str]:
    """Build a single-line ffmpeg command that mirrors the probed stream."""
    command = [
        "ffmpeg",
        "-i",
        str(src),
        "-c:v",
        "libx265",
        "-crf",
        str(crf),
        "-preset",
        preset,
        "-profile:v",
        params.profile,
        "-pix_fmt",
        params.pix_fmt,
    ]
    # A level copied from a non-HEVC source is not a valid HEVC level.
    if params.level and params.codec == "hevc":
        command += ["-level:v", params.level]
    command += ["-tag:v", "hvc1"]

    for flag, value in (
        ("-color_range", params.color_range),
        ("-colorspace", params.color_space),
        ("-color_trc", params.color_transfer),
        ("-color_primaries", params.color_primaries),
    ):
        if value:
            command += [flag, value]

    command += ["-c:a", "copy", "-c:s", "copy", "-y", str(output)]
    return command


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="probe.py",
        description="Inspect a video stream and print a matching ffmpeg command.",
    )
    parser.add_argument("file", type=Path, help="video file to inspect")
    parser.add_argument(
        "--crf",
        type=int,
        default=DEFAULT_CONFIG.crf,
        help=f"CRF to use in the suggested command (default: {DEFAULT_CONFIG.crf})",
    )
    parser.add_argument(
        "--preset",
        default=DEFAULT_CONFIG.preset_cpu,
        help=f"libx265 preset (default: {DEFAULT_CONFIG.preset_cpu})",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="output path used in the suggested command",
    )
    args = parser.parse_args(argv)

    if not 0 <= args.crf <= 51:
        parser.error("--crf must be between 0 and 51")
    if not args.file.is_file():
        print(f"[ERROR] File not found: {args.file}", file=sys.stderr)
        return 2

    try:
        ffprobe = find_ffprobe()
        data = probe_media(ffprobe, args.file, "-show_streams", "-show_format")
        params = extract_params(data)
    except (ToolError, ProbeError, ValueError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    output = args.output or args.file.with_name(
        f"{args.file.stem}.x265{args.file.suffix}"
    )
    command = suggest_command(params, args.file, args.crf, args.preset, output)
    detected_crf = crf_from_tags(params.encoder_options)
    bitrate = params.bit_rate // 1000 if params.bit_rate else None

    print("\n=== Stream Info ===")
    print(f"  Resolution : {params.width}x{params.height}")
    print(f"  Pixel fmt  : {params.pix_fmt}")
    print(f"  Profile    : {params.profile}")
    level_text = params.level or "unknown"
    if params.level and params.codec != "hevc":
        level_text += f" ({params.codec})"
    print(f"  Level      : {level_text}")
    print(f"  Frame rate : {params.fps}")
    if bitrate:
        print(f"  Bitrate    : ~{bitrate} kbps")
    else:
        print("  Bitrate    : unknown")
    print(f"  Encoder tag: {params.encoder or 'not embedded'}")
    print(f"  Enc options: {params.encoder_options or 'not embedded'}")
    if detected_crf is not None:
        print(
            f"  CRF in tags: {detected_crf} "
            f"(this command uses {args.crf}; pass --crf {detected_crf} to match)"
        )

    print("\n=== Suggested ffmpeg Command ===\n")
    print(shlex.join(command))
    return 0


if __name__ == "__main__":
    sys.exit(main())
