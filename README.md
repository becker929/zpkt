# zpkt

Tools for making techno with an agent at the controls. I built zpkt to finish my own tracks:
an agent changes the song, renders it, measures the render and shows me the result, and I
decide by ear.

There are two ways to work, side by side. Pick the one that fits, or use both:

| | [`zpkt daw`](src/zpkt/daw/) | [`zpkt ableton_live`](src/zpkt/ableton_live/) |
|---|---|---|
| **What it is** | A DAW of its own, without a window. It reads a Live set, hosts your plug-ins and renders. | A driver for Ableton Live 12. It works in the set you have open. |
| **Pick it to** | Try many versions fast: it renders in parallel, and after an edit only what changed. | Use everything Live has, and see and touch the song in Live's window. |
| **Live** | Not needed. It never opens Live by itself. | Has to be running. |
| **To know** | It has its own version of some of Live's devices. Another one needs a stand-in in the project; without one, the render stops and names it. | One thing at a time, and an export takes as long as Live takes. |
| **First run** | [A song in `zpkt daw`](#a-song-in-zpkt-daw) | [A song in Ableton Live](#a-song-in-ableton-live) |

Both are in one Python package, `zpkt`. These are its parts:

| Part | What it does | Start here |
|---|---|---|
| [`zpkt.daw`](src/zpkt/daw/) | The DAW without a window: projects from Live sets, plug-in hosting, edits, parallel renders from a cache, export back to a Live set. | `zpkt daw import SET` |
| [`zpkt.ableton_live`](src/zpkt/ableton_live/) | Drives Live from Python or the shell: run code against the open set, set knobs, edit time, export audio, edit `.als` files offline. | `zpkt ableton_live ping` |
| [`zpkt.audio`](src/zpkt/audio/) | Measures a render with calibrated meters (loudness, true peak, dynamics, spectra, a mix against references), and places it among your own reference tracks with a profile and an embedding. Its mastering lab is [`audio/mlab/`](audio/mlab/). | `zpkt audio measure take.wav` |
| [`zpkt.app`](src/zpkt/app/) | The one interface, and the one door to Live. It grew from the mix desk's server: the Hear bar, the Desk and Pages (with compare options), the Song, Ask (Claude and Gemini), the MiniLab, and an API for the `zpkt` command, the booth and the demos. Everything else is its client. `--without-live` runs it for `zpkt daw` alone. | `zpkt app` |
| [`agent/`](agent/) | Skills and rules that let Claude Code (or another agent) drive Live through `zpkt ableton_live` without crashing it. | open the repo in Claude Code |

macOS only. You need [uv](https://docs.astral.sh/uv/), and Ableton Live 12 for the parts that drive it. The repo is
one uv project, so nothing is installed globally. Another repo can depend on it by git URL:
`zpkt[ableton_live] @ git+https://github.com/becker929/zpkt`. The extra `ableton_live` is light, and `audio` brings
librosa, scipy and onnxruntime.

## First run

```bash
git clone https://github.com/becker929/zpkt && cd zpkt
uv sync --all-extras
```

### A song in `zpkt daw`

Take any Live set. Live can stay closed, and the set is only read.

```bash
uv run zpkt daw import ~/Music/my_song/my_song.als    # a project, in a folder daw/ beside the set
uv run zpkt daw plan my_song                          # what it can render, and what still needs a stand-in
uv run zpkt daw render my_song --end 32               # Main, beats 0 to 32, as a WAV file
uv run zpkt daw set my_song "Kick.volume=-3dB"        # an edit; render again to hear it
uv run zpkt daw export-set my_song ~/my_song_2.als    # back to a new Live set
```

`render` prints where its files are, and `uv run zpkt audio measure FILE` measures one.
[`src/zpkt/daw/README.md`](src/zpkt/daw/README.md) has the rest.

### A song in Ableton Live

```bash
src/zpkt/ableton_live/remote_scripts/install.sh
```

Start (or restart) Live. In Settings → Link, Tempo & MIDI, pick **AbletonLiveMCP** as a Control
Surface on a free row, with Input and Output set to None. Then:

```bash
uv run zpkt app                                       # in a second terminal: the app, the one door to Live
uv run zpkt ableton_live ping                                 # pong in 200 ms
uv run zpkt ableton_live exec "result = song.tempo"           # any Python against Live's object model
uv run zpkt ableton_live export take.wav --start 8 --length 32    # 32 beats through Live's Export dialog (needs the app)
uv run zpkt audio measure ~/Music/zpkt/renders/take.wav   # calibrated loudness, true peak, dynamics, spectra
uv run zpkt audio analyze ~/Music/zpkt/renders/take.wav   # a profile: band shares, spectra, an embedding
```

Commands that change Live go through the app and refuse when it is not running; reads and `ping` do not need it.
(`--direct` skips the app and is not recorded.) [docs/getting-started.md](docs/getting-started.md) walks through each
step, the permissions macOS asks for, and what to do when a step fails.

## How the parts fit

`zpkt.daw` and `zpkt.ableton_live` make the sound, and `zpkt.audio` measures it. The parts exchange files and
JSON, and the JSON is pinned by schemas in [`lib/contracts/`](lib/contracts/). An agent sits on
top and calls them through their CLIs.

`zpkt.app` sits above both and owns the connection to Live. Adapters (the web, the MiniLab, the agents, the API) turn
what they hear into commands; one bus stamps who sent each, runs the checks (who, the agent rule, the wrong-set
guard, the lock) and logs it. The libraries never open a connection. The changing `zpkt` commands go through the app
and refuse when it is not running; `--direct` or `ZPKT_LIVE_VIA=direct` is the old way, and it is not recorded. Read
[src/zpkt/app/README.md](src/zpkt/app/README.md) before changing it.

Two rules keep the loop honest:

- **Trust the rendered file, not a report.** After every change that matters, render and measure.
- **Anything measurable is a measurement.** Loudness, peak and distance from references are
  `zpkt audio`'s job. What is left for a person is taste: choosing between versions that already pass.

I work through a track in seven steps: audio collage, drums, arrange, kick, mix, master,
release ([contrib/docs/workflow.md](contrib/docs/workflow.md)). `zpkt ableton_live library inventory` reads a folder of Live
projects and says where each track is in those steps.

## What is in the repo

| Folder | What | Status |
|---|---|---|
| [`src/zpkt/`](src/zpkt/), [`tests/`](tests/), `agent/` | The package and its tests, and the skills. | Supported. Tests run on every push. |
| [`ableton_live/`](ableton_live/), [`audio/`](audio/) | What is not Python package code: the rig's Hammerspoon macros, examples and the schema tools; the mastering lab (`audio/mlab/`: guides, reports, calibration checks). | Supported. |
| [`lib/rig/`](lib/rig/) | Brings Live up on a headless Mac (virtual display, audio clock check). | Supported; written for my Mac mini. |
| [`lib/contracts/`](lib/contracts/) | The JSON schemas the parts exchange. | Supported. |
| [`contrib/`](contrib/) | My own setup around the core: phone pages for Gemini and the HW002 lab, the HW002 mix desk and arranger. | Works on my Mac. Read it for ideas; expect to adapt it. |
| [`zpkt-daw/`](zpkt-daw/) | `zpkt daw` in Rust, a part at a time. First: a `zpkt` command that starts no Python for a render. | New; optional (`make rust`). |
| [`prototypes/`](prototypes/) | Experiments beside the main path: a sound-library browser. | Runs; it says what state it is in. |
| [`docs/`](docs/) | The getting-started guide, [how clients reach the app](docs/app-clients.md) and a [hand-run walkthrough](docs/walkthrough.md). My workflow, design notes and dated journal are in [`contrib/docs/`](contrib/docs/). | |

## Working rules

- Work on copies of Live projects, never the originals.
- Measure the rendered file's peak before you believe a render worked. A silent bounce looks
  fine in every log.
- Calibrate a measure against a known answer before you use it (`zpkt audio calibrate`).
- Keep audio, models and data out of git (see `.gitignore`).
- Every service listens on loopback only and needs a secret ([SECURITY.md](SECURITY.md)).
  `zpkt ableton_live` runs arbitrary Python inside Live, so anything that can reach it can run code as you.

## Tests

```bash
make test        # zpkt.ableton_live, zpkt.audio and zpkt.app (the calibrated meters too): no Live, no audio files, no network
make quick       # lint, types and the tests the core and the mix desk need (about 2 minutes)
make test-all    # every part, contrib and prototypes included
```

## More

- The design and its history are written up on
  [anthonybecker.me](https://anthonybecker.me/notes/three-eras/) (notes 15 to 19).
- zpkt grew out of several repos (a Live driver, an audio measurer, taste, autodaw, hammerspoon-config). Every import
  kept its history: `git log --follow -- <file>` goes back to 2025.
- The Remote Script in `src/zpkt/ableton_live/remote_scripts/AbletonLiveMCP/` is from
  [opendining/ableton-mcp-server](https://github.com/opendining/ableton-mcp-server) (MIT).

MIT licensed ([LICENSE](LICENSE)).

One part of the Rust program is not. It stretches clips with [Rubber Band](https://breakfastquay.com/rubberband/),
which is under the GPL. This repository holds none of its source: `cargo build` fetches it from its makers. You may
build and use such a program as you like. If you pass it on, the GPL covers the whole program: its source has to come
with it. `cargo build --no-default-features -p zpkt-cli` leaves Rubber Band out, and then clips cannot be stretched.
