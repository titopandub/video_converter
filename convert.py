#!/usr/bin/env python3
"""Convert videos to x265 (HEVC) with ffmpeg.

Batch mode scans a directory recursively and is resumable: every converted
absolute path is appended to ``converted.log`` and skipped on later runs. The
source file is replaced in place unless ``--keep-original`` is used, so treat
batch conversion as destructive.

Usage:
  python convert.py                     # batch mode, scans ROOT_DIR
  python convert.py video.mkv           # single file
  python convert.py directory_path      # batch mode on another directory
  python convert.py --dry-run           # list what would be converted
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Set, Tuple

from media import (
    ProbeError,
    ToolError,
    find_ffmpeg,
    find_ffprobe,
    has_nvenc,
    has_nvidia,
    video_codec,
    video_color,
)
from settings import DEFAULT_CONFIG, Config

CUVID_DECODERS = {
    "h264": "h264_cuvid",
    "hevc": "hevc_cuvid",
    "mpeg2video": "mpeg2_cuvid",
    "mpeg4": "mpeg4_cuvid",
    "vp9": "vp9_cuvid",
    "av1": "av1_cuvid",
}

# H.264 bitstream values for limited-range BT.709.
H264_BT709_TAGS = (
    "h264_metadata=video_full_range_flag=0:colour_primaries=1"
    ":transfer_characteristics=1:matrix_coefficients=1"
)

STDERR_TAIL_BYTES = 64 * 1024
FAILURE_LOG_LINES = 20
PROGRESS_PREFIXES = ("frame=", "size=")


@dataclass(frozen=True)
class Candidate:
    """A source file that still needs conversion."""

    path: Path
    codec: str
    retag: bool = False  # label GPU frames with the target color tags


@dataclass
class ScanResult:
    """Outcome of scanning one file or a directory tree."""

    candidates: List[Candidate] = field(default_factory=list)
    skipped_logged: int = 0
    skipped_hevc: List[Path] = field(default_factory=list)
    errors: List[Tuple[Path, str]] = field(default_factory=list)


def normalize_path(path: Path) -> str:
    """Key used in the resume log: absolute and case-normalized."""
    return os.path.normcase(str(path.resolve()))


def temp_path(src: Path) -> Path:
    """Sibling temp file, so the final replace is a rename on the same volume."""
    return src.with_name(f"{src.stem}.x265_tmp{src.suffix}")


def load_converted(log_path: Path) -> Set[str]:
    """Read resume entries; missing log means nothing has been converted yet."""
    try:
        text = log_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return set()
    return {
        os.path.normcase(line.strip()) for line in text.splitlines() if line.strip()
    }


def mark_converted(log_path: Path, path: Path) -> bool:
    """Append ``path`` to the resume log. Returns False if already recorded."""
    key = normalize_path(path)
    if log_path.exists() and key in load_converted(log_path):
        return False
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as handle:
        handle.write(key + "\n")
    return True


def log_failure(
    log_path: Path, path: Path, reason: str, details: Sequence[str] = ()
) -> None:
    """Append one failure record. Never raises: a batch must outlive its log."""
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    lines = [f"[{stamp}] {path}", f"  reason: {reason}"]
    lines += [f"  ffmpeg: {line}" for line in details]
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8", errors="replace") as handle:
            handle.write("\n".join(lines) + "\n\n")
    except OSError as exc:
        print(f"[WARN] Could not update {log_path}: {exc}", file=sys.stderr)


def error_lines(stderr_tail: bytes) -> List[str]:
    """Last meaningful ffmpeg lines, without blank lines and progress updates."""
    lines = [
        line.strip()
        for line in stderr_tail.decode("utf-8", errors="replace").splitlines()
    ]
    return [
        line for line in lines if line and not line.startswith(PROGRESS_PREFIXES)
    ][-FAILURE_LOG_LINES:]


def run_ffmpeg(command: Sequence[str]) -> Tuple[int, List[str]]:
    """Run ffmpeg, echoing stderr live. Returns the exit code and error lines."""
    tail = b""
    sys.stderr.flush()
    with subprocess.Popen(command, stderr=subprocess.PIPE) as process:
        try:
            # read1 returns whatever is available, so progress stays live.
            while chunk := process.stderr.read1(4096):
                sys.stderr.buffer.write(chunk)
                sys.stderr.buffer.flush()
                tail = (tail + chunk)[-STDERR_TAIL_BYTES:]
            returncode = process.wait()
        except BaseException:
            process.kill()  # release the temp file before the caller removes it
            raise
    return returncode, error_lines(tail)


def needs_no_color_conversion(cfg: Config, stream: Dict[str, Any]) -> bool:
    """True for 8-bit video whose color tags are missing or already the target.

    Only these can be relabelled safely: ``setparams`` changes the tags, not the
    pixels, so full-range or BT.601/BT.2020 video would get wrong colors.
    """
    if stream.get("pix_fmt") != "yuv420p":
        return False
    targets = {
        "color_range": cfg.color_range,
        "color_space": cfg.colorspace,
        "color_transfer": cfg.color_trc,
        "color_primaries": cfg.color_primaries,
    }
    return all(
        stream.get(key) in (None, "unknown", target)
        for key, target in targets.items()
    )


def with_retag(
    cfg: Config, ffprobe: str, candidate: Candidate, use_gpu: bool
) -> Candidate:
    """Mark GPU candidates whose frames can be relabelled without conversion."""
    if not use_gpu:
        return candidate
    try:
        stream = video_color(ffprobe, candidate.path)
    except ProbeError:
        return candidate
    return replace(candidate, retag=needs_no_color_conversion(cfg, stream))


def build_command(
    cfg: Config,
    ffmpeg: str,
    src: Path,
    tmp: Path,
    use_gpu: bool,
    source_codec: str,
    retag: bool = False,
) -> List[str]:
    """Build the ffmpeg argument list for one conversion."""
    color_flags = [
        "-color_range",
        cfg.color_range,
        "-colorspace",
        cfg.colorspace,
        "-color_trc",
        cfg.color_trc,
        "-color_primaries",
        cfg.color_primaries,
    ]

    command = [ffmpeg, "-hide_banner", "-loglevel", "info"]

    if use_gpu:
        cuvid = CUVID_DECODERS.get(source_codec)
        if cuvid:
            command += [
                "-hwaccel",
                "cuda",
                "-hwaccel_output_format",
                "cuda",
                "-c:v",
                cuvid,
            ]
        else:
            command += ["-hwaccel", "cuda"]

        target_is_bt709 = cfg.color_range == "tv" and (
            cfg.colorspace == cfg.color_trc == cfg.color_primaries == "bt709"
        )
        if retag and source_codec == "h264" and target_is_bt709:
            # Tags that change mid-file make ffmpeg rebuild the filter graph,
            # which fails on GPU frames. Make them constant before decoding.
            command += ["-bsf:v", H264_BT709_TAGS]

        video_filter = f"scale_cuda=w=iw:h=ih:format={cfg.gpu_pix_fmt}"
        if retag:
            # Without matching tags, color_flags make ffmpeg insert a software
            # scaler after scale_cuda, which cannot read GPU frames.
            video_filter = (
                f"setparams=range={cfg.color_range}:colorspace={cfg.colorspace}"
                f":color_trc={cfg.color_trc}:color_primaries={cfg.color_primaries},"
                + video_filter
            )

        command += ["-i", str(src)]
        command += [
            "-vf",
            video_filter,
            "-c:v",
            "hevc_nvenc",
            "-rc",
            "vbr",
            "-cq",
            str(cfg.cq),
            "-preset",
            cfg.preset_gpu,
            "-profile:v",
            cfg.profile,
            "-level:v",
            cfg.level,
            "-aq-strength",
            "8",
            "-tag:v",
            "hvc1",
            *color_flags,
        ]
    else:
        command += ["-i", str(src)]
        command += [
            "-c:v",
            "libx265",
            "-crf",
            str(cfg.crf),
            "-preset",
            cfg.preset_cpu,
            "-profile:v",
            cfg.profile,
            "-pix_fmt",
            cfg.pix_fmt,
            "-level:v",
            cfg.level,
            "-tag:v",
            "hvc1",
            *color_flags,
        ]

    command += [
        "-c:a",
        cfg.audio_codec,
        "-c:s",
        cfg.subtitle_codec,
        "-y",
        str(tmp),
    ]
    return command


def _remove_temp(tmp: Path) -> None:
    try:
        tmp.unlink(missing_ok=True)
    except OSError as exc:
        print(f"[WARN] Could not remove temp file {tmp}: {exc}", file=sys.stderr)


def _install_result(cfg: Config, src: Path, tmp: Path) -> None:
    """Move the finished temp file into place, optionally keeping a backup."""
    if not cfg.keep_original:
        tmp.replace(src)
        return

    backup = src.with_name(src.name + ".original")
    if backup.exists():
        raise FileExistsError(f"backup already exists: {backup}")

    src.replace(backup)
    try:
        tmp.replace(src)
    except OSError:
        backup.replace(src)  # put the original back
        raise


def convert_one(
    cfg: Config, ffmpeg: str, candidate: Candidate, use_gpu: bool
) -> bool:
    """Convert one file. Returns True on success and always cleans up temp files."""
    src = candidate.path
    tmp = temp_path(src)
    command = build_command(
        cfg, ffmpeg, src, tmp, use_gpu, candidate.codec, candidate.retag
    )

    print(f"\nCommand: {' '.join(command)}")
    print(f"\n[CONVERTING] {src}")

    try:
        returncode, details = run_ffmpeg(command)
    except KeyboardInterrupt:
        print("\n[STOPPED]")
        _remove_temp(tmp)
        raise
    except OSError as exc:
        print(f"[FAILED] {src} — could not run ffmpeg: {exc}", file=sys.stderr)
        log_failure(cfg.failure_log, src, f"could not run ffmpeg: {exc}")
        _remove_temp(tmp)
        return False

    if returncode != 0:
        print(f"[FAILED] {src} (ffmpeg exited with {returncode})")
        log_failure(
            cfg.failure_log, src, f"ffmpeg exited with {returncode}", details
        )
        _remove_temp(tmp)
        return False

    try:
        _install_result(cfg, src, tmp)
    except OSError as exc:
        print(f"[FAILED] {src} — could not replace source: {exc}", file=sys.stderr)
        log_failure(cfg.failure_log, src, f"could not replace source: {exc}")
        _remove_temp(tmp)
        return False

    if cfg.keep_original:
        print(f"[DONE] {src}  (original -> {src.name}.original)")
    else:
        print(f"[DONE] {src}")

    try:
        mark_converted(cfg.progress_log, src)
    except OSError as exc:
        print(
            f"[WARN] Converted, but could not update {cfg.progress_log}: {exc}",
            file=sys.stderr,
        )
    return True


def scan_paths(
    paths: Iterable[Path],
    cfg: Config,
    converted: Set[str],
    probe_codec: Callable[[Path], Optional[str]],
) -> ScanResult:
    """Classify paths into candidates, skips, and probe errors."""
    result = ScanResult()
    for path in paths:
        if not path.is_file():
            continue
        if path.suffix.lower() not in cfg.video_extensions:
            continue
        if ".x265_tmp" in path.name:
            continue
        if normalize_path(path) in converted:
            result.skipped_logged += 1
            continue

        try:
            codec = probe_codec(path)
        except ProbeError as exc:
            result.errors.append((path, str(exc)))
            continue

        if not codec:
            result.errors.append((path, "no video stream found"))
        elif codec == "hevc":
            result.skipped_hevc.append(path)
        else:
            result.candidates.append(Candidate(path, codec))
    return result


def find_temp_files(root: Path) -> List[Path]:
    """Stale temp files left behind by a crash or forced shutdown."""
    return sorted(path for path in root.rglob("*.x265_tmp*") if path.is_file())


def clean_temps(root: Path) -> int:
    """Delete stale temp files under ``root``. Returns a process exit code."""
    if not root.exists():
        print(f"[ERROR] Directory not found: {root}", file=sys.stderr)
        return 2

    removed = 0
    for tmp in find_temp_files(root):
        try:
            tmp.unlink()
        except OSError as exc:
            print(f"[WARN] Could not remove {tmp}: {exc}", file=sys.stderr)
            continue
        removed += 1
        print(f"[CLEANUP] Removed {tmp}")
    print(f"[CLEANUP] {removed} temp file(s) removed")
    return 0


def resolve_encoder(cfg: Config, ffmpeg: str) -> Tuple[bool, str]:
    """Decide between NVENC and libx265, falling back to CPU when GPU is unusable."""
    if not cfg.use_gpu:
        return False, "libx265 (CPU) - forced by --no-gpu"
    if not has_nvidia():
        return False, "libx265 (CPU) - no NVIDIA GPU detected"
    if not has_nvenc(ffmpeg):
        return False, "libx265 (CPU) - this ffmpeg build has no hevc_nvenc"
    return True, "hevc_nvenc (GPU)"


def print_failures(cfg: Config, failed: Sequence[Path]) -> None:
    """List failed files at the end of a batch and point to the details."""
    if not failed:
        return
    print("Failed files:")
    for path in failed:
        print(f"  {path}")
    print(f"Details: {cfg.failure_log}")


def print_settings(
    cfg: Config, encoder: str, target: Optional[Path], dry_run: bool
) -> None:
    print(f"Encoder   : {encoder}")
    print(f"Quality   : CRF {cfg.crf} (CPU) / CQ {cfg.cq} (GPU)")
    print(f"Presets   : {cfg.preset_cpu} (CPU) / {cfg.preset_gpu} (GPU)")
    print(
        f"Profile   : {cfg.profile}, level {cfg.level}, "
        f"{cfg.pix_fmt} (CPU) / {cfg.gpu_pix_fmt} (GPU)"
    )
    print(f"Color     : {cfg.colorspace}, range={cfg.color_range}")
    print(
        "Original  : "
        + ("kept as *.original" if cfg.keep_original else "overwritten in-place")
    )
    print(f"Resume log: {cfg.progress_log}")
    print(f"Fail log  : {cfg.failure_log}")
    print(f"Target    : {target or cfg.root_dir}")
    if dry_run:
        print("Mode      : DRY RUN (nothing will be converted)")


def build_config(args: argparse.Namespace) -> Config:
    overrides = {
        "cq": args.cq,
        "crf": args.crf,
        "preset_gpu": args.preset_gpu,
        "preset_cpu": args.preset_cpu,
        "use_gpu": DEFAULT_CONFIG.use_gpu and not args.no_gpu,
        "keep_original": DEFAULT_CONFIG.keep_original or args.keep_original,
    }
    if args.log:
        overrides["progress_log"] = args.log.expanduser().resolve()
    return replace(DEFAULT_CONFIG, **overrides)


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="convert.py",
        description="Convert videos to x265 (HEVC). Batch mode is resumable.",
        epilog="The source file is overwritten unless --keep-original is given.",
    )
    parser.add_argument(
        "target",
        nargs="?",
        help="video file or directory (default: ROOT_DIR from settings.py)",
    )
    parser.add_argument(
        "--crf",
        type=int,
        default=DEFAULT_CONFIG.crf,
        help=f"libx265 quality (default: {DEFAULT_CONFIG.crf})",
    )
    parser.add_argument(
        "--cq",
        type=int,
        default=DEFAULT_CONFIG.cq,
        help=f"NVENC quality (default: {DEFAULT_CONFIG.cq})",
    )
    parser.add_argument(
        "--preset-cpu",
        default=DEFAULT_CONFIG.preset_cpu,
        help=f"libx265 preset (default: {DEFAULT_CONFIG.preset_cpu})",
    )
    parser.add_argument(
        "--preset-gpu",
        default=DEFAULT_CONFIG.preset_gpu,
        help=f"NVENC preset (default: {DEFAULT_CONFIG.preset_gpu})",
    )
    parser.add_argument(
        "--keep-original",
        action="store_true",
        help="rename the original to <name>.original instead of overwriting it",
    )
    parser.add_argument(
        "--no-gpu",
        action="store_true",
        help="force CPU encoding even when NVENC is available",
    )
    parser.add_argument(
        "--log",
        type=Path,
        help=f"resume log path (default: {DEFAULT_CONFIG.progress_log})",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="scan and list files without converting anything",
    )
    parser.add_argument(
        "--clean-temps",
        action="store_true",
        help="delete stale *.x265_tmp* files under the target and exit",
    )
    args = parser.parse_args(argv)

    for flag in ("crf", "cq"):
        value = getattr(args, flag)
        if not 0 <= value <= 51:
            parser.error(f"--{flag} must be between 0 and 51")
    return args


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    cfg = build_config(args)

    target: Optional[Path] = None
    if args.target:
        target = Path(args.target).expanduser().resolve()
        if not target.exists():
            print(f"[ERROR] Not found: {target}", file=sys.stderr)
            return 2

    if args.clean_temps:
        if target is None:
            cleanup_root = cfg.root_dir
        elif target.is_file():
            cleanup_root = target.parent
        else:
            cleanup_root = target
        return clean_temps(cleanup_root)

    try:
        ffmpeg = find_ffmpeg()
        ffprobe = find_ffprobe()
    except ToolError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 2

    use_gpu, encoder = resolve_encoder(cfg, ffmpeg)
    print_settings(cfg, encoder, target, args.dry_run)

    try:
        converted = load_converted(cfg.progress_log)
    except OSError as exc:
        print(
            f"[ERROR] Could not read resume log {cfg.progress_log}: {exc}",
            file=sys.stderr,
        )
        return 2

    def probe(path: Path) -> Optional[str]:
        return video_codec(ffprobe, path)

    # --- Single file mode ---
    if target is not None and target.is_file():
        if target.suffix.lower() not in cfg.video_extensions:
            print(f"[ERROR] Unsupported extension: {target.suffix}", file=sys.stderr)
            return 2

        result = scan_paths([target], cfg, converted, probe)
        for path, message in result.errors:
            print(f"[ERROR] {path}: {message}", file=sys.stderr)
            if not args.dry_run:
                log_failure(cfg.failure_log, path, message)
        if result.errors:
            return 1
        if not result.candidates:
            print("[SKIP] Already converted" if result.skipped_logged else "[SKIP] Already x265")
            return 0

        candidate = result.candidates[0]
        if args.dry_run:
            print(f"[DRY RUN] Would convert: {candidate.path} ({candidate.codec})")
            return 0
        candidate = with_retag(cfg, ffprobe, candidate, use_gpu)
        return 0 if convert_one(cfg, ffmpeg, candidate, use_gpu) else 1

    # --- Batch mode ---
    root = target if target is not None else cfg.root_dir
    if not root.is_dir():
        print(f"[ERROR] Not a directory: {root}", file=sys.stderr)
        return 2

    stale = find_temp_files(root)
    if stale:
        print(
            f"[WARN] {len(stale)} stale temp file(s) under {root}; "
            "rerun with --clean-temps to remove them",
            file=sys.stderr,
        )

    result = scan_paths(sorted(root.rglob("*")), cfg, converted, probe)
    for path in result.skipped_hevc:
        print(f"[SKIP] Already x265: {path.name}")
    for path, message in result.errors:
        print(f"[WARN] {path}: {message}", file=sys.stderr)
        if not args.dry_run:
            log_failure(cfg.failure_log, path, message)

    total = len(result.candidates)
    print(f"Scanning : {root}")
    print(
        f"Found    : {total} unconverted file(s)  "
        f"({result.skipped_logged} already logged, "
        f"{len(result.skipped_hevc)} already x265)\n"
    )

    if args.dry_run:
        for candidate in result.candidates:
            print(f"[DRY RUN] Would convert: {candidate.path} ({candidate.codec})")
        return 0

    unprobed = [path for path, _ in result.errors]
    if not result.candidates:
        print("Nothing to convert.")
        print_failures(cfg, unprobed)
        return 1 if result.errors else 0

    converted_count = 0
    failed: List[Path] = []
    try:
        for index, candidate in enumerate(result.candidates, 1):
            print(f"[{index}/{total}]", end=" ")
            candidate = with_retag(cfg, ffprobe, candidate, use_gpu)
            if convert_one(cfg, ffmpeg, candidate, use_gpu):
                converted_count += 1
            else:
                failed.append(candidate.path)
            if cfg.sleep_between_files > 0:
                time.sleep(cfg.sleep_between_files)
    except KeyboardInterrupt:
        print("\n[STOPPED] Interrupted; current temp file removed.")
        print_failures(cfg, unprobed + failed)
        return 130

    print(f"\nSummary: {converted_count} converted, {len(failed)} failed")
    if result.errors:
        print(f"[WARN] {len(result.errors)} file(s) could not be probed", file=sys.stderr)
    print_failures(cfg, unprobed + failed)
    return 1 if failed or result.errors else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
