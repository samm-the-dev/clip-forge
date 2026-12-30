# Clip Forge

Video clip extraction pipeline: Keep notes → ffmpeg cuts → DaVinci Resolve → animated AVIFs (published format) and MP4s. WebP is optional (`--format webp`); GIF copies are not made in this repo (the bio repo converts for the website).

Use `/clip-forge <project-name>` to run the full guided pipeline.

@.toolbox/ai-context/CLAUDE.md
@.toolbox/ai-context/python-reference.md

## Media Path Gotchas

- **VLC requires backslash paths on Windows.** `build_manifest.py` normalizes paths via `pathlib.Path()` to ensure consistent backslashes. If writing manifests manually, use `str(Path(path))` or `path.replace("/", "\\")`.
- **`find_episode_file` regex is loose.** It matches `[ES]\d*0?N\b` via `os.walk`, so passing a broad directory like `D:/Shows` can match the wrong show (e.g., `S02E02` from Adventure Time when looking for `S04E02` of Invincible). Pass the most specific media directory possible — a season folder, not the entire library root.

## Discord Animation Limits

- **Keep animations at 2,000 frames or fewer.** Discord appears to drop everything after that, so the clip cuts off early (a 2,853-frame, 60 fps AVIF did). That is 80s at the standard 25 fps. The figure comes from third-party reports, not Discord docs.
- **Check every output** before sharing: `encode_avif.py` warns above the limit; trim or split the clip and keep 25 fps. Then play it through once in Discord.
- **AVIF standard is 720p** (1280 wide, the default export). The files are also hosted on the user's personal site, where the full quality is wanted.
- **Encode AVIF at 25 fps** (the `encode_avif.py` default). At 24 and 60 fps, Discord played clips slightly fast; 25 fps played correctly. Likely cause (inferred): Discord rounds frame durations to whole milliseconds, and 25 fps is exactly 40 ms.

## Output Folders

Final artifacts go in the user's media library, not `C:/temp` (that is for trials and masters). Match the existing show folder; add a season folder for seasoned shows.

- **MP4 with audio and burned-in subtitles:** `~/Videos/<group>/<show>/<season>/`
- **AVIF:** `~/OneDrive/Pictures/<group>/<show>/<season>/`

`<group>` is `Movies & TV` for films and series, `Dropout` for Dropout shows (e.g. `Dropout/Make Some Noise/S4/`).
