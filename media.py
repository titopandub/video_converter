#!/usr/bin/env python3
"""Shared ffmpeg/ffprobe helpers. Standard library only."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, Optional

SCRIPT_DIR = Path(__file__).resolve().parent


class ToolError(RuntimeError):
    """A required external tool (ffmpeg/ffprobe) is missing."""


class ProbeError(RuntimeError):
    """ffprobe could not read a file."""


def find_executable(name: str, hint: str = "") -> str:
    """Return the executable path from PATH, else a local ``<name>.exe``.

    Raises:
        ToolError: if neither location contains the executable.
    """
    found = shutil.which(name)
    if found:
        return found

    local = SCRIPT_DIR / f"{name}.exe"
    if local.is_file():
        return str(local)

    message = f"{name} not found on PATH and no {name}.exe next to this script"
    if hint:
        message = f"{message} ({hint})"
    raise ToolError(message)


def find_ffmpeg() -> str:
    return find_executable("ffmpeg", hint="install it with: winget install ffmpeg")


def find_ffprobe() -> str:
    return find_executable(
        "ffprobe", hint="it ships with ffmpeg, keep it next to ffmpeg"
    )


def probe_media(ffprobe: str, path: Path, *extra_args: str) -> Dict[str, Any]:
    """Run ffprobe with JSON output and return the decoded result.

    Raises:
        ProbeError: if ffprobe fails, prints nothing, or emits invalid JSON.
    """
    command = [
        ffprobe,
        "-v",
        "error",
        "-print_format",
        "json",
        *extra_args,
        str(path),
    ]
    try:
        result = subprocess.run(command, capture_output=True, text=True)
    except OSError as exc:
        raise ProbeError(f"could not run ffprobe: {exc}") from exc

    if result.returncode != 0:
        lines = [line.strip() for line in result.stderr.splitlines() if line.strip()]
        detail = lines[-1] if lines else ""
        path_prefix = f"{path}:"
        if detail.startswith(path_prefix):
            detail = detail[len(path_prefix) :].strip()
        if detail:
            raise ProbeError(f"ffprobe could not read the file: {detail}")
        raise ProbeError(f"ffprobe failed with exit code {result.returncode}")

    if not result.stdout.strip():
        raise ProbeError("ffprobe returned no data")

    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise ProbeError(f"ffprobe returned invalid JSON: {exc}") from exc


def video_stream(data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Return the first video stream from ffprobe output, if any."""
    for stream in data.get("streams") or []:
        if stream.get("codec_type") == "video":
            return stream
    return None


def video_codec(ffprobe: str, path: Path) -> Optional[str]:
    """Return the first video stream's codec name (``hevc``, ``h264``, ...).

    Returns ``None`` when the file has no video stream.
    """
    data = probe_media(
        ffprobe, path, "-select_streams", "v:0", "-show_entries", "stream=codec_name"
    )
    streams = data.get("streams") or []
    if not streams:
        return None
    return streams[0].get("codec_name")


def video_color(ffprobe: str, path: Path) -> Dict[str, Any]:
    """Return the first video stream's pixel format and color tags."""
    entries = "pix_fmt,color_range,color_space,color_transfer,color_primaries"
    data = probe_media(
        ffprobe, path, "-select_streams", "v:0", "-show_entries", f"stream={entries}"
    )
    streams = data.get("streams") or []
    return streams[0] if streams else {}


def has_nvidia() -> bool:
    """True when ``nvidia-smi`` exists and reports success."""
    try:
        result = subprocess.run(
            ["nvidia-smi"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def has_nvenc(ffmpeg: str) -> bool:
    """True when the ffmpeg build advertises the ``hevc_nvenc`` encoder."""
    try:
        result = subprocess.run(
            [ffmpeg, "-hide_banner", "-encoders"],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0 and "hevc_nvenc" in (
        result.stdout + result.stderr
    )
