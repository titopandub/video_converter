# AGENTS.md — Video Converter

## Verified commands
```powershell
python convert.py                    # batch scan of D:\East\Temporary
python convert.py --no-gpu           # force CPU (libx265, CRF 35)
python convert.py --keep-original    # rename original to *.original instead of overwriting
python convert.py video.mkv          # single file
python convert.py dir_path           # batch on specific directory
python convert.py --cq 28 --crf 30   # adjust quality
python diagnostic.py orig.mkv conv.mkv
python probe.py file.mkv
```

## Gotchas

### diagnostic.py CRF suggestion is wrong
`diagnostic.py` hardcodes a base CRF of **27** in its overshoot suggestion logic (line 74), but the actual default is **CRF 35**. Never trust its suggested CRF value directly — it will recommend CRF values far too low for this project's config.

### probe.py has wrong usage string internally
`probe.py`'s docstring/help text references `probe_x265.py` — ignore that, the real filename is `probe.py`.

### converted.log is gitignored but committed
`.gitignore` lists `converted.log`, but the file is already tracked. New entries will be written to it but `git status` will show it as modified. Don't try to `git add` it without understanding this.

### In-place replacement (destructive by default)
`convert.py` **overwrites the original** with the x265 version unless `--keep-original` is passed. There's no undo.

### Temp file pattern
During conversion, files are written as `*.x265_tmp*` (e.g., `video.x265_tmp.mkv`). These are cleaned up on success/failure/interrupt. The `.gitignore` pattern `*.x265_tmp*` catches these.

## Environment
- **No pip dependencies** — Python 3 stdlib only
- ffmpeg/ffprobe must be on PATH or present as `ffmpeg.exe` / `ffprobe.exe` in the repo root
- GPU path requires NVIDIA drivers + NVENC (auto-detected via `nvidia-smi`)
- **No tests, no linter, no type checker, no CI** — don't try to run any

## Routing
- For converting files: edit `convert.py` (config block at top, or CLI args)
- For comparing results: `diagnostic.py`
- For reverse-engineering x265 params: `probe.py`
