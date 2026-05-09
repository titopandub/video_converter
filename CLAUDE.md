# Video Converter — CLAUDE.md

## Overview
Python-based video transcoding toolset that converts videos to x265 (HEVC) using ffmpeg. Supports CPU (libx265) and GPU (NVENC) encoding. Designed for space-efficient archiving.

## Files
| File | Purpose |
|---|---|
| `convert.py` | Main converter — batch/single-file transcoding to x265. Resumable via `converted.log`. |
| `diagnostic.py` | Compare original vs converted file stats via ffprobe. |
| `probe.py` | Probe an HEVC file and generate a matching ffmpeg transcode command. |
| `converted.log` | Log of successfully converted file paths (resume support). |

## Key Config (convert.py)
- **ROOT_DIR:** `D:\East\Temporary` (source folder for batch scan)
- **Quality:** CRF 35 (CPU) / CQ 32 (GPU)
- **Presets:** `slow` (CPU) / `p5` (GPU)
- **Audio/Subs:** copied verbatim (`-c:a copy -c:s copy`)
- **GPU:** CUVID decoders + `hevc_nvenc` + `scale_cuda` for colorspace
- **CPU:** `libx265` with color metadata flags (`-color_range`, `-colorspace`, etc.)
- **Extensions:** `.mp4, .mkv, .avi, .mov, .m4v, .ts, .wmv, .flv`
- **Resume:** writes resolved absolute path to `converted.log` on success; skips those on re-run
- **Temp files:** writes to `*.x265_tmp*` during conversion, renamed on success, cleaned up on failure/interrupt

## Dependencies
- ffmpeg + ffprobe (system PATH or local `.exe` in repo dir)
- NVIDIA drivers + NVENC GPU (optional, for GPU path)
- Python 3 stdlib only (no pip deps)

## Usage
```powershell
python convert.py                    # batch (scans ROOT_DIR)
python convert.py video.mkv          # single file
python convert.py dir_path           # batch on specific dir
python convert.py --no-gpu           # force CPU
python convert.py --cq 28 --crf 30   # adjust quality
python diagnostic.py orig.mkv conv.mkv
python probe.py file.mkv
```

## Architecture Notes
- **`find_ffmpeg()` / `find_ffprobe()`:** checks `shutil.which()` first, then falls back to local exe in script dir
- **`has_nvidia()`:** runs `nvidia-smi` to detect GPU
- **`get_video_codec()`:** probes video stream codec — skips files already in `hevc`
- **`build_cmd()`:** constructs ffmpeg command; GPU path drops COLOR_FLAGS in favor of `scale_cuda=format=nv12`
- **`CUVID_DECODERS`:** maps input codecs (`h264`, `hevc`, `mpeg2video`, `mpeg4`, `vp9`, `av1`) to cuvid decoder names
- **`diagnostic.py`:** auto-suggests CRF increase if converted file ends up larger than original
