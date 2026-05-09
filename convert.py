#!/usr/bin/env python3
"""
x265 batch converter - resumable, Windows-compatible, NVENC-aware
Usage:
  python convert.py                  # batch mode, scans ROOT_DIR
  python convert.py video.mkv        # single file mode
  python convert.py directory_path
"""

import argparse
import json
import subprocess
import sys
import time
import shutil
from pathlib import Path

# --- CONFIG ---
ROOT_DIR = Path(r"D:\East\Temporary")
PROGRESS_LOG = Path("./converted.log")
VIDEO_EXTENSIONS = {".mp4", ".mkv", ".avi", ".mov", ".m4v", ".ts", ".wmv", ".flv"}

USE_GPU = True
KEEP_ORIGINAL = False

CRF             = 35
CQ              = 32
PRESET_CPU      = "slow"
PRESET_GPU      = "p5"
PIX_FMT         = "yuv420p"
PROFILE         = "main"
LEVEL           = "5.1"
COLOR_RANGE     = "tv"
COLORSPACE      = "bt709"
COLOR_TRC       = "bt709"
COLOR_PRIMARIES = "bt709"
AUDIO           = "copy"
SLEEP_BETWEEN_FILES = 0
# --------------

def find_ffmpeg() -> str:
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        return ffmpeg
    local = Path(__file__).parent / "ffmpeg.exe"
    if local.exists():
        return str(local)
    raise FileNotFoundError("ffmpeg not found. Install via: winget install ffmpeg")

def find_ffprobe() -> str:
    ffprobe = shutil.which("ffprobe")
    if ffprobe:
        return ffprobe
    local = Path(__file__).parent / "ffprobe.exe"
    if local.exists():
        return str(local)
    raise FileNotFoundError("ffprobe not found — it ships with ffmpeg, should be in the same folder")

def has_nvidia() -> bool:
    try:
        result = subprocess.run(["nvidia-smi"], capture_output=True, timeout=5)
        return result.returncode == 0
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False

def load_converted() -> set[str]:
    if not PROGRESS_LOG.exists():
        return set()
    return set(PROGRESS_LOG.read_text(encoding="utf-8").splitlines())

def mark_converted(path: Path):
    with PROGRESS_LOG.open("a", encoding="utf-8") as f:
        f.write(str(path.resolve()) + "\n")

def get_video_codec(ffprobe: str, path: Path) -> str:
    result = subprocess.run([
        ffprobe, "-v", "quiet",
        "-select_streams", "v:0",
        "-show_entries", "stream=codec_name",
        "-print_format", "json",
        str(path)
    ], capture_output=True, text=True)
    data = json.loads(result.stdout)
    if "streams" not in data or len(data["streams"]) == 0:
        raise ValueError(f"No video stream found in {path}")
    return data["streams"][0]["codec_name"]  # "hevc", "h264", "mpeg2video", etc.

def get_videos(root: Path, converted: set[str], ffprobe: str) -> list[Path]:
    videos = []
    for p in sorted(root.rglob("*")):
        if p.suffix.lower() not in VIDEO_EXTENSIONS:
            continue
        if str(p.resolve()) in converted:
            continue
        if ".x265_tmp" in p.name:
            continue
        codec = get_video_codec(ffprobe, p)
        if codec == "hevc":
            print(f"[SKIP] Already x265: {p.name}")
            continue
        videos.append((p, codec))
    return videos

COLOR_FLAGS = [
    "-color_range",     COLOR_RANGE,
    "-colorspace",      COLORSPACE,
    "-color_trc",       COLOR_TRC,
    "-color_primaries", COLOR_PRIMARIES,
]

CUVID_DECODERS = {
    "h264":       "h264_cuvid",
    "hevc":       "hevc_cuvid",
    "mpeg2video": "mpeg2_cuvid",
    "mpeg4":      "mpeg4_cuvid",
    "vp9":        "vp9_cuvid",
    "av1":        "av1_cuvid",
}

def build_cmd(ffmpeg: str, src: Path, tmp: Path, use_gpu: bool, src_codec: str = "h264") -> list[str]:
    base = [ffmpeg, "-hide_banner", "-loglevel", "info"]

    # Remove COLOR_FLAGS from GPU path, use vf filter instead
    if use_gpu:
        cuvid = CUVID_DECODERS.get(src_codec)
        if cuvid:
            base += [
                "-hwaccel", "cuda",
                "-hwaccel_output_format", "cuda",
                "-c:v", cuvid,
            ]
        else:
            base += ["-hwaccel", "cuda"]

        encode = [
            "-vf", "scale_cuda=w=iw:h=ih:format=nv12",   # ← handles format on GPU, replaces COLOR_FLAGS
            # "-vf", "hwupload_cuda",
            "-c:v", "hevc_nvenc",
            "-rc", "vbr",
            "-cq", str(CQ),
            "-preset", PRESET_GPU,
            "-profile:v", PROFILE,
            "-level:v", LEVEL,
            "-spatial_aq", "1",
            "-aq-strength", "8",
            "-tag:v", "hvc1",
        ]
    else:
        encode = [
            "-c:v", "libx265",
            "-crf", str(CRF),
            "-preset", PRESET_CPU,
            "-profile:v", PROFILE,
            "-pix_fmt", PIX_FMT,
            "-level:v", LEVEL,
            "-tag:v", "hvc1",
        ]

    base += ["-i", str(src)]
    color = [] if use_gpu else COLOR_FLAGS
    return base + encode + color + ["-c:a", AUDIO, "-c:s", "copy", "-y", str(tmp)]

def convert(ffmpeg: str, src: Path, use_gpu: bool, src_codec: str = "h264") -> bool:
    tmp = src.with_name(src.stem + ".x265_tmp" + src.suffix)

    cmd = build_cmd(ffmpeg, src, tmp, use_gpu, src_codec)
    print(f"\nCommand: {' '.join(cmd)}")
    print(f"\n[CONVERTING] {src}")
    result = subprocess.run(cmd)

    if result.returncode != 0:
        print(f"[FAILED] {src} — cleaning up temp")
        tmp.unlink(missing_ok=True)
        return False

    if KEEP_ORIGINAL:
        backup = src.with_suffix(src.suffix + ".original")
        src.rename(backup)
        tmp.rename(src)
        print(f"[DONE] {src}  (original → {backup.name})")
    else:
        tmp.replace(src)
        print(f"[DONE] {src}")

    mark_converted(src)
    return True

def cleanup_temps(root: Path):
    for tmp in root.rglob("*.x265_tmp*"):
        tmp.unlink(missing_ok=True)
        print(f"[CLEANUP] Removed {tmp.name}")

def print_settings(encoder: str):
    print(f"Encoder  : {encoder}")
    print(f"Profile  : {PROFILE}, {PIX_FMT}, level {LEVEL}")
    print(f"Color    : {COLORSPACE}, range={COLOR_RANGE}")
    print(f"Quality  : CRF {CRF} (CPU) / CQ {CQ} (GPU)")
    print(f"Original : {'kept as .original' if KEEP_ORIGINAL else 'overwritten in-place'}")

def main():
    global CQ, CRF, PRESET_GPU, PRESET_CPU, KEEP_ORIGINAL, USE_GPU
    parser = argparse.ArgumentParser(description="Convert video(s) to x265")
    parser.add_argument("target", nargs="?", help="File or directory (omit to use ROOT_DIR)")
    parser.add_argument("--cq",         type=int, default=CQ,           help=f"GPU quality CQ (default: {CQ})")
    parser.add_argument("--crf",        type=int, default=CRF,          help=f"CPU quality CRF (default: {CRF})")
    parser.add_argument("--preset-gpu", default=PRESET_GPU,             help=f"NVENC preset (default: {PRESET_GPU})")
    parser.add_argument("--preset-cpu", default=PRESET_CPU,             help=f"libx265 preset (default: {PRESET_CPU})")
    parser.add_argument("--keep-original", action="store_true",         default=KEEP_ORIGINAL)
    parser.add_argument("--no-gpu",     action="store_true",            help="Force CPU encoding")
    args = parser.parse_args()

    # Override config with CLI args
    CQ            = args.cq
    CRF           = args.crf
    PRESET_GPU    = args.preset_gpu
    PRESET_CPU    = args.preset_cpu
    KEEP_ORIGINAL = args.keep_original
    USE_GPU       = USE_GPU and not args.no_gpu

    ffmpeg  = find_ffmpeg()
    ffprobe = find_ffprobe()
    gpu_available = has_nvidia() and USE_GPU
    encoder = "hevc_nvenc (GPU)" if gpu_available else "libx265 (CPU)"
    print_settings(encoder)

    target = Path(args.target).resolve() if args.target else None

    # --- Single file mode ---
    if target and target.is_file():
        if target.suffix.lower() not in VIDEO_EXTENSIONS:
            print(f"[ERROR] Unsupported extension: {target.suffix}")
            sys.exit(1)
        converted = load_converted()
        if str(target) in converted:
            print(f"[SKIP] Already converted: {target}")
            sys.exit(0)
        try:
            codec = get_video_codec(ffprobe, target)
            print(f"Detected codec: {codec}")
            convert(ffmpeg, target, gpu_available, codec)
        except KeyboardInterrupt:
            print("\n[STOPPED]")
            for tmp in target.parent.glob("*.x265_tmp*"):
                tmp.unlink(missing_ok=True)
        return

    # --- Batch mode ---
    root = target if (target and target.is_dir()) else ROOT_DIR
    if not root.exists():
        print(f"[ERROR] Directory not found: {root}")
        sys.exit(1)

    converted = load_converted()
    videos = get_videos(root, converted, ffprobe)
    total = len(videos)
    print(f"Scanning : {root}")
    print(f"Found    : {total} unconverted file(s)  ({len(converted)} already done)\n")

    for i, (video, codec) in enumerate(videos, 1):
        print(f"[{i}/{total}]", end=" ")
        try:
            convert(ffmpeg, video, gpu_available, codec)
            if SLEEP_BETWEEN_FILES > 0:
                time.sleep(SLEEP_BETWEEN_FILES)
        except KeyboardInterrupt:
            print("\n\n[STOPPED] Cleaning up partial temp files...")
            cleanup_temps(root)
            sys.exit(0)

    print("\n\nAll done!")

if __name__ == "__main__":
    main()
