"""The tools an agent has: seven app commands, and the key that lets a session call them.

An agent reaches the app through a small MCP server (mcp.py) that calls `POST /app/ask/api/tool`. Each call carries
the session's id and its token. The gate checks the token, keeps only the eight tools below, and submits the command
to the bus as `agent`, grouped by the session. Four of them change nothing in Live: make a page, read the state,
read the measurement, measure an audio file. One renders: `bounce_audio` bounces the mix or named tracks over a range
of bars and answers with each file's path and about twenty numbers, never the audio (zpkt.app.bounce_commands; it
changes no value of the mix, and why an agent may: zpkt.app.effects). The other two are the two tiers of changing
Live (Anthony, 26 November 2026):

- `change_live`, act then undo: a batch of steps (set values; add, bypass, enable or reorder devices) in one call,
  which the app checks whole, runs one short step at a time and keeps as one History row that one undo takes back
  (zpkt.app.change; why an agent may: zpkt.app.effects).
- `propose_live`, ask first: a batch that may also remove a device, make a track or run code (zpkt.app.propose).
  The gate has the app check it whole (`live.propose.check`, a read). A batch that passes is shown as a card in the
  chat through the permission desk (permissions.py), and the call blocks, for at most PROPOSE_WAIT_S, until the
  person taps. Only after "Do it" does the gate send `live.propose` with the person's word (`approval`), still as
  `agent`. After "Don't", with no answer, or when the turn is stopped, nothing is sent and the reply says so. What
  came of it goes into the transcript as a `proposal` event, so the card shows it. Nothing of Live is held while
  the card waits: the bus is free for every other command.

Abilities are more tools, one each (Anthony, 26 November 2026: "an 'Always' button which adds the code to an auto
allowed set, as new abilities with documentation and everything, run the same as other tools"). A proposal with a
code step offers a third answer, "Always": the batch runs as after "Do it" (the gate adds `always` to the command;
an agent's own `always` never gets through), and each code step that ran is kept as an ability
(zpkt.app.abilities). From then on the tool list has `ability_<name>` for it, with a description made from what was
kept and an input schema made from its parameters (`ability_tool`). A call of one goes to `ability.run` as `agent`
with no card and no wait, in every mode: the tap on "Always" was the standing yes. The person takes it back by
removing the ability (`ability.remove`, which an agent cannot ask for). `abilities_markdown` is the same list as a
page to read: what the agent may do on its own now.

An agent cannot name any other command: `mix.set`, `transport`, `live.run` and the rest are not here and are
refused. Nothing in this package imports zpkt.ableton_live.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import Any

from zpkt.app.abilities import TOOL_PREFIX as ABILITY_PREFIX  # an ability's tool is named ability_<name>
from zpkt.app.bus import APPROVED_BY_USER, Bus, Command, Reply

BOUNCE_TAKES_S = 240.0  # an export in Live: 13 s a file and 0.1 s per second of audio, at most four files of 600 s
PROPOSE_WAIT_S = 240.0  # how long a proposal waits for the tap (Gemini CLI gives an MCP call 10 minutes in all)
YES: dict[str, Any] = {"id": "yes", "name": "Do it", "kind": "allow_once"}
ALWAYS: dict[str, Any] = {"id": "always", "name": "Always", "kind": "allow_always"}
NO: dict[str, Any] = {"id": "no", "name": "Don't", "kind": "reject_once"}
PROPOSE_OPTIONS = [YES, NO]  # a proposal with code that can be kept also offers ALWAYS, between the two
ABILITY_TOOL = re.compile(re.escape(ABILITY_PREFIX) + r"[a-z][a-z0-9_]{0,39}")


@dataclass(frozen=True)
class Tool:
    name: str  # what the agent calls it
    kind: str  # the bus command it is
    description: str
    schema: dict[str, Any]  # JSON Schema of its arguments
    check: str = ""  # for a tool that waits for the person's tap: the read that checks the ask and writes its card
    wait_s: float = 0.0  # ... and how long the person has. mcp.py's HTTP timeout is longer by this much
    takes_s: float = (
        0.0  # for a tool whose own work is long (a bounce is an export in Live): the timeout is longer by this
    )


@dataclass(frozen=True)
class Answer:
    """What came of a card the person was shown."""

    card: str  # the card's id in the transcript (the `permission` event's)
    choice: str | None  # the option tapped; None when nobody tapped
    stopped: bool = False  # the turn was stopped while the card waited


# (session, card, options, seconds to wait) -> the answer; None when no turn of that session is running.
Asker = Callable[[str, dict[str, Any], list[dict[str, Any]], float], Answer | None]
Teller = Callable[[str, dict[str, Any]], object]  # (session, event): into the transcript


PROMPTS: dict[str, Any] = {
    "type": "array",
    "items": {"type": "string"},
    "description": 'What the edit should do, in plain words, one for each thing: "lower the hats by 3 dB". '
    "The person's own words where they fit.",
}
TOOLS: tuple[Tool, ...] = (
    Tool(
        "make_page",
        "page.draft",
        "Make a page of controls for the open set, or change one you made. It is checked against Live's own names "
        "and ranges and saved only when it has no error. `spec` has a title and groups of controls; each control has "
        "a `target` (a state key such as 'Kick bus/volume') and may say its `role`, `weight` (1 to 3), `label` and "
        "`range`. It cannot say widget, colour, size or MIDI slot. To let the person try an alternative, add "
        "`compare`: {name, states: [{name}, {name, writes: [{target, to}]}]} with 2 to 8 options, one pad each; `to` "
        "is the raw number read_state gives (r); a state with no writes is the mix as it is now. To change a page "
        "you made, send the whole spec again with its `id` (from the earlier reply): the page is replaced where it "
        "is. Nothing in Live moves: the person's press on a pad switches the mix. The reply has `markdown`, a link "
        "to the page (/app/#page=<id>): put it in your answer so the person can open the page on the Desk and the "
        "MiniLab.",
        {
            "type": "object",
            "properties": {"spec": {"type": "object", "description": "The page spec."}},
            "required": ["spec"],
        },
    ),
    Tool(
        "read_state",
        "desk.state",
        "What the desk shows now: the set, its pages, what is heard, and the values of the controls.",
        {"type": "object", "properties": {}},
    ),
    Tool(
        "read_measurement",
        "measurement.read",
        "The last measurement of the renders: loudness, spectrum and the references, as the desk has them.",
        {"type": "object", "properties": {}},
    ),
    Tool(
        "bounce_audio",
        "render.bounce",
        "Render audio from Live so you can measure it or the person can play it: the mix, or single tracks, groups "
        "or returns, over a range of bars. Ask audio_known first: it may already know. Use this when it does not; "
        "you may, with no question asked. `what`: \"mix\" (Main's output, the default), a track's, group's or return's "
        'name as read_state has it, or a list of up to 4 of those (one file each). `bars`: "loop" (the loop '
        'brace), "song" (the whole Arrangement), "clips" (the bars where the tracks asked have clips) or '
        "[first, last], whole bars counted from 1 with both included. With no `bars` it bounces ONE bar (the first "
        "of the loop when it is on, else of the tracks' clips, else of the song): ask for more only when one bar "
        "cannot answer the question, and say why. A track that has not changed since a bounce of the same bars gives "
        "that bounce back at once (`unchanged_since`, no export; `fresh: true` bounces again). Every bounce goes "
        "into the audio log, bar by bar, for audio_known. `name`: optional, a word or two for the file's name. It takes about 13 s per file plus 0.1 s "
        "per second of audio (at most 4 files and 600 s of audio a call), Live's window is busy meanwhile, and "
        "playback stops (`stopped_playback`). Always Now is bounced: if a reference was heard it is left "
        "(`was_hearing`), the Pin comes back afterwards; the loop comes back. Solos and mutes are left as they "
        "are: `soloed` lists soloed tracks (the mix then holds only those; a single track is still bounced). "
        "A wrong file is refused (status 422; `error` names the file and why; its sheet, with `refused`, is still "
        "in `files`): the wrong length for the bars, NaN, unreadable, or silent. A muted or empty track bounces "
        "silent, so pass `silent_ok: true` when you expect silence. A disk too full refuses too. A track's or group's file is its own output, after its "
        "fader and before Main's devices, so it can be louder than the mix: compare tracks with tracks. The reply has `files`, each with `what`, `file` (the "
        "path), `bars`, `seconds` and the short sheet: `lufs`, `true_peak_db`, `peak_db`, `rms_db`, `crest_db`, "
        "`bands_db` (sub under 60 Hz, low to 250, mid to 2000, high to 6000, air above; parts of the RMS) and "
        "`stereo` (`correlation`, `side_vs_mid_db`), and `crush` (`near_ceiling_pct`, `flat_tops_per_s`: how hard "
        "something holds it at its ceiling), with `notes` when that looks like audible clipping: tell the person. "
        "That is all you need to read: never open the WAV, and never "
        "run an analysis of it in the shell. For more, call measure_audio on the file. To let the person hear it, "
        "put the path in an `audio` block. Nothing in the mix changes and there is no History row.",
        {
            "type": "object",
            "properties": {
                "what": {
                    "description": 'What to bounce: "mix", a track, group or return name, or a list of up to 4.',
                    "oneOf": [
                        {"type": "string"},
                        {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 4},
                    ],
                },
                "bars": {
                    "description": 'Omit for one bar. More only when one bar cannot answer: "loop", "song", "clips" or '
                    "[first, last], whole bars from 1, both included.",
                    "oneOf": [
                        {"type": "string", "enum": ["loop", "song", "clips"]},
                        {"type": "array", "items": {"type": "integer", "minimum": 1}, "minItems": 2, "maxItems": 2},
                    ],
                },
                "name": {"type": "string", "description": "A word or two for the file's name."},
                "silent_ok": {
                    "type": "boolean",
                    "description": "True when a silent file is expected (a muted or empty track); else it is refused.",
                },
                "fresh": {
                    "type": "boolean",
                    "description": "True to bounce again even when the track has not changed since an earlier bounce.",
                },
            },
        },
        takes_s=BOUNCE_TAKES_S,
    ),
    Tool(
        "audio_known",
        "audio.known",
        "What the app already knows of how tracks or the mix sound now, from the audio log: every bounce and "
        "measurement is kept there with a fingerprint of the track (its devices, values, clips and notes), so it is "
        "known while the track is unchanged; loudness meters in Live add every bar that plays. Call it before "
        "bounce_audio. It reads Live but renders nothing and stops "
        "nothing. With no `what`: each track of the set with `clips_bars` (where its clips are; null: none), "
        '`last_measured` and `current` (true: a measurement of the sound it has now). With `what` ("mix", a '
        "track, group or return, or a list of up to 4) and `bars` (as bounce_audio's; default the track's clips): "
        "for each, `loudness` of those bars from the measurements of its current sound (`lufs` integrated, "
        "`momentary_max_lufs`, `short_term_max_lufs`, `peak_db`, `by_bar_lufs`, `bars_known`, and `bars_missing` "
        "when only part is known), the newest `readings` (the views measured before, with their numbers), or "
        "`out_of_date` (what was measured before the track last changed, and when) or `unknown`. A number from "
        "`loudness` is as good as a bounce of those bars: use it and say so. Only when what you need is unknown, "
        "missing or out of date, bounce.",
        {
            "type": "object",
            "properties": {
                "what": {
                    "description": '"mix", a track, group or return name, or a list of up to 4. Omit for the list.',
                    "oneOf": [
                        {"type": "string"},
                        {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 4},
                    ],
                },
                "bars": {
                    "description": '"loop", "song", "clips" or [first, last]: whole bars from 1, both included.',
                    "oneOf": [
                        {"type": "string", "enum": ["loop", "song", "clips"]},
                        {"type": "array", "items": {"type": "integer", "minimum": 1}, "minItems": 2, "maxItems": 2},
                    ],
                },
            },
        },
    ),
    Tool(
        "measure_audio",
        "render.measure",
        "Measure an audio file in a few numbers, without loading it: one view of one window per call. With no "
        "`file`: the bounces kept (newest first, with their bars) and the references' ids. `file`: a bounce's "
        'path or file name, a reference\'s id as read_state names it ("C1"), or a path to an audio file inside '
        'home. `detail`: "summary" (the default: the short sheet a bounce gives), "spectrum" '
        '(`third_octaves_db`, 25 Hz to 16 kHz) or "over_time" (`rms_db` and `peak_db` step by step, with '
        "`step` saying how many bars or seconds one step is: where a build rises, a drop hits or something drops "
        "out). The window: `bars` [first, last] in the song's bars (a bounce knows its bars) or `seconds` [from, "
        "to]; default the whole file. `against`: a second file or reference, measured the same way, and "
        "`difference` (the first minus the second, number by number); a bounce is measured over the same bars, "
        "a reference whole. Levels are dB relative to full scale; compare shapes (band against band) rather than "
        "absolute levels when the two files differ in loudness. "
        '"checks": what the sheet misses and a person hears (`crush`: samples piling at the ceiling and flat tops; '
        "`kick`: how noise-like the kick's 1-5 kHz fuzz is and whether its hiss sits on the hits, on the kick's own bounce; `bells`: "
        "narrow tones ringing above 3 kHz; `holes`: dropouts and clicks), with `notes` when one looks wrong. With "
        "`against` the bounce from before a change (a master chain, a saturator, a limiter), `added` says what the "
        "change did beyond level and EQ: `distortion_ratio_db` (under 25: the waveform was reshaped, listen for "
        "clipping) and `hit_crest_lost_db` (over 2: the kick hits were flattened); for two bounces of the same bars, "
        "`timeline` says where each half bar sits in the earlier one (a jump: a restart, repeat or skip; a dip in "
        "the match: something there changed). Bounce before and after any "
        'dynamics or distortion change and read `added` before saying it is better. "masking": `file` is the part '
        "that should be heard (a kick's bounce), `against` the part that may cover it; at the file's hits, how loud "
        "the other is in each of its bands. "
        '"shape": energy and repetition bar by bar (level, bands, brightness, a letter '
        "per kind of bar, new / variation / repeat, the earlier bar it is like) with a summary (shares, number of "
        "kinds, repeat distance by lag, turning bars); give `bpm` when the file is not a bounce. Notes are reasons to listen, not verdicts: say them to the person. "
        "Reads files only: nothing in Live is touched.",
        {
            "type": "object",
            "properties": {
                "file": {"type": "string", "description": "A bounce's path or name, a reference id, or a path."},
                "against": {"type": "string", "description": "A second file or reference to take the difference to."},
                "detail": {
                    "type": "string",
                    "enum": ["summary", "spectrum", "over_time", "checks", "masking", "shape"],
                },
                "bpm": {"type": "number", "description": "The file's tempo, for detail shape when it is not a bounce."},
                "bars": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 2},
                "seconds": {"type": "array", "items": {"type": "number"}, "minItems": 2, "maxItems": 2},
            },
        },
    ),
    Tool(
        "midi_notes",
        "midi.look",
        "Read one MIDI clip's notes the way a score shows them, and what is messy in them. `track` and `bar` (a "
        "bar the clip plays at; omit when the track has one clip). The reply has `lines` (one per note: 'bar 9 "
        "beat 1¼  E0  1.66  v122', Live's note names, length in beats), the `figure` (the onsets that repeat every "
        "1, 2 or 4 bars) and `findings`, each with words and bars: off_grid starts, overlap (a note running on "
        "into the next), gap (stopping just short), short (ghost notes), doubled, shifted (a phrase early or late "
        "against the figure). With `ops` (as tidy_midi's), also `preview`: what the moves would do and what would "
        "be left. Nothing changes. Read before you tidy, and preview what you are unsure of.",
        {
            "type": "object",
            "properties": {
                "track": {"type": "string", "description": "The MIDI track's name."},
                "bar": {"type": "integer", "minimum": 1, "description": "A song bar the clip plays at."},
                "ops": {"type": "array", "items": {"type": "object"}, "description": "Moves to preview."},
            },
            "required": ["track"],
        },
    ),
    Tool(
        "tidy_midi",
        "midi.tidy",
        "Clean up one MIDI clip's notes: the moves run in order, and the clip's notes become the result. One "
        "History row; undo puts the notes back. The clip must start and end on whole bars and play once through. "
        'Moves: {"op": "legato"} each note ends at the next onset (overlaps cut, gaps up to `max_gap` beats, '
        'default 0.5, closed; for one line, not a pad under a melody); {"op": "align"} puts the shifted phrases '
        'midi_notes found back on the figure; {"op": "quantize", "grid": 0.25, "strength": 1, "ends": false} '
        '(grid in beats: 0.25 is a 16th); {"op": "shift", "bars": [9, 10], "by": -0.25} moves the notes that '
        'start in those song bars; {"op": "drop_short", "under": 0.125}; {"op": "merge_doubled"}; {"op": '
        '"velocity", "to": 100} or {"op": "velocity", "even": 0.5}. Change only what the person asked for or '
        "agreed to; say what changed in bars. The reply has `did` (words per move) and `left` (what is still "
        "messy).",
        {
            "type": "object",
            "properties": {
                "track": {"type": "string", "description": "The MIDI track's name."},
                "bar": {"type": "integer", "minimum": 1, "description": "A song bar the clip plays at."},
                "ops": {"type": "array", "items": {"type": "object"}, "minItems": 1, "description": "The moves."},
                "why": {"type": "string", "description": "A few words for History's row."},
            },
            "required": ["track", "ops"],
        },
    ),
    Tool(
        "split_words",
        "lane.words",
        "Cut a collage lane's sung or spoken clips into single words, so each word is its own piece to move, fade "
        "or give a gain. `track` is the lane's name (e.g. 'Voices 1'); `bar` cuts only the clip playing at that "
        "song bar (omit for the whole lane). Speech to text finds the words; each cut is moved onto the word's "
        "onset. The sound between words stays, as pieces named '…', so the lane sounds exactly as before. Live "
        "joins short warped pieces into longer clips (it will not warp a clip under 1.2 s); the lane editor still "
        "shows every word. One History row; undo puts the clips back. The reply has `words` ('bar 3.2 baby, ...'), "
        "`text`, `count` and `pieces`. The first run on a sound takes up to a minute; later ones are kept.",
        {
            "type": "object",
            "properties": {
                "track": {"type": "string", "description": "The collage lane's name."},
                "bar": {"type": "integer", "minimum": 1, "description": "Only the clip playing at this song bar."},
            },
            "required": ["track"],
        },
        takes_s=300.0,
    ),
    Tool(
        "projects",
        "project.list",
        "The projects and their steps: each project's `id`, and per step its `key`, whether it has a set (`exists`) "
        "and whether that set is the one Live has open (`open`). `current` is the project Live's set belongs to.",
        {"type": "object", "properties": {}},
    ),
    Tool(
        "open_project",
        "project.open",
        "Open a project's step in Live (its set), as the Songs sheet does. Live's set in front is saved first when "
        "it can be. If Live has unsaved changes it cannot save, the call is refused with `unsaved` naming that set: "
        "call again with `unsaved: \"discard\"` to open without saving (Live's Don't Save), and say in your answer "
        "which set's changes were dropped (the reply's `unsaved_dropped`). It cannot be undone. Takes up to two "
        "minutes while Live loads.",
        {
            "type": "object",
            "properties": {
                "id": {"type": "string", "description": "The project's id, e.g. 'HW003' (projects lists them)."},
                "step": {
                    "type": "string",
                    "description": "The step's key, e.g. 'collage' (projects lists them); left out: the step the project is at.",
                },
                "unsaved": {
                    "type": "string",
                    "enum": ["discard"],
                    "description": "Open without saving the set in front, after a refusal that said `unsaved`.",
                },
            },
            "required": ["id"],
        },
        takes_s=150.0,
    ),
    Tool(
        "change_live",
        "live.change",
        "Change Live yourself: set values, and add, bypass, enable or reorder devices on existing tracks. Send ALL "
        "the steps of one request in ONE call. `why` is a few words for the History row. Each step is one of: "
        '{"set": "<state key>", "to": <raw number>} (keys and raw numbers as read_state gives them, e.g. '
        '"Kick bus/volume", "Kick bus/desk EQ/1 Gain A", "Kick bus/mute"); {"add": "<audio effect, as the '
        'browser in Live names it>", "track": "<track>", "at": <index, optional: last>}; {"device": "<device>", "track": '
        '"<track>", "on": true|false}; {"move": "<device>", "track": "<track>", "to": <index>}. A value on a '
        'device added earlier in the same call is "<track>/<device>/<parameter>". The whole batch is checked '
        "before anything moves: if anything is wrong nothing changes, and `problems` lists every fault to fix. "
        "Then the steps run in order; the reply has `done`, `now` (each key written: [shown, raw]), `added`, and "
        '`undo`, the History row that one undo takes back. A step {"use": "<ability>", "args": {...}} runs an '
        "ability in its place among the steps: code the person allowed for good with Always (read_state lists "
        "the abilities and their parameters); the reply's `ran` has its result, and undo does not take it back "
        "(`no_undo`). It cannot remove a device, make a track, change routing or clips, or run code that is not "
        "an ability: for those, use propose_live, which asks the person first. Monitor tracks "
        "(mon ...) and Main's desk devices are never changed; at most 40 steps and 8 added devices per call.",
        {
            "type": "object",
            "properties": {
                "why": {"type": "string", "description": "A few words for the History row."},
                "steps": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 40,
                    "items": {
                        "type": "object",
                        "properties": {
                            "set": {"type": "string"},
                            "to": {"type": "number"},
                            "add": {"type": "string"},
                            "device": {"type": "string"},
                            "move": {"type": "string"},
                            "track": {"type": "string"},
                            "at": {"type": "integer", "minimum": 0},
                            "on": {"type": "boolean"},
                            "use": {"type": "string", "description": "An ability's name, to run it as a step."},
                            "args": {"type": "object", "description": "The ability's arguments."},
                        },
                    },
                },
            },
            "required": ["why", "steps"],
        },
    ),
    Tool(
        "propose_live",
        "live.propose",
        "Propose a change to Live that needs the person's yes: remove a device, make a track, or run code in Live "
        "(routing, clips, anything change_live cannot do). The person sees `why` and every step as a card in the "
        "chat and taps Do it or Don't. This call waits for that tap, up to 4 minutes, and then the app runs the "
        "steps. Send ALL the steps of one request in ONE call. `why` is a few words: the card's title and the "
        "History row. Each step is any change_live step, or one of: "
        '{"remove": "<device>", "track": "<track>"}; '
        '{"new_track": "audio"|"midi"|"return", "name": "<name>"} (made last; later steps may name it); '
        '{"clips": "<group>", "lanes": ["<lane or start of lane names>", ...], "to_bar": <bar from 1> or '
        '"after": "<lane>", "shift": true} moves every clip on those lanes of the group to that bar as one block, '
        "keeping their spacing; with shift (the default) the gap they leave closes and the clips from there on "
        'move later to make room, so ordering lanes is one step each ("synths first": to_bar 1; "voices '
        'second": after "Synths"). ALWAYS use it to move or reorder clips, never code; '
        '{"warp": "<lane>", "bar": <the bar the clip plays at, when the lane has more than one>, "mode": '
        '"quantize"|"tempo", "take_bpm": <optional>} puts a clip that was played live, not quantized, onto the song\'s '
        "grid with Live's warp markers (quantize: every note start on a sixteenth; tempo: its beats on the song's "
        "beats, the feel inside a beat kept), then bounces the lane before and after and checks the starts landed and "
        "the notes, key and timbre are kept, or puts the clip back. ALWAYS use it to tighten or fix the timing of a "
        "clip, never code. When the check says the take's tempo is unclear, ask the person for it (tap or say it) and "
        'propose again with "take_bpm"; never guess it; '
        '{"code": "<Python for Live>", "does": "<one plain sentence saying what it does>"} (the person reads '
        "`does` and the code itself: at most 3 code steps of 2000 characters each; `song`, `tracks`, `returns`, "
        "`master`, `browser` and `find_track(name)` are defined and `result = ...` comes back; keep it short and "
        "never read a value back in the code that wrote it). Write a code step that may be needed again as a "
        'function of its parameters, so that it can be kept: add "name" (verb_noun for what it does in general, '
        'route_track_to_return, never for this one case, route_hats_to_drive), "params" ({"<name>": {"type": '
        '"number"|"integer"|"string"|"boolean", "description": "<what it is, with its unit>", "default": '
        '<optional>, "enum": [<optional>]}}) and "args" (this run\'s values; a parameter without a default is '
        "required). Everything that could differ next time (track, device, amount, bar, name) is a parameter, "
        'read from the dict `args` (args["track"]); nothing that is a parameter is spelled out in the code, and '
        "every declared parameter must be read. Put what changed in `result` as a small dict, so that another "
        'ability can build on it. Code may call use("<ability>", {...}), the name written out, to run an '
        "ability that exists and get its result: build new abilities from the ones there are. Before you "
        "propose code, look at the abilities there are (read_state lists them): if one fits, call it; if one "
        "almost fits, propose THAT ability again under the same name with a broader parameter, rather than a "
        "second one. The card of a proposal with code also offers Always: the steps run as after Do it, and "
        "each code step that ran is kept as an ability, a tool of its own named ability_<name>, listed in the "
        "reply's `abilities` (`tool` is the name to call). From then on call that tool, or run it as a step "
        '{"use": "<name>", "args": {...}} here or in change_live: it runs with no card. Do not propose the same '
        "code again. The reply may carry `hints`: how to make a step more general next time. "
        "The whole batch is checked before the person is "
        "asked: if anything is wrong nobody is asked, nothing changes, and `problems` lists every fault to fix. "
        "Steps are checked against the set as it is, so no step may rely on what a code step makes. After Do it "
        "the steps run in order and the reply has `done`, `now`, `added`, `removed`, `made`, `ran` (each code "
        "step's result), `undo` and `no_undo`; a step that fails stops the batch (`failed`, `not_done`). `undo` is "
        "what one undo in History takes back: values, added and moved devices. `no_undo` lists what it does NOT "
        "take back: a removed device, a new track and code stay, so say that when you report. After Don't the "
        'reply is {"ok": false, "declined": true}; with no tap in time, {"ok": false, "unanswered": true}. In '
        "both nothing changed: say so in one sentence and do not propose it again unless the person asks. Monitor "
        "tracks (mon ...) and Main's desk devices are never changed, no device is added, moved or removed on "
        'Main, and no new track is named "mon ...". For values, and for adding, bypassing or reordering devices, '
        "use change_live instead: those need no yes.",
        {
            "type": "object",
            "properties": {
                "why": {"type": "string", "description": "A few words: the card's title and the History row."},
                "steps": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 40,
                    "items": {
                        "type": "object",
                        "properties": {
                            "set": {"type": "string"},
                            "to": {"type": "number"},
                            "add": {"type": "string"},
                            "device": {"type": "string"},
                            "move": {"type": "string"},
                            "remove": {"type": "string"},
                            "track": {"type": "string"},
                            "at": {"type": "integer", "minimum": 0},
                            "on": {"type": "boolean"},
                            "new_track": {"type": "string", "enum": ["audio", "midi", "return"]},
                            "name": {"type": "string"},
                            "code": {"type": "string", "maxLength": 2000},
                            "does": {"type": "string", "maxLength": 140},
                            "params": {
                                "type": "object",
                                "description": "A code step's parameters, to keep it as an ability.",
                                "additionalProperties": {
                                    "type": "object",
                                    "properties": {
                                        "type": {"type": "string", "enum": ["number", "integer", "string", "boolean"]},
                                        "description": {"type": "string"},
                                        "default": {},
                                        "enum": {"type": "array"},
                                    },
                                    "required": ["type", "description"],
                                },
                            },
                            "args": {"type": "object", "description": "This run's values for the parameters."},
                            "clips": {"type": "string", "description": "A group: move clips on its lanes."},
                            "lanes": {"type": "array", "items": {"type": "string"}},
                            "to_bar": {"type": "integer", "minimum": 1},
                            "after": {"type": "string"},
                            "shift": {"type": "boolean"},
                            "warp": {"type": "string", "description": "A lane: warp its clip onto the grid."},
                            "bar": {"type": "integer", "minimum": 1},
                            "mode": {"type": "string", "enum": ["quantize", "tempo"]},
                            "take_bpm": {"type": "number", "minimum": 40, "maximum": 300},
                            "check": {"type": "boolean"},
                            "use": {"type": "string", "description": "An ability's name, to run it as a step."},
                        },
                    },
                },
            },
            "required": ["why", "steps"],
        },
        check="live.propose.check",
        wait_s=PROPOSE_WAIT_S,
    ),
    Tool(
        "timeline",
        "line.apply",
        "Change the timeline page (/line/) of the open song: its marks, notes and measured lanes are kept by the app "
        "and every call is one History row the person can undo. `actions` is a list; each is one of "
        '{"do": "mark", "bars": [first, last], "label": "...", "tone": "acc"|"pin"|"bad"} (a named span), '
        '{"do": "note", "bars": [bar, bar], "label": "..."} (a flag), '
        '{"do": "lane", "name": "...", "file": "<audio path>", "bpm": <tempo when the file is not a bounce>, "at": <bar its first bar lands on>} '
        '(the level and the kinds of bar of a file, measured with measure_audio\'s "shape"), {"do": "lane", "name": "...", "off": true}, '
        '{"do": "clear", "what": "marks"|"lanes"|"all"}, and for the page that asked: {"do": "focus", "bars": [first, last] or "all"}, '
        '{"do": "play", "bars": [bar, bar]}, {"do": "stop"}. Bars count from 1. `words` is a few words for the '
        "History row.",
        {
            "type": "object",
            "properties": {
                "actions": {"type": "array", "items": {"type": "object"}, "minItems": 1},
                "words": {"type": "string"},
            },
            "required": ["actions"],
        },
    ),
    Tool(
        "daw_render",
        "daw.render",
        "Render audio in the DAW of our own (zpkt.daw), without Live: the default way to render. Live's window is "
        'not used, playback goes on, and what was made before comes from the cache at once. `what`: "mix" (Main, '
        "the default), a track's, group's or return's name, or a list of up to 4 (one file each). `bars`: \"song\" "
        "(the default) or [first, last], whole bars from 1, both included. `project`: the `zpkt daw` project's name; "
        "leave it out for the project of the set the desk is on. `edits`: edit lines tried for this render only and "
        "not kept (the same lines as daw_edit), so before and after is two calls. The project's stand-ins for Live's "
        "devices are used by themselves; `substitutes: false` leaves them out. The reply has `files`, each with "
        "`what`, `file`, `bars` and a short sheet (loudness, peaks, bands, stereo); each goes into the audio log. "
        "`made_by_live_earlier` names sound that came out of the cache and that Live made once: say so. When the "
        "song lacks something the reply is 409 with `missing`: for each track, the devices with no stand-in. Tell "
        "the person which they are, or ask for tracks that are whole. With `edits`, send `prompts` as in daw_edit.",
        {
            "type": "object",
            "properties": {
                "what": {
                    "description": '"mix", a track, group or return name, or a list of up to 4.',
                    "oneOf": [
                        {"type": "string"},
                        {"type": "array", "items": {"type": "string"}, "minItems": 1, "maxItems": 4},
                    ],
                },
                "bars": {
                    "description": '"song" (the default) or [first, last], whole bars from 1, both included.',
                    "oneOf": [
                        {"type": "string", "enum": ["song"]},
                        {"type": "array", "items": {"type": "integer", "minimum": 1}, "minItems": 2, "maxItems": 2},
                    ],
                },
                "project": {"type": "string", "description": "The `zpkt daw` project; omit for the open set's."},
                "edits": {"type": "array", "items": {"type": "string"}, "description": "Edit lines, not kept."},
                "prompts": PROMPTS,
                "substitutes": {"type": "boolean"},
            },
        },
        takes_s=BOUNCE_TAKES_S,
    ),
    Tool(
        "daw_edit",
        "daw.edit",
        "Edit a project of the DAW of our own (zpkt.daw), a line each, and keep the edits in the project: the "
        "default way to change a song. The Live set is not touched and Live is not used. `lines`: "
        '"Hats.volume=-6dB", "Hats.pan=-0.2", "Hats.send1=-12dB", "Hats.on=off", "Hats/Eq8.on=off" (a device by '
        'name or place), "Hats: cut 16 32", "Hats: move 16 32 to 48", "Hats: copy 0 16 to 64", '
        '"Hats: audio 8 /path/file.wav length=8 gain=-3dB", "Bass: notes 32 36 36@0+0.5 43@2+1v90" (times in '
        'beats; a bar is 4), "+track Lead midi after=Bass out=Drums bus", "Lead/+device from=Bass/2", '
        '"Hats/+device utility gain=-6dB", "Hats/+device eq hp=120 bell=1000,-3,2". The whole batch is checked '
        "first: a line that is wrong keeps nothing and the reply (422) says why. To try something without keeping "
        "it, pass the lines to daw_render as `edits` instead. `project` as in daw_render. The reply lists every "
        "edit the project now holds. Hear the result with daw_render. `prompts`: the same edit in plain words, for the "
        "small edit model (shadow mode needs it, and says so). Its own edits come back as `edit_model`: options that "
        "were not applied. Where one differs from yours, name it to the person as a choice.",
        {
            "type": "object",
            "properties": {
                "lines": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                "prompts": PROMPTS,
                "project": {"type": "string", "description": "The `zpkt daw` project; omit for the open set's."},
            },
            "required": ["lines"],
        },
    ),
)
BY_NAME = {t.name: t for t in TOOLS}
# The tools of an app that runs without Live: they read files, or work with the DAW of our own.
WITHOUT_LIVE = ("daw_render", "daw_edit", "measure_audio", "read_measurement", "projects")


# ---- abilities as tools ------------------------------------------------------------------------------------------


def param_line(name: str, p: dict[str, Any]) -> str:
    """ "track (string): the track to send from" / "amount (number, default 0.5): ...": one parameter in a line."""
    extra = "".join(
        f", {word} {json.dumps(p[key])}" for key, word in (("enum", "one of"), ("default", "default")) if key in p
    )
    return f"{name} ({p['type']}{extra}): {p['description']}"


def ability_description(a: dict[str, Any]) -> str:
    """What an agent reads about an ability: what it does first, then one line per parameter, then how it runs."""
    params = a.get("params") or {}
    lines = [str(a["does"]), *(f"- {param_line(n, p)}" for n, p in params.items())]
    if a.get("missing"):
        lines.append(f"BROKEN: it uses {', '.join(a['missing'])}, which is gone. Propose that again before calling.")
    elif a.get("uses"):
        lines.append(f"Uses {', '.join(a['uses'])}.")
    lines.append(
        "An ability (the person's Always): runs at once, no card. "
        + ("Only reads: no History row." if a.get("reads") else "One History row a run; undo does not take it back.")
        + ' Reply {"ok", "result"}; after an error part of it may have run.'
    )
    return "\n".join(lines)


def ability_schema(a: dict[str, Any]) -> dict[str, Any]:
    """The JSON Schema of an ability's arguments: a parameter without a default is required, nothing else is taken."""
    params = a.get("params") or {}
    keys = ("type", "description", "enum", "default")
    return {
        "type": "object",
        "properties": {n: {k: p[k] for k in keys if k in p} for n, p in params.items()},
        "required": [n for n, p in params.items() if "default" not in p],
        "additionalProperties": False,
    }


def ability_tool(a: dict[str, Any]) -> Tool:
    return Tool(ABILITY_PREFIX + a["name"], "ability.run", ability_description(a), ability_schema(a))


def abilities_markdown(found: list[dict[str, Any]], most: int) -> str:
    """The abilities as a page to read: what an agent may run on its own now."""
    out = [
        "# Abilities",
        "",
        "Code for Live that an agent may run without asking. Each was shown on a card in Ask and answered with "
        f'"Always". {len(found)} of at most {most}. Remove one in Ask (the clock button) to take that yes back.',
    ]
    for a in found:
        params = a.get("params") or {}
        out += ["", f"## {ABILITY_PREFIX}{a['name']}", "", a["does"], ""]
        out += [f"- `{n}` {param_line(n, p)[len(n) + 1 :]}" for n, p in params.items()] or ["- No parameters."]
        for key, word in (("uses", "Uses"), ("used_by", "Used by"), ("missing", "BROKEN, it uses what is gone:")):
            if a.get(key):
                out.append(f"- {word} {', '.join(a[key])}.")
        runs = int(a.get("runs") or 0)
        out.append(
            f"- Kept {a.get('made') or 'at an unknown time'}. "
            + (f"Run {runs} time{'' if runs == 1 else 's'}, last {a.get('last_run')}." if runs else "Not run since.")
        )
        out.append(
            "- Only reads: no History row." if a.get("reads") else "- Changes Live: one History row a run, no undo."
        )
        fence = "`" * max(3, 1 + max((len(m) for m in re.findall(r"`+", a["code"])), default=0))
        out += ["", f"{fence}python", a["code"].rstrip("\n"), fence]
    return "\n".join(out) + "\n"


def outcome(code: int, reply: dict[str, Any]) -> dict[str, Any]:
    """What came of a batch the person said yes to, as the card shows it: done, failed at a step (the steps before
    it are done), or refused (nothing changed). After "Always", also which code steps were kept as abilities
    ("saved": their names) and which were not ("unsaved": name and why)."""
    kept: dict[str, Any] = {}
    if "abilities" in reply:
        kept["saved"] = [str(a["name"]) for a in reply["abilities"]]
        if reply.get("not_saved"):
            kept["unsaved"] = [{"name": str(a["name"]), "why": str(a["why"])[:120]} for a in reply["not_saved"]]
    if code == 200:
        return {"state": "done", "done": int(reply.get("done") or 0), **kept}
    failed = reply.get("failed")
    if isinstance(failed, dict):
        return {
            "state": "failed",
            "done": int(reply.get("done") or 0),
            "step": failed.get("step"),
            "note": str(failed.get("why") or "")[:200],
            **kept,
        }
    problems = reply.get("problems") or []
    return {"state": "refused", "done": 0, "note": str(problems[0] if problems else reply.get("error") or "")[:200]}


class ToolGate:
    """Checks a session's token and runs its tool calls on the bus as the agent. `ask` and `tell` are the service's
    (service.py): how a card is shown and waited on, and how the transcript is told what came of it."""

    def __init__(self, bus: Bus, key: bytes | None = None) -> None:
        self.bus = bus
        self.key = key or secrets.token_bytes(32)
        self.ask: Asker | None = None
        self.tell: Teller = lambda session, event: None
        # a session whose proposals run without a card, as if the person had tapped "Do it" (never "Always"): the
        # timeline's (Anthony, 5 December 2026: "Bypass the ask for line")
        self.trusted: Callable[[str], bool] = lambda session: False

    def token(self, session_id: str) -> str:
        """The session's token: it proves a call came from an agent this app started for that session."""
        return hmac.new(self.key, session_id.encode(), hashlib.sha256).hexdigest()

    def abilities(self) -> tuple[list[dict[str, Any]], int]:
        """(the abilities as the app lists them, how many it keeps at most). None when the app has no such command."""
        code, reply = self.bus.submit(Command("ability.list", "agent"))
        return (list(reply.get("abilities") or []), int(reply.get("max") or 0)) if code == 200 else ([], 0)

    def tools(self) -> list[Tool]:
        """The tools an agent has now: those built in (TOOLS), then one for each ability. Without Live, only the
        built-in ones that need none (WITHOUT_LIVE)."""
        if self.bus.without_live:
            return [BY_NAME[name] for name in WITHOUT_LIVE]
        return [*TOOLS, *(ability_tool(a) for a in self.abilities()[0])]

    def call(self, session_id: str, token: str, tool: str, args: dict[str, Any]) -> Reply:
        if not hmac.compare_digest(self.token(session_id), str(token)):
            return 403, {"error": "that token is not for this session"}
        group = f"ask-{session_id}"
        if (
            ABILITY_TOOL.fullmatch(str(tool)) and not self.bus.without_live
        ):  # no card, no wait: the person's "Always" is the standing yes
            name = tool[len(ABILITY_PREFIX) :]
            return self.bus.submit(Command("ability.run", "agent", {"name": name, "args": args}, group=group))
        spec = BY_NAME.get(tool)
        if spec is None or (self.bus.without_live and tool not in WITHOUT_LIVE):
            return 404, {"error": f"no tool {tool!r}; the tools are {', '.join(t.name for t in self.tools())}"}
        if spec.check:
            return self._proposed(session_id, spec, args)
        tell = partial(self.tell, session_id)
        return self.bus.submit(Command(spec.kind, "agent", args, group=group, tell=tell))

    def _proposed(self, session_id: str, spec: Tool, args: dict[str, Any]) -> Reply:
        """A tool that waits for the person: check, show the card, wait for the tap, then run with their word."""
        group = f"ask-{session_id}"
        if self.ask is None:
            return 503, {"ok": False, "error": "this app has no chat to ask the person in: nothing changed"}
        # only what the person is shown is sent on: an agent's own "always" (or anything else) never reaches the run
        args = {k: args[k] for k in ("why", "steps") if k in args}
        code, card = self.bus.submit(Command(spec.check, "agent", args, group=group))
        if code != 200:
            return code, card
        shown = {"kind": spec.name, "title": card["why"], "steps": card["steps"]}
        if self.trusted(session_id):
            code, reply = self.bus.submit(Command(spec.kind, "agent", args, approval=APPROVED_BY_USER, group=group))
            self.tell(
                session_id, {"type": "proposal", "id": secrets.token_hex(6), "trusted": True, **outcome(code, reply)}
            )
            return code, {**reply, "approved": True, "trusted": True}
        options = [YES, ALWAYS, NO] if card.get("always") else PROPOSE_OPTIONS
        answer = self.ask(session_id, shown, options, spec.wait_s)
        if answer is None:
            return 409, {
                "ok": False,
                "error": "no turn of this conversation is running, so there is nobody to ask: nothing changed",
            }
        if answer.choice not in ("yes", "always"):
            state = "declined" if answer.choice == "no" else "stopped" if answer.stopped else "unanswered"
            self.tell(session_id, {"type": "proposal", "id": answer.card, "state": state, "done": 0})
            if state == "declined":
                return 200, {
                    "ok": False,
                    "declined": True,
                    "message": "The person tapped Don't: nothing changed in Live. Say so in one sentence, and do "
                    "not propose it again unless they ask.",
                    **({"hints": card["hints"]} if card.get("hints") else {}),
                }
            said = (
                "The turn was stopped while the card waited"
                if state == "stopped"
                else f"Nobody tapped within {round(spec.wait_s / 60)} minutes, so the card closed"
            )
            return 200, {
                "ok": False,
                "unanswered": True,
                **({"stopped": True} if state == "stopped" else {}),
                "message": f"{said}: nothing changed in Live. Say so in one sentence; propose it again only if the "
                "person asks.",
            }
        always = answer.choice == "always" and bool(card.get("always"))
        sent = {**args, "always": True} if always else args
        code, reply = self.bus.submit(Command(spec.kind, "agent", sent, approval=APPROVED_BY_USER, group=group))
        self.tell(session_id, {"type": "proposal", "id": answer.card, **outcome(code, reply)})
        reply = {**reply, "approved": True}
        if "abilities" in reply:  # kept after "Always": each is a tool of its own from now on
            reply["always"] = True
            reply["abilities"] = [{**a, "tool": ABILITY_PREFIX + str(a["name"])} for a in reply["abilities"]]
        return code, reply
