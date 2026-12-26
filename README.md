# Video Converter

Batch video transcoder to x265 (HEVC) for space-efficient archiving, with CPU
(libx265) and NVIDIA GPU (NVENC) encoding.

The source file is **replaced in place unless you pass `--keep-original`**.
Run `--dry-run` first.

## Setup

1. Python 3 (standard library only — no `pip install`).
2. ffmpeg + ffprobe on `PATH`, or as `ffmpeg.exe` / `ffprobe.exe` in this folder.
3. Optional: NVIDIA GPU with NVENC for much faster encodes.

## Quick start

```powershell
python convert.py --dry-run          # list what would be converted
python convert.py                    # convert everything under D:\East\Temporary
python convert.py D:\Videos          # a different directory
python convert.py movie.mkv          # one file
```

## Options

| Flag | Effect |
|---|---|
| `--dry-run` | Scan and print candidates only; writes nothing. |
| `--no-gpu` | Force CPU encoding with libx265. |
| `--keep-original` | Rename the source to `<name>.original` instead of overwriting. |
| `--crf N` | libx265 quality (lower = better/larger). Default 35. |
| `--cq N` | NVENC quality (lower = better/larger). Default 32. |
| `--preset-cpu NAME` | libx265 preset. Default `slow`. |
| `--preset-gpu NAME` | NVENC preset. Default `p5`. |
| `--log PATH` | Resume log location. Default `converted.log` next to the scripts. |
| `--clean-temps` | Delete stale `*.x265_tmp*` files and exit. |

## How it works

- Files are scanned recursively, skipping `hevc` sources, temp files, and
  entries already present in the resume log.
- Conversions write `<stem>.x265_tmp<suffix>` next to the source, then rename
  it into place, so a crash never leaves a half-written destination.
- Successfully converted paths are appended to `converted.log`; re-running
  skips them.
- Failures (ffmpeg, probing, or replacing the source) are appended to
  `failed.log` with the time, reason, and ffmpeg's last output lines. The batch
  summary lists the failed files. They are retried on the next run.
- GPU encoding requires both an NVIDIA driver and an ffmpeg build with
  `hevc_nvenc`; otherwise the tool falls back to CPU with a printed reason.
- Exit codes: `0` success, `1` conversion/probe failures, `2` usage or
  environment errors, `130` interrupted.

## Other tools

```powershell
# Compare original vs converted stats; suggests a CRF correction if larger
python diagnostic.py original.mkv converted.mkv --crf 35

# Inspect a stream and print a matching ffmpeg command
python probe.py file.mkv --crf 35
```

## Configuration

Edit `DEFAULT_CONFIG` in [settings.py](settings.py):

| Setting | Default | Description |
|---|---|---|
| `root_dir` | `D:\East\Temporary` | Source directory for batch mode |
| `crf` / `cq` | 35 / 32 | CPU / GPU quality |
| `preset_cpu` / `preset_gpu` | `slow` / `p5` | Encoder presets |
| `profile` / `level` | `main` / `5.1` | HEVC profile and level |
| `audio_codec` / `subtitle_codec` | `copy` | Stream copy for audio/subs |
| `progress_log` | `<repo>\converted.log` | Resume log |
| `failure_log` | `<repo>\failed.log` | Failure details |

## Tests

```powershell
python -m unittest discover -s tests -v
```

Tests cover command construction, scanning/resume logic, encoder selection,
diagnostics, and probing. They do not need ffmpeg.
