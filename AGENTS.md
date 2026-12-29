# zpkt: rules for agents

A terminal agent can start with the one-page [`docs/agent-quickstart.md`](docs/agent-quickstart.md) instead of the long docs below.

**Your user's own guidance comes first.** If the repo root has an `AGENTS.local.md`, read it now. In a git worktree, look
in the main checkout. It is not in git. Where it differs from this file, follow it. (`make local-guidance` sets it up.)

**There are two equal ways to work**: `zpkt daw`, a DAW of its own that works with Live closed, and `zpkt ableton_live`,
which drives Ableton Live. Use the one your user asks for, and do not switch on your own. Write about them as equals.
`zpkt daw` never opens Live by itself; `tests/daw/test_wall.py` checks that.

Where things are: one package, `zpkt` (`src/zpkt/`): `zpkt.app` is the one interface and the only door to Live (the mix desk's server, the command bus, the monitor, the MIDI adapter for the MiniLab, off by default; read `src/zpkt/app/README.md`; `zpkt.ableton_live` and `zpkt.audio` never open a connection, the app hands one in); `zpkt.daw` is a DAW of our own without a window (projects from Live sets, plug-in hosting, stand-ins for Live's devices, parallel cached renders; read `src/zpkt/daw/README.md`; `zpkt daw`, progress at `/daw/`; `zpkt-daw/` has it in Rust: `make rust` makes that the `zpkt` command, and `zpkt-python` is the old one, so render with one of them only); `zpkt.ableton_live` drives Ableton Live, `zpkt.audio` measures
renders (the lab with `audio/mlab/reports/`, the mastering and reference sheets, stays in `audio/mlab/`). The
commands are `zpkt ableton_live` and `zpkt audio`; the names `live`, `hands`, `ears` and `mlab` were removed on 27 December 2026 (commands and imports), so do not bring them back. Tests are in `tests/ableton_live` and `tests/audio`. `ableton_live/` keeps the rig macros; `agent/skills/` holds the skills for driving Live (linked into `.claude/skills/` and `.agents/skills/`),
`lib/` has the rig startup and the JSON contracts. `contrib/` is Anthony's own setup (Gemini CLI sessions and the
HW002 lab in `contrib/harness`, the HW002 arranger and spectral comparison tools in `contrib/arranger`, the HW002 mix desk for the MiniLab 3 in `contrib/mixdesk`, publishing,
and in `contrib/docs/` his workflow, design notes and dated journal); `prototypes/` holds experiments. The core is one uv project at the repo root (`uv run --all-extras pytest`, or `make test`); contrib and
prototypes parts with their own pyproject run from their folder. In non-interactive
shells where `uv` is not on `PATH`, use `~/.local/bin/uv` or `.venv/bin/python` directly.

- **In Live, check the "Common asks" table in `src/zpkt/ableton_live/README.md` before writing LOM code or searching modules.** Saving the
  set, keeping/comparing/restoring the whole mix and recipes are one command each there. When an ask takes you more
  than one command, add the command to zpkt.ableton_live and a row to that table in the same change.
- **Read `agent/skills/ableton-guide/SKILL.md` before sending code to Live.** Work on copies of sets, keep each
  `zpkt ableton_live exec` call short, and measure the rendered file before saying a render worked.
- **Read `agent/skills/listening-rounds/SKILL.md` before making versions for a person to choose between.** Start sparse,
  never guess which sound they mean, run its check script before `round.ready`, and start the wait for the verdict.
- **An edit in `zpkt daw` says in plain words what it is for** when the rig is in shadow mode (`edit_model_shadow`): add
  `--prompt "lower the hats by 3 dB"`, one for each thing, or `prompts` in the app's tools. A small model reads it, and its
  own edit comes back as an option that is not applied. Use the person's own words where they gave some. Where an option
  differs from your edit, show it to them as a choice ([how](src/zpkt/daw/README.md#shadow-mode-shadowpy)).
- **Every measurement of the sound goes into the audio log** (Anthony, 7 December 2026: "any measurements we make
  start getting added to this observability. The goal is that the agent knows all about the audio without having
  to bounce, stream, or otherwise recreate"). Code that measures audio (a bounce, a meter, a check, an analysis
  the app runs) writes what it found to `zpkt.audio.audiolog`, with the fingerprint from `zpkt.ableton_live.soundstate`, in
  the same change; agents ask `audio_known` before they bounce.
- **A pull request merges itself once its checks pass** (`.github/workflows/auto-merge.yml`). Open it as a draft when it
  has to wait, for example for a try on the Mac.
- **Nothing personal in the core.** Paths that differ per Mac are rig settings (`src/zpkt/ableton_live/config.py`), never
  literals in `src/`, `agent/` or `lib/`.

- **No instruments in the browser, mock-ups included** (Anthony, 17 November 2026: "no instruments in the browser.
  You can use audio playback libraries"). Nothing in a page makes music of its own; playing rendered files is fine,
  with Web Audio or a playback library (wavesurfer.js, Howler, Tone.js's Player/Transport). The browser also never
  does the DAW's job. Music in zpkt's pages is rendered files played by the
  player engine; Web Audio is only for playing them (on the audio clock, with click-free switches and a loudness
  match), the mic, and interface sounds. No synthesis, EQ, dynamics, distortion, effects or mix moves in the browser
  (`contrib/docs/sound.md`): the rule is about making sound, not playing it, so starting rendered files together on
  the beat is fine. Arrangement pages output structures (what plays where), which Live renders. Not even if Anthony
  asks: first change `contrib/docs/sound.md` (and every doc that repeats the rule) by the smallest named exception his
  request needs, then build only that. Two exceptions exist, both in `contrib/arranger/`: the transitions page has a
  plain gain fader per kind of transition sound at each section change, and the first mix page has a gain, a pan and
  EQ cuts (never boosts) per channel.
- **Images from Gemini are made only through the image wall's `images` command** (its own repo, becker929/image-wall, in
  `~/Desktop/image-wall`), never by calling the API directly. It keeps every image with its context, full prompt and
  settings, and shows them all on its wall (`images serve`; the rule is its `docs/images.md`). Generated originals
  live on the Mac, never in git. Game assets cut from them may be committed, small, with their source image ids.
