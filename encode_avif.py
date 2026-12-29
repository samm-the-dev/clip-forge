"""Encode Resolve masters to animated AVIF and compare the results.

Takes the masters written by `resolve_export.py --format master` (subtitles
already burned in), encodes them with SVT-AV1 at one or more CRF values, and
writes a size/SSIM table plus compare.html for judging quality by eye.

Requires FFmpeg with libsvtav1. --webp also requires img2webp (libwebp tools).

Usage:
    python encode_avif.py <masters_dir_or_files...> -o <dir>
    python encode_avif.py <masters_dir> -o <dir> --crf 28 30 35
    python encode_avif.py <masters_dir> -o <dir> --webp --current <published_webp_dir>
"""

import argparse
import html
import os
import re
import shutil
import subprocess
import sys
import tempfile
from fractions import Fraction
from pathlib import Path
from urllib.parse import quote

from config_loader import load_config

MASTER_EXTENSIONS = (".mov", ".mxf", ".mkv", ".mp4")
EVEN_SCALE = "scale=trunc(iw/2)*2:trunc(ih/2)*2"


def run(cmd, **kwargs):
    """Run a command, raising with its stderr on failure."""
    result = subprocess.run(
        cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", **kwargs
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip()[-2000:])
    return result


def find_masters(inputs):
    masters = []
    for item in map(Path, inputs):
        if item.is_dir():
            masters.extend(
                sorted(p for p in item.iterdir() if p.suffix.lower() in MASTER_EXTENSIONS)
            )
        elif item.is_file():
            masters.append(item)
        else:
            print("  SKIP %s: not found" % item)
    return masters


def encode_avif(ffmpeg, master, output, crf, preset):
    run([
        ffmpeg, "-y", "-v", "error", "-i", str(master), "-an",
        "-vf", EVEN_SCALE,
        "-c:v", "libsvtav1", "-preset", str(preset), "-crf", str(crf),
        "-pix_fmt", "yuv420p10le", "-loop", "0", str(output),
    ])


def get_frame_rate(ffmpeg, path):
    ffmpeg_path = Path(ffmpeg)
    ffprobe = str(ffmpeg_path.with_name(ffmpeg_path.name.replace("ffmpeg", "ffprobe")))
    result = run([
        ffprobe, "-v", "error", "-select_streams", "v:0",
        "-show_entries", "stream=r_frame_rate",
        "-of", "default=noprint_wrappers=1:nokey=1", str(path),
    ])
    return Fraction(result.stdout.strip())


def frame_durations(count, fps):
    """Per-frame durations in whole ms that don't drift from the true frame rate."""
    ends = [round((i + 1) * 1000 / fps) for i in range(count)]
    return [end - start for start, end in zip([0] + ends[:-1], ends)]


def encode_webp(ffmpeg, img2webp, master, output, quality):
    fps = get_frame_rate(ffmpeg, master)
    with tempfile.TemporaryDirectory() as tmp:
        run([
            ffmpeg, "-v", "error", "-i", str(master), "-an",
            "-vf", EVEN_SCALE, os.path.join(tmp, "f%06d.png"),
        ])
        frames = sorted(f for f in os.listdir(tmp) if f.endswith(".png"))
        # An argument file avoids the Windows command line length limit.
        args = ["-loop 0", "-sharp_yuv"]
        for frame, duration in zip(frames, frame_durations(len(frames), fps)):
            args.append("-lossy -q %d -m 6 -d %d %s" % (quality, duration, frame))
        args.append("-o out.webp")
        Path(tmp, "args.txt").write_text("\n".join(args), encoding="ascii")
        run([img2webp, "args.txt"], cwd=tmp)
        shutil.move(os.path.join(tmp, "out.webp"), str(output))


def measure_ssim(ffmpeg, master, encoded):
    """SSIM of an encode against its master, or None if FFmpeg can't decode it."""
    graph = (
        "[0:v]settb=AVTB,setpts=PTS-STARTPTS,format=yuv420p[a];"
        "[1:v]%s,settb=AVTB,setpts=PTS-STARTPTS,format=yuv420p[b];"
        "[a][b]ssim" % EVEN_SCALE
    )
    try:
        result = run([
            ffmpeg, "-v", "info", "-i", str(encoded), "-i", str(master),
            "-lavfi", graph, "-f", "null", "-",
        ])
    except RuntimeError:
        return None
    match = re.search(r"All:([\d.]+)", result.stderr)
    return float(match.group(1)) if match else None


def write_compare_page(output_dir, rows):
    """Write compare.html showing every variant of each clip side by side."""
    sections = []
    for name, variants in rows:
        figures = []
        for label, path, ssim in variants:
            try:
                src = quote(Path(os.path.relpath(path, output_dir)).as_posix())
            except ValueError:  # different Windows drive
                src = Path(path).resolve().as_uri()
            caption = "%s &middot; %.0f KB" % (html.escape(label), os.path.getsize(path) / 1024)
            if ssim is not None:
                caption += " &middot; SSIM %.4f" % ssim
            figures.append(
                '<figure><img src="%s" alt=""><figcaption>%s</figcaption></figure>'
                % (src, caption)
            )
        sections.append("<h2>%s</h2>\n<div>%s</div>" % (html.escape(name), "".join(figures)))
    page = (
        '<!doctype html>\n<meta charset="utf-8">\n<title>Clip comparison</title>\n'
        "<style>body{background:#111;color:#eee;font-family:sans-serif}"
        "div{display:flex;flex-wrap:wrap;gap:12px}figure{margin:0}</style>\n"
        + "\n".join(sections)
    )
    path = Path(output_dir, "compare.html")
    path.write_text(page, encoding="utf-8")
    return path


def main():
    parser = argparse.ArgumentParser(description="Encode masters to animated AVIF and compare")
    parser.add_argument("inputs", nargs="+", help="Master files or directories")
    parser.add_argument("--output", "-o", required=True, help="Output directory")
    parser.add_argument("--crf", type=int, nargs="+", default=[30], help="CRF value(s) (default: 30)")
    parser.add_argument("--preset", type=int, default=4, help="SVT-AV1 preset (default: 4)")
    parser.add_argument("--webp", action="store_true", help="Also encode WebP with img2webp")
    parser.add_argument("--webp-quality", type=int, default=75, help="img2webp quality (default: 75)")
    parser.add_argument("--current", help="Directory of current WebPs to compare against")
    args = parser.parse_args()

    ffmpeg = load_config().get("ffmpeg_path", "ffmpeg")
    img2webp = shutil.which("img2webp")
    if args.webp and not img2webp:
        sys.exit("ERROR: --webp needs img2webp on PATH (libwebp tools)")

    masters = find_masters(args.inputs)
    if not masters:
        sys.exit("ERROR: No masters found")
    stems = [m.stem for m in masters]
    if len(set(stems)) != len(stems):
        sys.exit("ERROR: Two masters share a file name; their outputs would overwrite each other")

    output_dir = Path(args.output)
    output_dir.mkdir(parents=True, exist_ok=True)

    rows = []
    totals = {}  # label -> (bytes, clip count)
    failed = 0
    for master in masters:
        name = master.stem
        print(name)
        variants = []

        current = Path(args.current, name + ".webp") if args.current else None
        if current and current.is_file():
            variants.append(("current WebP", current, None))

        jobs = []
        for crf in args.crf:
            suffix = "_crf%d" % crf if len(args.crf) > 1 else ""
            jobs.append(("AVIF CRF %d" % crf, output_dir / (name + suffix + ".avif"), crf))
        if args.webp:
            label = "WebP q%d" % args.webp_quality
            jobs.append((label, output_dir / ("%s_q%d.webp" % (name, args.webp_quality)), None))

        for label, path, crf in jobs:
            try:
                if crf is None:
                    encode_webp(ffmpeg, img2webp, master, path, args.webp_quality)
                    ssim = None  # FFmpeg cannot decode animated WebP
                else:
                    encode_avif(ffmpeg, master, path, crf, args.preset)
                    ssim = measure_ssim(ffmpeg, master, path)
            except RuntimeError as error:
                print("  FAIL %s: %s" % (label, error))
                failed += 1
                continue
            variants.append((label, path, ssim))

        for label, path, ssim in variants:
            size = path.stat().st_size
            total, count = totals.get(label, (0, 0))
            totals[label] = (total + size, count + 1)
            score = "  SSIM %.4f" % ssim if ssim is not None else ""
            print("  %-14s %7.0f KB%s" % (label, size / 1024, score))
        rows.append((name, variants))

    print("\nTotals:")
    for label, (total, count) in totals.items():
        print("  %-14s %7.2f MB (%d clips)" % (label, total / 1024 / 1024, count))
    print("\nCompare by eye: %s" % write_compare_page(output_dir, rows))
    if failed:
        sys.exit("ERROR: %d encode(s) failed" % failed)


if __name__ == "__main__":
    main()
