"""Export individual clips from DaVinci Resolve via the scripting API.

Reads the current timeline and renders one file per clip. The default is animated
AVIF (a temporary DNxHR master, encoded by encode_avif.py). --mp4-dir also saves
an MP4 with audio. Subtitles are burned in when the timeline has a subtitle track.

Requires:
    - DaVinci Resolve Studio running with a timeline open
    - Python 3.8 (Resolve 20.x DLL is compiled against 3.8)
    - Run via: uv run --python 3.8 resolve_export.py --output <dir>

Usage:
    uv run --python 3.8 resolve_export.py <manifest.json> --output <dir>
    uv run --python 3.8 resolve_export.py <manifest.json> --output <dir> --mp4-dir <dir>
    uv run --python 3.8 resolve_export.py --output <dir> --as "here he comes"
    uv run --python 3.8 resolve_export.py --output <dir> --auto-name
    uv run --python 3.8 resolve_export.py --output <dir> --name monsters_together
    uv run --python 3.8 resolve_export.py <manifest.json> --output <dir> --format webp
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from config_loader import load_config
from encode_avif import publish


def get_resolve():
    """Connect to DaVinci Resolve via the scripting API."""
    resolve_dir = r"C:\Program Files\Blackmagic Design\DaVinci Resolve"
    os.add_dll_directory(resolve_dir)

    script_module_path = os.environ.get(
        "RESOLVE_SCRIPT_API",
        r"C:\ProgramData\Blackmagic Design\DaVinci Resolve\Support\Developer\Scripting",
    )
    modules_path = os.path.join(script_module_path, "Modules")
    if modules_path not in sys.path:
        sys.path.insert(0, modules_path)

    import DaVinciResolveScript as dvr

    resolve = dvr.scriptapp("Resolve")
    if not resolve:
        print("ERROR: Could not connect to Resolve. Is it running?")
        sys.exit(1)
    return resolve


def slugify(text):
    """Convert text to a filename-safe slug."""
    text = text.lower().strip()
    text = re.sub(r"[''']", "", text)
    text = re.sub(r"[^a-z0-9]+", "_", text)
    return text.strip("_")[:60]


def get_clip_names_from_manifest(manifest_path):
    """Load clip names from a manifest file."""
    with open(manifest_path, "r", encoding="utf-8") as f:
        manifest = json.load(f)
    return [entry["name"] for entry in manifest]


def get_clip_names_from_subtitles(timeline, clips):
    """Auto-generate clip names from the subtitle track."""
    sub_items = timeline.GetItemListInTrack("subtitle", 1) or []

    # Build a map of subtitle text by frame range
    sub_map = []
    for item in sub_items:
        start = item.GetStart()
        end = item.GetEnd()
        name = item.GetName() or ""
        sub_map.append((start, end, name))

    names = []
    for i, clip in enumerate(clips):
        clip_start = clip.GetStart()
        clip_end = clip.GetEnd()

        # Find subtitle overlapping this clip
        subtitle_text = None
        for sub_start, sub_end, sub_name in sub_map:
            if sub_start < clip_end and sub_end > clip_start:
                subtitle_text = sub_name
                break

        if subtitle_text:
            names.append(slugify(subtitle_text))
        else:
            names.append("clip_%02d" % (i + 1))

    return names


def set_master_format(project):
    """Select QuickTime DNxHR, using whichever profile this Resolve offers."""
    codecs = project.GetRenderCodecs("mov") or {}  # {description: codec name}
    dnxhr = {desc: name for desc, name in codecs.items() if "dnxhr" in desc.lower()}
    for profile in ("HQ", "HQX", "SQ"):
        for desc, name in dnxhr.items():
            if re.search(r"DNXHR %s\b" % profile, desc.upper()):
                print("Codec:    %s" % desc)
                return project.SetCurrentRenderFormatAndCodec("mov", name)
    print("ERROR: No DNxHR codec found. QuickTime codecs: %s" % ", ".join(sorted(codecs)))
    return False


def resolve_export(
    output_dir,
    manifest_path=None,
    auto_name=False,
    width=None,
    height=None,
    clip_filter=None,
    output_format="master",
    single_name=None,
):
    """Export timeline clips as individual files.

    Args:
        output_dir: Directory for output files
        manifest_path: Path to cut_manifest.json (for clip names)
        auto_name: Auto-generate names from subtitle track
        width: Output width (default: 640 webp; 1280 master; timeline width mp4)
        height: Output height (default: auto from timeline aspect ratio)
        clip_filter: Optional set of clip names to export (exports all if None)
        output_format: "master" (DNxHR QuickTime), "mp4" or "webp"
        single_name: Export the whole timeline as one file with this name
    """
    resolve = get_resolve()
    project = resolve.GetProjectManager().GetCurrentProject()
    if not project:
        print("ERROR: No project open")
        sys.exit(1)

    timeline = project.GetCurrentTimeline()
    if not timeline:
        print("ERROR: No timeline open")
        sys.exit(1)

    fps = float(timeline.GetSetting("timelineFrameRate"))
    tl_width = int(timeline.GetSetting("timelineResolutionWidth"))
    tl_height = int(timeline.GetSetting("timelineResolutionHeight"))

    if width is None:
        width = {"master": min(1280, tl_width), "mp4": tl_width}.get(output_format, 640)

    # Auto-calculate height from aspect ratio
    if height is None:
        height = round(width * tl_height / tl_width)
        # Round to even number (required by some codecs)
        height = height + (height % 2)

    print("Timeline: %s (%dx%d @ %sfps)" % (timeline.GetName(), tl_width, tl_height, fps))
    extension = {"master": "mov"}.get(output_format, output_format)
    print("Export:   %dx%d %s" % (width, height, extension))

    clips = timeline.GetItemListInTrack("video", 1)
    if not clips:
        print("ERROR: No clips on video track 1")
        sys.exit(1)

    # Determine clip names
    if single_name:
        names = [single_name] * len(clips)
    elif manifest_path:
        names = get_clip_names_from_manifest(manifest_path)
        if len(names) != len(clips):
            print("WARNING: manifest has %d names but timeline has %d clips" % (len(names), len(clips)))
            names = names[: len(clips)] if len(names) > len(clips) else names + [
                "clip_%02d" % (i + 1) for i in range(len(names), len(clips))
            ]
    elif auto_name:
        names = get_clip_names_from_subtitles(timeline, clips)
    else:
        names = ["clip_%02d" % (i + 1) for i in range(len(clips))]

    # Set format
    if output_format == "master":
        selected = set_master_format(project)
    elif output_format == "mp4":
        selected = project.SetCurrentRenderFormatAndCodec("mp4", "H264")
    else:
        selected = project.SetCurrentRenderFormatAndCodec("webp", "Animated_WEBP")
    if not selected:
        print("ERROR: Could not set the render format")
        sys.exit(1)

    if not project.SetCurrentRenderMode(1):  # 1 = Single clip
        print("ERROR: Could not set the render mode to Single clip")
        sys.exit(1)

    # Clear existing render jobs
    for job in project.GetRenderJobList():
        project.DeleteRenderJob(job["JobId"])

    # Group clips by name — merges split clips (same source file) into one job
    from collections import OrderedDict
    name_groups = OrderedDict()
    for clip, name in zip(clips, names):
        if name not in name_groups:
            name_groups[name] = []
        name_groups[name].append(clip)

    # Queue render jobs
    os.makedirs(output_dir, exist_ok=True)
    queued = []
    # Requested clips that never reach the render queue still count as failures
    not_queued = sorted((clip_filter or set()) - set(name_groups))
    for name in not_queued:
        print("  FAIL:  %s (no clip with that name)" % name)

    for name, group_clips in name_groups.items():
        if clip_filter and name not in clip_filter:
            continue

        start_frame = min(c.GetStart() for c in group_clips)
        end_frame = max(c.GetEnd() for c in group_clips)
        frame_count = end_frame - start_frame

        settings = {
            "FormatWidth": width,
            "FormatHeight": height,
            "MarkIn": start_frame,
            "MarkOut": end_frame - 1,
            "CustomName": name,
            "TargetDir": output_dir,
            "ExportAudio": output_format == "mp4",
            "ExportVideo": True,
        }

        if output_format != "mp4":
            settings["ExportAlpha"] = False  # H.264 has no alpha and rejects the key

        if timeline.GetItemListInTrack("subtitle", 1):
            settings["ExportSubtitle"] = True
            settings["SubtitleFormat"] = "BurnIn"

        if not project.SetRenderSettings(settings):
            print("  FAIL:  %s (Resolve rejected the render settings)" % name)
            not_queued.append(name)
            continue
        job_id = project.AddRenderJob()
        if job_id:
            queued.append((name, job_id, frame_count))
            print("  queued: %s (%d frames)" % (name, frame_count))
        else:
            print("  FAIL:  %s (could not add render job)" % name)
            not_queued.append(name)

    failures = [{"name": n, "path": None, "size_kb": 0, "status": "Not queued"} for n in not_queued]
    if not queued:
        print("\nNo clips to render.")
        return failures

    # Render
    print("\nRendering %d clips..." % len(queued))
    project.StartRendering([job_id for _, job_id, _ in queued])

    while project.IsRenderingInProgress():
        time.sleep(1)

    # Report results
    print("\nResults:")
    results = []
    for name, job_id, frame_count in queued:
        status = project.GetRenderJobStatus(job_id)
        job_status = status.get("JobStatus", "Unknown")
        out_path = os.path.join(output_dir, "%s.%s" % (name, extension))

        if os.path.exists(out_path):
            size_kb = os.path.getsize(out_path) / 1024
            print("  %s: %s (%.0fKB)" % (name, job_status, size_kb))
            results.append({"name": name, "path": out_path, "size_kb": round(size_kb), "status": job_status})
        else:
            print("  %s: %s (file not found)" % (name, job_status))
            results.append({"name": name, "path": out_path, "size_kb": 0, "status": job_status})

    total_kb = sum(r["size_kb"] for r in results)
    print("\nDone: %d clips, %.1fMB total" % (len(results), total_kb / 1024))
    return results + failures


def succeeded(result):
    return result["status"] == "Complete" and result["size_kb"] > 0


def compress_mp4(ffmpeg, source, output):
    """Shrink Resolve's high-bitrate MP4 for long-term storage."""
    subprocess.run([
        ffmpeg, "-y", "-v", "error", "-i", str(source),
        "-map", "0:v:0", "-map", "0:a:0?",
        "-c:v", "libx264", "-preset", "slow", "-crf", "23", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", str(output),
    ], check=True)


def export_and_convert(render_args, output_dir, output_format, convert, extension):
    """Render to a temporary directory, then convert each file into output_dir.

    Returns False if any clip failed, so later export passes can still run.
    """
    temp_dir = tempfile.mkdtemp(prefix="clipforge_")
    results = resolve_export(output_dir=temp_dir, output_format=output_format, **render_args)
    ffmpeg = load_config().get("ffmpeg_path", "ffmpeg")
    os.makedirs(output_dir, exist_ok=True)
    failed = not results
    for result in results:
        output = Path(output_dir, "%s.%s" % (result["name"], extension))
        if not succeeded(result):
            failed = True
            continue
        try:
            convert(ffmpeg, Path(result["path"]), output)
        except (OSError, RuntimeError, subprocess.CalledProcessError) as error:
            print("  FAIL %s: %s" % (output.name, error))
            failed = True
            continue
        print("  saved: %s (%.0fKB)" % (output, output.stat().st_size / 1024))
    if failed and os.listdir(temp_dir):
        print("Export incomplete; renders kept in %s" % temp_dir)
    else:
        shutil.rmtree(temp_dir)
    return not failed


def main():
    parser = argparse.ArgumentParser(
        description="Export individual clips from DaVinci Resolve"
    )
    parser.add_argument("manifest", nargs="?", help="Path to cut_manifest.json (for clip names)")
    parser.add_argument("--output", "-o", required=True, help="Output directory")
    parser.add_argument("--width", type=int, help="Output width (default: 640 webp, 1280 avif/master)")
    parser.add_argument("--height", type=int, default=None, help="Output height (default: auto from aspect ratio)")
    parser.add_argument("--auto-name", action="store_true", help="Auto-name clips from subtitle track")
    parser.add_argument("--name", nargs="*", help="Export only specific clip name(s)")
    parser.add_argument(
        "--format", choices=["avif", "webp", "master"], default="avif",
        help="avif (default), webp, or keep the DNxHR master",
    )
    parser.add_argument("--mp4-dir", help="Also save MP4s with audio to this directory")
    parser.add_argument("--as", dest="single_name", help="Export the whole timeline as one file with this name")
    args = parser.parse_args()

    if not args.manifest and not args.auto_name and not args.single_name:
        print("Provide a manifest, --auto-name (from subtitles) or --as <name>")
        sys.exit(1)

    render_args = dict(
        manifest_path=args.manifest,
        auto_name=args.auto_name,
        width=args.width,
        height=args.height,
        clip_filter=set(args.name) if args.name else None,
        single_name=args.single_name,
    )
    if args.format == "avif":
        ok = export_and_convert(render_args, args.output, "master", publish, "avif")
    else:
        results = resolve_export(output_dir=args.output, output_format=args.format, **render_args)
        ok = bool(results) and all(succeeded(r) for r in results)

    if args.mp4_dir:
        mp4_args = dict(render_args, width=None, height=None)
        ok = export_and_convert(mp4_args, args.mp4_dir, "mp4", compress_mp4, "mp4") and ok

    if not ok:
        sys.exit("ERROR: Export incomplete; see the FAIL lines above")


if __name__ == "__main__":
    main()
