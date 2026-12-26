#!/usr/bin/env python3
"""lada_local — batch driver for Lada (BasicVSR++) on a Pascal GPU.

Lada's own CLI handles one file or one directory. This wraps it for the things
that actually bite on a 6-year-old card doing 20-hour jobs:

  check    verify the install, the GPU, the model weights, free temp space,
           and warn about encoder presets your GPU cannot do
  bench    time a real 60-second slice and store a throughput figure
  run      queue many files with resume, per-file logs, and a live ETA
  status   summarise what has been done so far

Windows-friendly: plain Python 3.9+, no shell scripts. Run it from the folder
that contains lada-cli (or pass --lada).

    python lada_local.py check
    python lada_local.py bench --file sample.mp4
    python lada_local.py run "D:/vids/*.mp4" --tmp E:/tmp
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

VERSION = "1.0"

# Lada's shipped NVENC "hevc-nvidia-gpu-*" presets pass "-bf 3 -b_ref_mode middle".
# Pascal has NV_ENC_CAPS_NUM_MAX_BFRAMES = 0, so those presets fail on a 1080 Ti.
# This is the same intent without B-frames.
PASCAL_SAFE_ENCODER = "hevc_nvenc"
PASCAL_SAFE_OPTIONS = "-preset p7 -rc constqp -qp 20 -spatial_aq 1 -aq-strength 6 -rc-lookahead 32"

MODEL_FILES = {
    "detection": [
        "lada_mosaic_detection_model_v4_fast.pt",
        "lada_mosaic_detection_model_v4_accurate.pt",
    ],
    "restoration": ["lada_mosaic_restoration_model_generic_v1.2.pth"],
}


def log(msg: str) -> None:
    print(f"[lada-local] {msg}", flush=True)


def human_time(seconds: float) -> str:
    seconds = max(0, int(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}h{m:02d}m" if h else f"{m}m{s:02d}s"


def lada_bin(args) -> str:
    if args.lada:
        return str(Path(args.lada))
    found = shutil.which("lada-cli")
    if found:
        return found
    for cand in (Path(".venv/Scripts/lada-cli.exe"), Path(".venv/bin/lada-cli")):
        if cand.exists():
            return str(cand)
    sys.exit("error: lada-cli not found. Activate the venv, or pass --lada PATH.")


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, text=True, **kw)


# ------------------------------------------------------------------ check ---
def cmd_check(args) -> None:
    ok = True
    exe = lada_bin(args)
    log(f"lada-cli: {exe}")
    v = run([exe, "--version"], capture_output=True)
    log(f"version: {(v.stdout or v.stderr).strip() or '?'}")

    dev = run([exe, "--list-devices"], capture_output=True)
    devices = ((dev.stdout or "") + (dev.stderr or "")).strip()
    print(devices or "(no device list)")
    if not re.search(r"cuda", devices, re.I):
        log("WARNING: no CUDA device reported — torch may be a CPU-only build")
        ok = False

    weights = Path(args.weights_dir)
    missing = []
    for group in MODEL_FILES.values():
        for f in group:
            if not (weights / f).exists():
                missing.append(f)
    if missing:
        ok = False
        log(f"missing model weights in {weights.resolve()}:")
        for f in missing:
            print(f"    {f}")
        print("\n  download them with (PowerShell, inside the venv folder):")
        for f in [*MODEL_FILES["detection"], *MODEL_FILES["restoration"]]:
            print(f'    Invoke-WebRequest "https://huggingface.co/ladaapp/lada/resolve/main/{f}?download=true" '
                  f'-OutFile ".\\{weights}\\{f}"')
    else:
        log(f"model weights: all {sum(len(v) for v in MODEL_FILES.values())} present in {weights.resolve()}")

    tmp = Path(args.tmp)
    try:
        free_gb = shutil.disk_usage(tmp).free / 1e9
        log(f"temp space at {tmp}: {free_gb:.0f} GB free")
        if free_gb < 60:
            log("WARNING: Lada writes temporary video files; under 60GB free is tight for a 2h 1080p title")
            ok = False
    except OSError as e:
        log(f"WARNING: temp dir unusable: {e}")
        ok = False

    presets = run([exe, "--list-encoding-presets"], capture_output=True)
    text = (presets.stdout or "") + (presets.stderr or "")
    if "hevc-nvidia-gpu" in text:
        log("note: lada ships hevc-nvidia-gpu-* presets that use HEVC B-frames.")
        log("      Pascal cannot do HEVC B-frames — this script defaults to a B-frame-free command instead.")

    log("OK — ready to run" if ok else "issues above need fixing before a long batch")
    sys.exit(0 if ok else 1)


# ------------------------------------------------------------------ bench ---
def cmd_bench(args) -> None:
    exe = lada_bin(args)
    src = Path(args.file)
    if not src.is_file():
        sys.exit(f"error: no such file: {src}")
    work = Path(args.state_dir)
    work.mkdir(parents=True, exist_ok=True)
    clip = work / "bench-clip.mp4"

    log(f"cutting {args.seconds}s slice for the benchmark")
    cut = run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(src),
               "-t", str(args.seconds), "-c", "copy", str(clip)])
    if cut.returncode != 0:
        sys.exit("error: ffmpeg not found or slice failed — install ffmpeg, or use --file with a short clip")

    cmd = [exe, "--input", str(clip), "--output", str(work / "bench-out.mp4"),
           "--no-fp16", "--temporary-directory", str(args.tmp),
           "--mosaic-restoration-model", args.restoration_model,
           "--mosaic-detection-model", args.detection_model]
    cmd += encoder_args(args)

    log("running Lada on the slice — this is the real throughput, not an estimate")
    t0 = time.time()
    r = run(cmd)
    elapsed = time.time() - t0
    if r.returncode != 0:
        sys.exit("error: benchmark run failed — check the encoder arguments first")
    spf = elapsed / args.seconds
    data = {"seconds_of_video": args.seconds, "wall_seconds": round(elapsed, 1),
            "rate_x_realtime": round(args.seconds / elapsed, 3),
            "seconds_per_second_of_video": round(spf, 3),
            "preset": args.encoder or args.preset, "measured_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
    (work / "bench.json").write_text(json.dumps(data, indent=2))
    log(f"{args.seconds}s of video took {elapsed:.0f}s → {data['rate_x_realtime']}x realtime")
    log(f"a 2h title would take ≈ {human_time(7200 * spf)} on this card")
    log(f"saved {work / 'bench.json'}")


# -------------------------------------------------------------------- run ---
def encoder_args(args) -> list[str]:
    """Pascal-safe by default; --preset switches to one of Lada's presets."""
    if args.preset:
        return ["--encoding-preset", args.preset]
    return ["--encoder", args.encoder, "--encoder-options", args.encoder_options]


def collect(args) -> list[Path]:
    files: list[Path] = []
    for raw in args.inputs:
        p = Path(raw)
        if p.is_dir():
            files += sorted(x for x in p.rglob("*") if x.suffix.lower() in args.ext)
        elif p.is_file():
            files.append(p)
        else:
            log(f"skip (not found): {raw}")
    seen, out = set(), []
    for f in files:
        if f.resolve() not in seen:
            seen.add(f.resolve())
            out.append(f)
    return out


def output_for(src: Path, args) -> Path:
    out_dir = Path(args.out_dir)
    if args.flat:
        return out_dir / f"{src.stem}.restored.mp4"
    return out_dir / src.parent.name / f"{src.stem}.restored.mp4"


def cmd_run(args) -> None:
    exe = lada_bin(args)
    files = collect(args)
    if not files:
        sys.exit("error: nothing to do — check the input paths/globs")
    bench = Path(args.state_dir) / "bench.json"
    rate = None
    if bench.exists() and not args.no_eta:
        rate = json.loads(bench.read_text()).get("seconds_per_second_of_video") or None
        if rate:
            log(f"ETA baseline from bench: {1 / rate:.2f}x realtime")

    manifest_path = Path(args.state_dir) / "manifest.jsonl"
    Path(args.state_dir).mkdir(parents=True, exist_ok=True)
    log_dir = Path(args.state_dir) / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)

    done, skipped, failed = 0, 0, 0
    total_work = 0.0
    t_start = time.time()

    for i, src in enumerate(files, 1):
        dst = output_for(src, args)
        if dst.exists() and dst.stat().st_size > 0 and not args.force:
            skipped += 1
            log(f"[{i}/{len(files)}] skip (done): {dst.name}")
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        log(f"[{i}/{len(files)}] {src.name} → {dst}")

        cmd = [exe, "--input", str(src), "--output", str(dst),
               "--no-fp16",
               "--temporary-directory", str(args.tmp),
               "--mosaic-restoration-model", args.restoration_model,
               "--mosaic-detection-model", args.detection_model,
               "--max-clip-length", str(args.max_clip_length)]
        if args.detect_face_mosaics:
            cmd.append("--detect-face-mosaics")
        cmd += encoder_args(args)
        if args.extra:
            cmd += args.extra

        logfile = log_dir / f"{src.stem}.log"
        t0 = time.time()
        with logfile.open("w", encoding="utf-8", errors="replace") as fh:
            r = run(cmd, stdout=fh, stderr=subprocess.STDOUT)
        elapsed = time.time() - t0
        total_work += elapsed
        rec = {"file": str(src), "output": str(dst), "exit": r.returncode,
               "wall_seconds": round(elapsed, 1),
               "ok": r.returncode == 0 and dst.exists() and dst.stat().st_size > 0,
               "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
        with manifest_path.open("a", encoding="utf-8") as mh:
            mh.write(json.dumps(rec) + "\n")

        if rec["ok"]:
            done += 1
            log(f"    done in {human_time(elapsed)}")
            remaining = len(files) - i
            if remaining:
                log(f"    ~{human_time(remaining * elapsed)} left if the rest behave alike")
            _ = rate  # kept for the pre-run log line only
        else:
            failed += 1
            log(f"    FAILED (exit {r.returncode}) — see {logfile}")
            if args.stop_on_error:
                sys.exit(1)

    print()
    log(f"finished: {done} restored, {skipped} skipped, {failed} failed "
        f"in {human_time(time.time() - t_start)}")
    log(f"manifest: {manifest_path}")
    sys.exit(0 if failed == 0 else 1)


def _probe_duration(path: Path) -> float | None:
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                              "-of", "default=nw=1:nk=1", str(path)],
                             capture_output=True, text=True, timeout=30)
        return float(out.stdout.strip())
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


# ----------------------------------------------------------------- status ---
def cmd_status(args) -> None:
    manifest = Path(args.state_dir) / "manifest.jsonl"
    if not manifest.exists():
        print("nothing recorded yet.")
        return
    rows = [json.loads(line) for line in manifest.read_text().splitlines() if line.strip()]
    ok = [r for r in rows if r.get("ok")]
    bad = [r for r in rows if not r.get("ok")]
    hours = sum(r.get("wall_seconds", 0) for r in rows) / 3600
    print(f"jobs recorded : {len(rows)}")
    print(f"successful    : {len(ok)}")
    print(f"failed        : {len(bad)}")
    print(f"GPU hours used: {hours:.1f}")
    if ok:
        print(f"avg per title : {human_time(sum(r['wall_seconds'] for r in ok) / len(ok))}")
    for r in bad:
        print(f"  failed: {Path(r['file']).name}")


# ------------------------------------------------------------------- main ---
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="lada-local", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--lada", help="path to lada-cli (default: PATH or .venv)")
    p.add_argument("--state-dir", default=".lada-local", help="where logs/manifest/bench live")
    p.add_argument("--tmp", default=os.environ.get("TMPDIR") or os.environ.get("TEMP") or ".",
                   help="Lada temporary directory (needs tens of GB free)")

    # same three flags accepted after the subcommand as well (SUPPRESS keeps the
    # value given before it from being overwritten by a subparser default)
    common = argparse.ArgumentParser(add_help=False)
    for flag in ("--lada", "--state-dir", "--tmp"):
        common.add_argument(flag, default=argparse.SUPPRESS)
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("check", parents=[common], help="verify install, GPU, weights, temp space")
    c.add_argument("--weights-dir", default="model_weights")
    c.set_defaults(func=cmd_check)

    b = sub.add_parser("bench", parents=[common], help="measure real throughput on a 60s slice")
    b.add_argument("--file", required=True, help="any representative source video")
    b.add_argument("--seconds", type=int, default=60)
    b.add_argument("--restoration-model", default="basicvsrpp-v1.2")
    b.add_argument("--detection-model", default="v4-fast")
    b.add_argument("--preset", default=None)
    b.add_argument("--encoder", default=PASCAL_SAFE_ENCODER)
    b.add_argument("--encoder-options", default=PASCAL_SAFE_OPTIONS)
    b.set_defaults(func=cmd_bench)

    r = sub.add_parser("run", parents=[common], help="restore many files with resume")
    r.add_argument("inputs", nargs="+", help="files, folders, or globs")
    r.add_argument("--out-dir", default="restored")
    r.add_argument("--flat", action="store_true", help="do not mirror source folder names")
    r.add_argument("--ext", nargs="+", default=[".mp4", ".mkv", ".avi", ".wmv", ".mov", ".ts", ".m2ts"])
    r.add_argument("--restoration-model", default="basicvsrpp-v1.2")
    r.add_argument("--detection-model", default="v4-fast")
    r.add_argument("--max-clip-length", type=int, default=180,
                   help="lower this (e.g. 90) if you hit VRAM errors")
    r.add_argument("--detect-face-mosaics", action="store_true")
    r.add_argument("--preset", default=None, help="use a Lada preset instead of the Pascal-safe command")
    r.add_argument("--encoder", default=PASCAL_SAFE_ENCODER)
    r.add_argument("--encoder-options", default=PASCAL_SAFE_OPTIONS)
    r.add_argument("--force", action="store_true", help="redo files that already have output")
    r.add_argument("--stop-on-error", action="store_true")
    r.add_argument("--no-eta", action="store_true")
    r.add_argument("--extra", nargs=argparse.REMAINDER, help="extra lada-cli flags")
    r.set_defaults(func=cmd_run)

    s = sub.add_parser("status", parents=[common], help="summarise the manifest")
    s.set_defaults(func=cmd_status)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    args.func(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
