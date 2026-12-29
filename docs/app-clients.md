# Talking to Live through the app

I want one door to Live: `zpkt app`. Everything else is a client of it. The app queues each job, holds one lock, and
writes down who asked. This page is for a program that used to open its own connection: zpkt-demo,
a script.

## Step A: the one-line switch

Your code builds a `LiveClient` and runs code strings. Change that one line.

```python
# before
live = LiveClient()
# after
live = LiveClient.via_app("booth")        # or "demo"
```

`via_app(who)` returns a transport with the same `run(code)` and `execute(code)`. Every other call stays. The code
runs in the app's connection, under its lock, as a `live.run` command stamped `booth` (or `demo`, `cli`, `agent`).
The name picks the token file the client sends, and the app stamps the call by that token.
Each transport has a group, so what one program does in one run is one group in the app's history.

To switch without touching the code, set `ZPKT_LIVE_VIA=app` and build the client with `LiveClient.default("booth")`.
`ZPKT_LIVE_VIA=direct` (or unset, through `default`) keeps the old direct connection.

For a program that builds its own client: where it builds `LiveClient(...)` (it passes `host` and `port` today), use
`LiveClient.via_app("booth")`; `host` and `port` are not needed, the app has them. For zpkt-demo, the same with
`"demo"`. I did not edit those repos.

If the app is down, a call returns an error that starts with "Cannot reach the zpkt app" (`run` raises `LiveError`).
Nothing is sent to Live behind its back.

## Step B: named jobs, no Live code

When a repo only needs a few jobs, it imports `zpkt.app.client` (standard library only) and sends them by name:

```python
from zpkt.app.client import AppClient

app = AppClient("booth")
app.open_set("booth_set")
app.set_tempo(128)
status, reply = app.render_loop("loop.wav", start=0, length=32)
```

| Job | Method | Route (POST under /api/v1) | Does |
|---|---|---|---|
| run | `run(code)` | `/live/run` | a code string, queued, locked, logged |
| read | `submit("live.read", ...)` | `/live/read` | code that only reads (refused if it writes) |
| open set | `open_set(name)` | `/live/open-set` | open a set and wait until Live answers |
| render loop | `render_loop(out, start, length)` | `/live/render-loop` | Live's Export, loop brace or a range |
| set tempo | `set_tempo(bpm)` | `/live/tempo` | `song.tempo` |
| transport | `transport("play"/"stop"/"seek"/"loop")` | `/live/transport` | play, stop, seek, loop |
| checkpoint take / put | `checkpoint_take()`, `checkpoint_put(state)` | `/checkpoint/take`, `/checkpoint/put` | the mix as data, and back |
| sound test apply | `sound_test_apply(name, state=, spec=)` | `/sound-test/apply` | a sound test's values, next render |
| describe | `describe(keys)` | `/describe` | kind, range and unit of each control |

Every job takes `expect_set` in its args: the set it is for. If Live has another open, the app answers 409 and sends
nothing. A job that changes Live and names no set is held to the set the app last saw open: the desk's set when the
app starts, then the set the app opened (`open_set`), or one a caller named and Live had. `zpkt ableton_live open` and
`session.open_set` through `via_app` tell the app too. A read that names no set looks at whatever is open. A reply is `(status, JSON)`. A refusal is a status, never an exception; only an unreachable app raises
`AppDown`. The shapes are in `lib/contracts/app-api.schema.json`.

## Who may ask, and how

- `who` is `cli`, `booth`, `demo` or `agent`. The web page is `you`, and cannot run these jobs.
- The app decides who you are by your token, not by what the request says. Each caller has its own token file in
  `~/.config/zpkt/` (mode 0600, made when the app starts; `ZPKT_CONFIG_DIR` names another folder): `app-token` for
  the `zpkt` command, `app-token-booth`, `app-token-demo` and `app-token-agent`. `AppClient("booth")` reads
  `app-token-booth`. A request may still say `who`, but only its own name: the cli's token asking as `booth` gets
  403. `you` and `minilab` are never accepted. A token is never logged.
- The files all belong to you, so this keeps callers apart; it is not a wall against a program that runs as you.
- An agent may read and make pages, and may send one move on its own: `live.change`, a batch of value and device
  steps that the app checks whole and keeps as one History row (`src/zpkt/app/README.md`, "A batch of changes").
  Every other change needs `approval: "user"`, and an agent cannot send that word; it is yours. In Ask you give it
  with a tap: the agent's `propose_live` tool shows a batch that removes a device, makes a track or runs code as a
  card in the chat, and the app sends `live.propose` with your word only after "Do it". "Always" on such a card
  also keeps its code as an ability, which the agent may run again with new arguments and no card (`ability.run`,
  the second move it may send on its own); you take that back by removing the ability in Ask. For an alternative
  to hear, it makes a page with compare options and you press the pad.
- A coding agent in a terminal runs with `ZPKT_AGENT=1` (Ask sets it for the assistants it starts). The `zpkt` command
  is then `agent`, not `cli`, and a `zpkt ableton_live` command that changes Live stops before it starts, with or without
  `--direct`, and names the app's `change_live` and `propose_live` tools. Code that only reads still runs, and so does
  `zpkt page make`. It is a guard against accidents, not a wall: the variable can be unset.
- The API listens on `127.0.0.1:8984` (`ZPKT_API_PORT`; the client finds it with `ZPKT_APP_URL`). It turns away any
  other Host name. `ZPKT_APP_URL` names this API only; the pages server on 8985 is `ZPKT_DESK_URL`.
- The pages server (8985) takes a write from its own pages (same-site Origin) or with a caller's Bearer token. A
  script without either gets 401: use the API.
- Every call but `/health` carries the caller's token. The client reads the file and sends it.

## The `zpkt` command

`zpkt ableton_live ...` commands that change Live go through the app. With the app down they stop and say so. `--direct`
talks to Live itself for repair and warns that the change is not recorded. Commands that only look (`ping`,
`check`, `describe`, `selection`, `checkpoint take`, `checkpoint diff`, `device list`, `page lint`, `sound-test params`, and
`exec` of code that only reads) may run direct. Names, flags, output and exit codes are the same.

`ZPKT_LIVE_VIA=direct` makes every command direct without the warning: the old way, for a program that has not
moved yet (Zpkt web's `zpkt ableton_live sound-test` calls, until the app runs beside it).
