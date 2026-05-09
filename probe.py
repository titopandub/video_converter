#!/usr/bin/env python3
"""
Probe an x265 file and generate the matching ffmpeg transcode command
"""

import subprocess
import json
import sys
from pathlib import Path

def probe(file: Path) -> dict:
    result = subprocess.run([
        "ffprobe", "-v", "quiet",
        "-print_format", "json",
        "-show_streams", "-show_format",
        str(file)
    ], capture_output=True, text=True)
    return json.loads(result.stdout)

def extract_x265_params(data: dict) -> dict:
    video = next(s for s in data["streams"] if s["codec_type"] == "video")
    
    # Level 120 → "4.0", 150 → "5.0", 123 → "4.1", etc.
    raw_level = video.get("level", 120)
    level_str = f"{raw_level // 30}.{(raw_level % 30) // 3}"

    params = {
        "width":     video.get("width"),
        "height":    video.get("height"),
        "pix_fmt":   video.get("pix_fmt", "yuv420p"),
        "profile":   video.get("profile", "Main").lower().replace(" ", ""),
        "level":     video.get("level"),
        "fps":       video.get("r_frame_rate", "24/1"),
        "bit_rate":  video.get("bit_rate") or data["format"].get("bit_rate"),
        # Sometimes ffmpeg writes original encode settings into tags
        "encoder_options": video.get("tags", {}).get("ENCODER_OPTIONS", ""),
        "encoder":   video.get("tags", {}).get("encoder", ""),
        "range":      video.get("color_range", "tv"),
        "space":      video.get("color_space", "bt709"),
        "transfer":   video.get("color_transfer", "bt709"),
        "primaries":  video.get("color_primaries", "bt709"),
    }
    return params

def suggest_command(src: Path, params: dict) -> str:
    pix_fmt = params["pix_fmt"]
    profile = "main10" if "10" in pix_fmt else "main"
    
    # Try to extract CRF from embedded tags (won't always be there)
    crf_hint = ""
    if "crf=" in params["encoder_options"]:
        crf_val = params["encoder_options"].split("crf=")[1].split(" ")[0]
        crf_hint = f"  # CRF detected from source: {crf_val}"

    bitrate_kbps = int(params["bit_rate"]) // 1000 if params["bit_rate"] else "unknown"

    cmd = (
        f"ffmpeg -i \"{src}\" \\\n"
        f"  -c:v libx265 \\\n"
        f"  -crf 24 {crf_hint}\\\n"
        f"  -preset slow \\\n"
        f"  -profile:v {profile} \\\n"
        f"  -pix_fmt {pix_fmt} \\\n"
        f"  -tag:v hvc1 \\\n"
        f"  -c:a copy -c:s copy \\\n"
        f"  output{src.suffix}"
    )
    return cmd, bitrate_kbps

def main():
    if len(sys.argv) < 2:
        print("Usage: python probe_x265.py <file.mkv>")
        sys.exit(1)

    file = Path(sys.argv[1])
    data = probe(file)
    params = extract_x265_params(data)
    cmd, bitrate_kbps = suggest_command(file, params)

    print(f"\n=== Stream Info ===")
    print(f"  Resolution : {params['width']}x{params['height']}")
    print(f"  Pixel fmt  : {params['pix_fmt']}")
    print(f"  Profile    : {params['profile']}")
    print(f"  Bitrate    : ~{bitrate_kbps} kbps")
    print(f"  Encoder tag: {params['encoder'] or 'not embedded'}")
    print(f"  Enc options: {params['encoder_options'] or 'not embedded'}")
    print(f"\n=== Suggested ffmpeg Command ===\n")
    print(cmd)

if __name__ == "__main__":
    main()