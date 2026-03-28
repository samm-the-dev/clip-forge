# Todo

- [x] Extend build_manifest.py to support movie mode (single source file, no ep prefix)
- [ ] Add Frankenstein subtitle style to config.json property_styles (1790 Royal Printing Caps)
- [ ] Investigate Resolve API loop setting (PlaybackInfiniteLoops not exposed — must be set manually in UI before export)
- [ ] Fix find_episode_file regex — too loose when walking broad media dirs (matched Adventure Time S02E02 instead of Invincible S04E02)
- [ ] Fix get_subtitle_tracks ffprobe encoding crash — cp1252 codec fails on non-ASCII stderr, corrupts stdout (None), crashes cache_subtitles
