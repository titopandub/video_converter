# Video Converter

Batch video transcoder to x265 (HEVC) for space-efficient archiving. Supports CPU (libx265) and GPU (NVENC) encoding.

## Setup

1. Install [ffmpeg](https://ffmpeg.org/download.html) (includes ffprobe). Either:
   - Add ffmpeg to your system PATH, or
   - Drop `ffmpeg.exe` and `ffprobe.exe` into this folder

2. **(Optional)** NVIDIA GPU + NVENC drivers for GPU-accelerated encoding

No pip install needed — Python 3 stdlib only.

## Usage

```powershell
# Batch convert everything under D:\East\Temporary (default root)
python convert.py

# Convert a single file
python convert.py video.mkv

# Convert a specific directory
python convert.py D:\Videos

# Force CPU encoding (even if GPU is available)
python convert.py --no-gpu

# Adjust quality
python convert.py --crf 30 --cq 28

# Keep original files (renames to *.original instead of overwriting)
python convert.py --keep-original
```

Conversions are resumable — successfully converted files are logged to `converted.log` and skipped on re-runs.

## Other tools

```powershell
# Compare original vs converted stats
python diagnostic.py original.mkv converted.mkv

# Inspect an x265 file and suggest a matching ffmpeg command
python probe.py video.mkv
```

## Configuration

Edit the config block at the top of `convert.py`:

| Setting | Default | Description |
|---|---|---|
| `ROOT_DIR` | `D:\East\Temporary` | Source directory for batch mode |
| `CRF` | 35 | CPU quality (lower = better, larger) |
| `CQ` | 32 | GPU quality (lower = better, larger) |
| `PRESET_CPU` | `slow` | libx265 preset |
| `PRESET_GPU` | `p5` | NVENC preset |

## Notes

- By default, the **original file is overwritten** with the x265 version. Use `--keep-original` to preserve the source.
- Already-x265 files are automatically skipped.
- Temp files (`.x265_tmp.*`) are cleaned up on completion or interrupt.
