# Clip Forge

Video clip extraction pipeline: Keep notes → ffmpeg cuts → DaVinci Resolve → animated WebPs.

Use `/clip-forge <project-name>` to run the full guided pipeline.

@.toolbox/ai-context/CLAUDE.md
@.toolbox/ai-context/python-reference.md

## Media Path Gotchas

- **VLC requires backslash paths on Windows.** `build_manifest.py` normalizes paths via `pathlib.Path()` to ensure consistent backslashes. If writing manifests manually, use `str(Path(path))` or `path.replace("/", "\\")`.
- **`find_episode_file` regex is loose.** It matches `[ES]\d*0?N\b` via `os.walk`, so passing a broad directory like `D:/Shows` can match the wrong show (e.g., `S02E02` from Adventure Time when looking for `S04E02` of Invincible). Pass the most specific media directory possible — a season folder, not the entire library root.

## Completed Projects

- **One Piece S1** — 18 clips, TV show workflow
- **Frankenstein (2025)** — 5 clips, movie workflow, font: 1790 Royal Printing Caps
- **One Piece S2** — 18 clips, TV show workflow, RT Dyans font
- **Invincible S4** — 4 clips, TV show workflow, episodes in per-episode folders
