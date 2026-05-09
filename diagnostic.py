#!/usr/bin/env python3
"""
Compare original vs converted file stats
Usage: python analyze.py original.mkv converted.mkv
"""

import subprocess
import json
import sys
from pathlib import Path

def probe(ffprobe: str, path: Path) -> dict:
    result = subprocess.run([
        ffprobe, "-v", "quiet",
        "-print_format", "json",
        "-show_streams", "-show_format",
        str(path)
    ], capture_output=True, text=True)
    return json.loads(result.stdout)

def extract(data: dict) -> dict:
    video  = next(s for s in data["streams"] if s["codec_type"] == "video")
    fmt    = data["format"]
    size   = int(fmt.get("size", 0))
    duration = float(fmt.get("duration", 1))
    bitrate  = int(fmt.get("bit_rate", 0))
    vbitrate = int(video.get("bit_rate", 0))

    return {
        "codec":     video.get("codec_name"),
        "profile":   video.get("profile"),
        "pix_fmt":   video.get("pix_fmt"),
        "size_mb":   size / 1024 / 1024,
        "duration":  duration,
        "bitrate_kbps":  bitrate // 1000,
        "vbitrate_kbps": vbitrate // 1000,
    }

def main():
    if len(sys.argv) < 3:
        print("Usage: python analyze.py original.mkv converted.mkv")
        sys.exit(1)

    import shutil
    ffprobe = shutil.which("ffprobe") or "ffprobe"

    orig = Path(sys.argv[1])
    conv = Path(sys.argv[2])

    o = extract(probe(ffprobe, orig))
    c = extract(probe(ffprobe, conv))

    size_diff  = c["size_mb"] - o["size_mb"]
    size_ratio = c["size_mb"] / o["size_mb"] * 100

    print(f"\n{'':20} {'ORIGINAL':>15} {'CONVERTED':>15}")
    print(f"{'─'*52}")
    print(f"{'Codec':20} {o['codec']:>15} {c['codec']:>15}")
    print(f"{'Profile':20} {o['profile']:>15} {c['profile']:>15}")
    print(f"{'Pixel fmt':20} {o['pix_fmt']:>15} {c['pix_fmt']:>15}")
    print(f"{'Size (MB)':20} {o['size_mb']:>14.1f} {c['size_mb']:>14.1f}")
    print(f"{'Total bitrate (kbps)':20} {o['bitrate_kbps']:>15} {c['bitrate_kbps']:>15}")
    print(f"{'Video bitrate (kbps)':20} {o['vbitrate_kbps']:>15} {c['vbitrate_kbps']:>15}")
    print(f"{'Duration (s)':20} {o['duration']:>15.1f} {c['duration']:>15.1f}")
    print(f"{'─'*52}")
    print(f"{'Size change':20} {size_diff:>+14.1f} MB  ({size_ratio:.1f}% of original)")

    if size_ratio > 100:
        overshoot = c["vbitrate_kbps"] - o["vbitrate_kbps"]
        print(f"\n[!] Converted is LARGER by {abs(size_diff):.1f} MB")
        print(f"    Video bitrate overshoot: +{overshoot} kbps")
        print(f"\n    Suggested fix:")
        crf_guess = 27 + round((c["vbitrate_kbps"] - o["vbitrate_kbps"]) / 100)
        crf_guess = min(crf_guess, 35)
        print(f"    → Try CRF {crf_guess} instead of 27")
        print(f"    → Or the source was already well-compressed; consider skipping it")

if __name__ == "__main__":
    main()