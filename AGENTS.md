# AGENTS.md — Video Converter

Windows-first x265 (HEVC) archiving toolset: three CLIs over ffmpeg/ffprobe,
sharing two small modules. Python standard library only.

## Verified commands

```powershell
# Safe inspection first (never writes anything)
python convert.py --dry-run              # list candidates under D:\East\Temporary
python convert.py --dry-run D:\Videos    # ...or another directory
python convert.py --help
python diagnostic.py original.mkv converted.mkv --crf 35
python probe.py file.mkv --crf 35

# Tests (no ffmpeg needed, uses repo-local .tmp-tests/)
python -m unittest discover -s tests -v

# Actual conversion (destructive unless --keep-original)
python convert.py                         # batch, in-place, resumable
python convert.py --no-gpu                # force libx265 (CRF 35)
python convert.py --keep-original         # keep source as <name>.original
python convert.py video.mkv               # single file
python convert.py D:\Videos               # batch on another directory
python convert.py --cq 28 --crf 30        # quality overrides
python convert.py --clean-temps           # delete stale *.x265_tmp* files
```

Verified 2026-11-14 with Python 3.15.0, ffmpeg 8.0.1, GTX 1080 Ti (NVENC),
D:\East\Temporary (43 files: 30 already logged, 13 already x265).

## Layout

| Path | Role |
|---|---|
| `convert.py` | Transcoding CLI: scan, build ffmpeg command, convert, resume log, temp cleanup. |
| `diagnostic.py` | Compare original vs converted stats; suggests a CRF correction. |
| `probe.py` | Inspect a stream and print a matching libx265 command. |
| `settings.py` | `Config` dataclass + `DEFAULT_CONFIG`; all project defaults live here. |
| `media.py` | Shared ffmpeg/ffprobe discovery, JSON probing, NVENC detection. |
| `tests/` | Stdlib `unittest` suite for the pure logic. |
| `converted.log` | Resume log; generated at runtime, gitignored and untracked. |
| `failed.log` | Failure details (time, reason, ffmpeg's last lines); append-only, gitignored. |

## Invariants

- **In-place and destructive by default.** `convert.py` replaces the source with
  the HEVC result unless `--keep-original` is passed (which renames the source
  to `<name>.original`). There is no undo. Always `--dry-run` first.
- **Resume log:** absolute, case-normalized paths appended only after a
  successful replace. The default path is `converted.log` **next to the
  scripts**, not the current working directory; override with `--log`.
  Re-runs skip logged files even if their extension still looks convertible.
- **Failure log:** ffmpeg, probe, and replace failures are appended to
  `failed.log` next to the scripts (`failure_log` in `settings.py`; `--log` does
  not move it). It is never read back, so failed files are retried. ffmpeg's
  stderr is piped and echoed live by `run_ffmpeg`. Log write errors only warn.
- **Temp files:** conversions write `<stem>.x265_tmp<suffix>` in the same
  directory (so the final step is a rename), and remove it on failure or
  interrupt. `--clean-temps` only deletes files matching `*.x265_tmp*`.
- **GPU selection:** `--no-gpu` forces CPU; otherwise NVENC is used only when
  `nvidia-smi` succeeds *and* the ffmpeg build advertises `hevc_nvenc`.
  Otherwise it falls back to libx265 with a printed reason. Both paths pass
  the same color metadata flags; the GPU path uses `scale_cuda` for pixel
  format conversion instead of `-pix_fmt`.
- **GPU color tags:** 8-bit video with missing or already-target tags gets
  `setparams` before `scale_cuda`; otherwise ffmpeg inserts a software scaler
  that cannot read GPU frames. `setparams` relabels without converting pixels,
  so full-range, 10-bit, and BT.601/BT.2020 sources are deliberately excluded
  and may still fail on the GPU path. H.264 also gets an input `h264_metadata`
  filter, because some files switch from untagged to BT.709 after ~30 s and the
  filter rebuild fails the same way. Test GPU changes past that point: short
  clips do not show it. Only the tags at the start of a file are probed.
- **Exit codes:** `0` success/no work, `1` conversion or probe failures,
  `2` bad usage/missing target/missing ffmpeg, `130` interrupted.
- **`--dry-run` writes nothing**, including the resume and failure logs.

## Gotchas

- **Never run a real batch against `D:\East\Temporary` while developing.** Use
  `--dry-run`, or copy a sample to a scratch directory.
- `diagnostic.py`'s CRF suggestion is a heuristic: it assumes +6 CRF halves
  x265 bitrate and scales from `--crf` (default 35). It is a starting point,
  not a precise target; the old hardcoded CRF 27 guess is gone.
- `probe.py` prints a single-line command (no shell continuation) derived from
  the source stream. Its old `probe_x265.py` usage string is fixed. It decodes
  H.264 and HEVC levels on their different scales and only passes `-level:v`
  when the source is HEVC; copying an H.264 level into libx265 is invalid.
- `-level:v 5.1` is requested, but libx265 may write a lower level for small
  or low-bitrate content; that is x265 behaviour, not a bug.
- `--keep-original` backups (`*.original`) are not gitignored. Convert files
  outside the repo, or clean up backups yourself.
- `converted.log` is **ignored and untracked**; `git status` stays clean even
  after conversions. Do not add it to git.
- The GPU path needs an ffmpeg build with NVENC; a driver alone is not enough.
  `hevc_nvenc` absence is detected and handled by falling back to CPU.

## Environment

- Python 3 standard library only — no pip dependencies.
- ffmpeg and ffprobe must be on `PATH`, or sit next to the scripts as
  `ffmpeg.exe` / `ffprobe.exe`.
- NVIDIA drivers + NVENC are optional; auto-detected per run.
- No linter, type checker, or CI. Run the unit tests instead.
- In the DSH sandbox, the system TEMP directory is not writable; the tests use
  `.tmp-tests/` inside the repo for that reason.

## Routing

- Changing defaults (quality, presets, root, color, log path): `settings.py`.
- Changing scan/convert/CLI behaviour: `convert.py`.
- Changing the comparison report or CRF heuristic: `diagnostic.py`.
- Changing the generated ffmpeg command or stream report: `probe.py`.
- Shared executable/probe plumbing: `media.py`, covered by `tests/test_media.py`.
