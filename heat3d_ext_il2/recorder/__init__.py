"""
IL-2 Great Battles flight recorder: read-only, from the game's three official outputs, merged into one `.3dheat`
per mission (docs/recorder.md).

- `report`     the mission report text logs (`mission_text_log = 1`): every line, every AType, every field
- `telemetry`  the telemetry and motion UDP outputs (the own aircraft at up to 50 Hz, its hits, guns, bombs)
- `acmi`       the game's own Tacview recording (`tacviewrecord = 1`): every unit's place over its whole life
- `capture`    the live UDP listener: every datagram with its arrival time, kill-safe, its own cost measured
- `cfg`        install / remove / status of the startup.cfg keys (backup + undo, never while the game runs)
- `geo`        game metres to latitude/longitude, the theatre and the geo origin
- `merge`      the three into one table + side tables, the coverage summary
- `watch`      finished missions found and converted by themselves
- `inventory`  what each route exposes (from the game's own format strings and specs) and what is recorded
"""

RECORDER_VERSION = "1.0.0"
