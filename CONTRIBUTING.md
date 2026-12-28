# Contributing

zpkt is the system I make my own tracks with, so it moves in whatever direction a track needs.
Bug reports and small fixes to `zpkt daw`, `zpkt ableton_live`, `zpkt audio` and `agent` are welcome. For anything larger,
open an issue first.

## Setup

```bash
make setup    # each core part's environment, and the Live Remote Script
make test     # zpkt.daw, zpkt.ableton_live, zpkt.audio, zpkt.app
```

The core (`src/zpkt/`) is one uv project with one lockfile at the repo root:
`uv run --all-extras pytest tests/ableton_live` runs one part. contrib parts with their own pyproject run from their folder.

## What a change needs

- **Tests that run offline.** Nothing in the suites talks to Live, reads a real project or
  needs audio files or models. `zpkt ableton_live` tests use a fake Remote Script and fake GUI; `zpkt audio`
  tests synthesise their audio.
- **Imports go down.** Each package has a place in the layers ("How it fits" in `src/zpkt/app/README.md`), and
  `tests/app/test_boundaries.py` checks it. Shared code goes below the packages that share it.
- **Contracts stay current.** The schemas in `lib/contracts/` are generated from each part's
  models (`ableton_live/tools/gen_schemas.py`, `audio/scripts/gen_schema.py`). A test fails if a
  committed schema is stale.
- **No personal paths.** What differs per Mac goes in `~/.config/zpkt/rig.toml`
  (`src/zpkt/ableton_live/config.py`), not in code.
- **No audio, models, databases or `.als` files** in git, apart from the tiny synthetic fixtures
  already there.
- **A measure is calibrated before it is used.** New meters (`src/zpkt/audio/meters/`) come with a known-answer
  check (`zpkt audio calibrate`).

## Anything that touches Live

`zpkt daw` must not: no command of it opens Live by itself (`tests/daw/test_wall.py`). For the parts that do, try it on
a copy of a set. Keep each LOM call short, and read
`agent/skills/ableton-guide/SKILL.md` first: most ways of crashing Live are already listed there.

Security reports: see [SECURITY.md](SECURITY.md).
