"""Build a cut manifest from a clip list file.

Reads a simple text format describing clips, searches cached subtitles
for dialogue clips, and outputs a cut_manifest.json ready for batch processing.

TV show format (one clip per line):
    ep01 12:30 "dialogue to search"           # dialogue clip
    ep01 12:30-12:45 "dialogue to search"     # dialogue with explicit range
    ep01 12:30 [action] short_name             # action clip (no subtitle search)
    ep01 12:30-12:45 [action] short_name       # action with explicit range

Movie format (no episode prefix):
    9:24 "I made him"                          # dialogue clip
    2:01:57 "we can be monsters together"      # dialogue clip
    2:09:00 [action] turning_and_running       # action clip
    2:20:56-2:21:37 [action] sunrise           # action with explicit range

Episode format: ep01, ep1, 1 (all equivalent)
Timestamps: MM:SS or HH:MM:SS
Mode auto-detected: if no lines have an ep prefix, it's movie mode.
"""

import argparse
import json
import os
import re
import sys
from pathlib import Path

from config_loader import load_config
from subtitle_search import (
    extract_subtitles,
    get_subtitle_tracks,
    parse_srt,
    search_subtitles,
)


def parse_clip_line(line: str) -> dict | None:
    """Parse a single clip definition line.

    Returns dict with keys: ep, time_start, time_end, query, is_action, name
    ep is None for movie-mode lines (no episode prefix).
    """
    line = line.strip()
    if not line or line.startswith("#"):
        return None

    # Try to match episode number (TV show mode)
    ep = None
    ep_match = re.match(r"ep?(\d+)\s+", line, re.IGNORECASE)
    if ep_match:
        ep = int(ep_match.group(1))
        rest = line[ep_match.end():]
    else:
        rest = line

    # Match timestamp or timestamp range
    ts_pattern = r"(\d{1,2}:\d{2}(?::\d{2})?(?:\.\d+)?)"
    range_match = re.match(rf"{ts_pattern}(?:\s*-\s*{ts_pattern})?\s+", rest)
    if not range_match:
        return None

    time_start = range_match.group(1)
    time_end = range_match.group(2)  # None if no range
    rest = rest[range_match.end():]

    # Check for action tag
    is_action = False
    action_match = re.match(r"\[action\]\s*", rest, re.IGNORECASE)
    if action_match:
        is_action = True
        rest = rest[action_match.end():]

    # Remaining is either a quoted dialogue query or a name
    query = None
    name = None

    quoted = re.match(r'"([^"]+)"(?:\s+(\S+))?', rest)
    if quoted:
        query = quoted.group(1)
        name = quoted.group(2)
    else:
        name = rest.strip() or None

    return {
        "ep": ep,
        "time_start": time_start,
        "time_end": time_end,
        "query": query,
        "is_action": is_action,
        "name": name,
    }


def timestamp_to_seconds(ts: str) -> float:
    """Convert MM:SS or HH:MM:SS to seconds."""
    parts = ts.replace(",", ".").split(":")
    if len(parts) == 3:
        return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
    elif len(parts) == 2:
        return int(parts[0]) * 60 + float(parts[1])
    return float(ts)


def slugify(text: str) -> str:
    """Convert text to a filename-safe slug."""
    text = text.lower().strip()
    text = re.sub(r"[''']", "", text)
    text = re.sub(r"[^a-z0-9]+", "_", text)
    return text.strip("_")


def find_episode_file(ep_num: int, media_dir: str) -> str | None:
    """Find the video file for a given episode number.

    Matches patterns like S01E02, E02, Ep02, Episode 2 in filenames.
    Requires an E/Ep/Episode prefix to avoid matching season numbers.
    """
    pattern = re.compile(
        rf"(?:E|Ep|Episode\s*)0*{ep_num}\b", re.IGNORECASE
    )
    for root, _, files in os.walk(media_dir):
        for f in sorted(files):
            if pattern.search(f) and f.endswith((".mkv", ".mp4", ".avi")):
                return os.path.join(root, f)
    return None


def find_all_episodes(media_dir: str, show_hint: str = None) -> dict[int, str]:
    """Find all episode video files in a directory.

    Args:
        media_dir: Directory to search
        show_hint: Show name to filter by (from header comment).
            Words are matched against directory/file names to avoid
            picking up episodes from unrelated shows.

    Returns dict mapping episode number to file path.
    """
    hint_words = []
    if show_hint:
        # Extract significant words (skip short/common words)
        hint_words = [
            w.lower() for w in re.findall(r"[a-zA-Z]+", show_hint) if len(w) > 2
        ]

    episodes = {}
    for root, _, files in os.walk(media_dir):
        for f in sorted(files):
            if not f.endswith((".mkv", ".mp4", ".avi")):
                continue
            # If we have a show hint, require at least one word to match
            # in the file path (directory or filename)
            if hint_words:
                full_path_lower = os.path.join(root, f).lower()
                if not any(w in full_path_lower for w in hint_words):
                    continue
            match = re.search(r"(?:E|Ep|Episode\s*)(\d+)", f, re.IGNORECASE)
            if match:
                ep = int(match.group(1))
                if ep not in episodes:
                    episodes[ep] = os.path.join(root, f)
    return episodes


def get_cached_subs(cache_key: str, cache_dir: str) -> list[dict] | None:
    """Load cached subtitle entries by cache key (e.g. 'ep01' or 'movie')."""
    json_path = os.path.join(cache_dir, f"{cache_key}.json")
    if os.path.exists(json_path):
        with open(json_path, "r", encoding="utf-8") as f:
            return json.load(f)
    return None


def cache_subtitles(
    cache_key: str,
    video_path: str,
    cache_dir: str,
    ffmpeg_path: str = "ffmpeg",
    srt_path: str = None,
) -> list[dict] | None:
    """Extract, cache, and return subtitle entries.

    Args:
        cache_key: Cache filename stem (e.g. 'ep01' or 'movie')
        video_path: Source video file
        cache_dir: Directory for cached srt/json files
        ffmpeg_path: Path to ffmpeg binary
        srt_path: External SRT file to use instead of extracting
    """
    os.makedirs(cache_dir, exist_ok=True)

    srt_out = os.path.join(cache_dir, f"{cache_key}.srt")

    if srt_path:
        # Use external SRT — copy to cache
        import shutil
        shutil.copy2(srt_path, srt_out)
    else:
        # Extract from video
        tracks = get_subtitle_tracks(video_path, ffmpeg_path)
        if not tracks:
            print(f"  No subtitle tracks found in {video_path}")
            return None

        # Find English non-SDH track
        eng_tracks = [t for t in tracks if t["language"] == "eng"]
        if eng_tracks:
            non_sdh = [t for t in eng_tracks if "sdh" not in t.get("title", "").lower()]
            chosen = non_sdh[0] if non_sdh else eng_tracks[0]
            track_idx = next(
                i for i, t in enumerate(tracks) if t["index"] == chosen["index"]
            )
        else:
            track_idx = 0

        extracted = extract_subtitles(
            video_path, output_path=srt_out, track_index=track_idx,
            ffmpeg_path=ffmpeg_path,
        )
        if not extracted:
            return None

    entries = parse_srt(srt_out)

    # Save as JSON for fast loading
    json_out = os.path.join(cache_dir, f"{cache_key}.json")
    with open(json_out, "w", encoding="utf-8") as f:
        json.dump(
            [
                {
                    "start": e["start"],
                    "end": e["end"],
                    "start_seconds": e["start_seconds"],
                    "end_seconds": e["end_seconds"],
                    "text": e["text"],
                }
                for e in entries
            ],
            f,
            indent=2,
        )

    print(f"  Cached {len(entries)} subtitle entries for {cache_key}")
    return entries


def build_manifest(
    clip_list_path: str,
    media_dir: str,
    project_dir: str,
    padding: float = 3.0,
    ffmpeg_path: str = "ffmpeg",
    srt_path: str = None,
) -> list[dict]:
    """Build a cut manifest from a clip list file.

    Args:
        clip_list_path: Path to the clip list text file
        media_dir: Directory containing episode video files, or a single
            movie file path (auto-detected from clip list format)
        project_dir: Project output directory (for cache, clips, etc.)
        padding: Seconds of padding around each clip
        ffmpeg_path: Path to ffmpeg binary
        srt_path: External SRT file (movie mode only)

    Returns:
        List of manifest entries
    """
    cache_dir = os.path.join(project_dir, "subs_cache")

    with open(clip_list_path, "r", encoding="utf-8") as f:
        lines = f.readlines()

    clips = []
    for i, line in enumerate(lines, 1):
        parsed = parse_clip_line(line)
        if parsed is None:
            continue
        parsed["_line"] = i
        clips.append(parsed)

    if not clips:
        print("No valid clips found in input file.")
        return []

    # Auto-detect mode from clip prefixes and header comments
    has_ep = any(c["ep"] is not None for c in clips)
    has_no_ep = any(c["ep"] is None for c in clips)

    # Check header comments for season indicators (e.g. "# Invincible S4")
    header_is_tv = False
    show_hint = None
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("#") and re.search(r"\b(?:S\d|season)\b", stripped, re.IGNORECASE):
            header_is_tv = True
            # Extract show name: everything before the season marker
            hint_match = re.match(r"#\s*(.+?)\s*\b(?:S\d|season)\b", stripped, re.IGNORECASE)
            if hint_match:
                show_hint = hint_match.group(1).strip(" —-")
            break

    if has_ep and has_no_ep:
        print("ERROR: Mixed format — some lines have episode prefixes and some don't.")
        print("Use episode prefixes for TV shows, or omit them for movies.")
        return []

    if not has_ep and not header_is_tv and os.path.isdir(media_dir):
        print("ERROR: Can't determine mode — no episode prefixes and media_dir is a")
        print("directory. For movies, pass the source file path (not a directory).")
        print("For TV shows, add a season marker to the header comment (e.g. '# Show S4').")
        return []

    movie_mode = not has_ep and not header_is_tv
    search_all = not has_ep and header_is_tv  # TV show, find episodes via search
    mode_label = "movie" if movie_mode else "TV show"
    if search_all:
        mode_label += ", cross-episode search"
    print(f"Parsed {len(clips)} clips from {clip_list_path} ({mode_label} mode)\n")

    # episode_files maps ep number -> file path (used by TV modes)
    episode_files = {}

    if movie_mode:
        # media_dir is the source file path in movie mode
        source_file = str(Path(media_dir))
        if not os.path.isfile(media_dir):
            print(f"ERROR: Source file not found: {media_dir}")
            return []

        # Cache subtitles (single file)
        has_dialogue = any(c["query"] and not c["is_action"] for c in clips)
        if has_dialogue:
            subs = get_cached_subs("movie", cache_dir)
            if subs is None:
                print("Caching subtitles...")
                cache_subtitles(
                    "movie", media_dir, cache_dir, ffmpeg_path, srt_path=srt_path,
                )
    elif search_all:
        source_file = None
        # Find all episodes and cache subs for all of them
        episode_files = find_all_episodes(media_dir, show_hint=show_hint)
        if not episode_files:
            print(f"ERROR: No episode files found in {media_dir}")
            return []
        print(f"Found {len(episode_files)} episodes: {sorted(episode_files.keys())}")
        for ep in sorted(episode_files):
            cache_key = f"ep{ep:02d}"
            if get_cached_subs(cache_key, cache_dir) is None:
                print(f"Caching subtitles for {cache_key}...")
                cache_subtitles(cache_key, episode_files[ep], cache_dir, ffmpeg_path)
    else:
        source_file = None
        # Determine which episodes need subtitles
        dialogue_eps = {c["ep"] for c in clips if not c["is_action"] and c["query"]}

        # Ensure subtitle caches exist
        for ep in sorted(dialogue_eps):
            cache_key = f"ep{ep:02d}"
            subs = get_cached_subs(cache_key, cache_dir)
            if subs is None:
                print(f"Caching subtitles for {cache_key}...")
                video = find_episode_file(ep, media_dir)
                if video:
                    episode_files[ep] = video
                    cache_subtitles(cache_key, video, cache_dir, ffmpeg_path)
                else:
                    print(f"  WARNING: Could not find video file for {cache_key}")

    # Build manifest entries
    manifest = []
    for clip in clips:
        ep = clip["ep"]
        entry = {
            "is_action": clip["is_action"],
            "padding": padding,
        }

        ref_seconds = timestamp_to_seconds(clip["time_start"])

        if clip["query"] and not clip["is_action"]:
            if movie_mode:
                # Search single subtitle file
                subs = get_cached_subs("movie", cache_dir)
                if subs is None:
                    print(f"  WARNING: No subs, skipping: {clip['query']}")
                    continue
                matches = search_subtitles(subs, clip["query"])
                if not matches:
                    print(f"  WARNING: No match for '{clip['query']}'")
                    continue
                best = matches[0]
                if len(matches) > 1:
                    best = min(
                        matches,
                        key=lambda m: abs(m["match"]["start_seconds"] - ref_seconds),
                    )
                entry["name"] = clip["name"] or slugify(clip["query"])

            elif search_all:
                # Search across all episodes, pick best match
                all_matches = []
                for ep_num in sorted(episode_files):
                    cache_key = f"ep{ep_num:02d}"
                    subs = get_cached_subs(cache_key, cache_dir)
                    if subs is None:
                        continue
                    for m in search_subtitles(subs, clip["query"]):
                        m["_ep"] = ep_num
                        all_matches.append(m)

                if not all_matches:
                    print(f"  WARNING: No match for '{clip['query']}' in any episode")
                    continue

                # Best by score, then by proximity to reference timestamp
                best = max(all_matches, key=lambda m: m["score"])
                ep = best["_ep"]
                entry["ep"] = ep
                entry["name"] = clip["name"] or f"ep{ep:02d}_{slugify(clip['query'])}"

            else:
                # Standard TV mode — search specific episode
                cache_key = f"ep{ep:02d}"
                subs = get_cached_subs(cache_key, cache_dir)
                if subs is None:
                    print(f"  WARNING: No subs for {cache_key}, skipping: {clip['query']}")
                    continue
                matches = search_subtitles(subs, clip["query"])
                if not matches:
                    print(f"  WARNING: No match for '{clip['query']}' in {cache_key}")
                    continue
                best = matches[0]
                if len(matches) > 1:
                    best = min(
                        matches,
                        key=lambda m: abs(m["match"]["start_seconds"] - ref_seconds),
                    )
                entry["ep"] = ep
                entry["name"] = clip["name"] or f"ep{ep:02d}_{slugify(clip['query'])}"

            entry["subtitle"] = best["match"]["text"]
            entry["start"] = best["match"]["start_seconds"] - 1.5
            entry["end"] = best["match"]["end_seconds"] + 1.5
            entry["search_score"] = best["score"]

        else:
            # Action clip or no query — use timestamps directly
            entry["subtitle"] = clip["name"] or ""
            entry["start"] = ref_seconds
            if clip["time_end"]:
                entry["end"] = timestamp_to_seconds(clip["time_end"])
            else:
                entry["end"] = ref_seconds + 15  # default 15s for action clips

            if movie_mode:
                entry["name"] = clip["name"] or f"action_{int(ref_seconds)}"
            elif ep is not None:
                entry["ep"] = ep
                entry["name"] = clip["name"] or f"ep{ep:02d}_action_{int(ref_seconds)}"
            else:
                # search_all action clip — no episode known, use name only
                entry["name"] = clip["name"] or f"action_{int(ref_seconds)}"

        # Source video path
        if movie_mode:
            entry["source"] = source_file
        elif ep is not None:
            video = episode_files.get(ep) or find_episode_file(ep, media_dir)
            if video:
                entry["source"] = str(Path(video))
            else:
                print(f"  WARNING: No video file for ep{ep:02d}")

        # Output path
        entry["output"] = str(Path(project_dir) / "clips" / f"{entry['name']}.mkv")

        manifest.append(entry)
        tag = "ACTION" if entry["is_action"] else "DIALOGUE"
        ep_label = f" (ep{ep:02d})" if ep is not None and search_all else ""
        print(f"  [{tag}] {entry['name']}: {entry['start']:.1f}s - {entry['end']:.1f}s{ep_label}")

    return manifest


def main():
    parser = argparse.ArgumentParser(
        description="Build a cut manifest from a clip list"
    )
    parser.add_argument("clip_list", help="Path to clip list text file")
    parser.add_argument(
        "media_dir",
        help="Episode directory (TV) or source video file (movie)",
    )
    parser.add_argument("project_dir", help="Project output directory")
    parser.add_argument(
        "--padding", type=float, default=3.0, help="Padding seconds (default: 3)"
    )
    parser.add_argument("--output", "-o", help="Output manifest path (default: project_dir/cut_manifest.json)")
    parser.add_argument("--srt", help="External SRT subtitle file (movie mode)")
    args = parser.parse_args()

    config = load_config()

    manifest = build_manifest(
        args.clip_list,
        args.media_dir,
        args.project_dir,
        padding=args.padding,
        ffmpeg_path=config["ffmpeg_path"],
        srt_path=args.srt,
    )

    if not manifest:
        print("\nNo manifest entries generated.")
        sys.exit(1)

    output_path = args.output or os.path.join(args.project_dir, "cut_manifest.json")
    os.makedirs(os.path.dirname(output_path), exist_ok=True)
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2)

    print(f"\nManifest written: {output_path} ({len(manifest)} clips)")


if __name__ == "__main__":
    main()
