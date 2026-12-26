#!/usr/bin/env python3
"""Project defaults for the x265 conversion tools.

Edit ``DEFAULT_CONFIG`` to change the defaults for every CLI. Individual flags
(``--crf``, ``--cq``, ``--no-gpu``, ...) override these values for one run.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent

VIDEO_EXTENSIONS = frozenset(
    {".mp4", ".mkv", ".avi", ".mov", ".m4v", ".ts", ".wmv", ".flv"}
)


@dataclass(frozen=True)
class Config:
    """Immutable conversion settings, shared by every command-line tool."""

    root_dir: Path = Path(r"D:\East\Temporary")
    progress_log: Path = SCRIPT_DIR / "converted.log"
    failure_log: Path = SCRIPT_DIR / "failed.log"
    video_extensions: frozenset[str] = VIDEO_EXTENSIONS

    use_gpu: bool = True
    keep_original: bool = False

    crf: int = 35
    cq: int = 32
    preset_cpu: str = "slow"
    preset_gpu: str = "p5"

    pix_fmt: str = "yuv420p"
    gpu_pix_fmt: str = "nv12"
    profile: str = "main"
    level: str = "5.1"

    color_range: str = "tv"
    colorspace: str = "bt709"
    color_trc: str = "bt709"
    color_primaries: str = "bt709"

    audio_codec: str = "copy"
    subtitle_codec: str = "copy"
    sleep_between_files: float = 0.0

    def with_overrides(self, **overrides: object) -> "Config":
        """Return a copy with selected fields replaced."""
        return replace(self, **overrides)


DEFAULT_CONFIG = Config()
