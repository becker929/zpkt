"""What each command does: the one table that says whether a command is a read, a make or a move.

The class decides the bus's checks (zpkt.app.bus):

- read: it looks. Nothing changes in Live or on disk.
- make: it makes or changes pages, files or checkpoints. Live's set stays as it is. An agent may.
- move: it changes Live (the mix, the tempo, the transport, what is heard, the pager and what the MiniLab's controls
  do) or runs code or a build there. An agent needs your word, and the wrong-set guard holds it. The moves an
  agent may ask for on its own are in AGENT_MAY, below: `live.change`, `ability.run`, whose word you gave before,
  `render.bounce`, which changes nothing of the mix, `midi.tidy`, one clip's notes, undone as one, `lane.words`,
  a lane's clips cut into words, undone as one, and `project.open`, a project's step opened.

Every module that puts commands on the bus takes the class from here (`register`), so a command without a line in
this table cannot start. tests/app/test_effects.py writes the whole list out again: a change here is a decision.

These lines are decisions worth their reason:

- `pager.restart` and `page.arm` are moves. They reload code into Live and change which page the MiniLab's controls
  work, under your hands.
- `page.open` is a move for the same reason: it puts a saved page on the desk and the MiniLab and arms it. An agent
  drafts a page and gives you its link; opening it is yours.
- `page.make` is a make though it puts the new page on the desk. Making pages is what an agent is for, and the
  handler checks the open set itself before anything is saved.
- `page.draft` is a make, also when it writes over a page the agent made before that is on the desk: the page is
  redrawn where it is and the desk stays on the page it was on. No value of the mix moves.
- `meter.install` is a move: it loads a device on Main. It is one history entry, and undo takes the device off.
- `page.compare` is a move: it writes a compare state's values into the mix. It is the press of a pad, on the screen
  or on the MiniLab. An agent makes the states; it never switches them.
- `live.change` is a move, and the one move an agent may ask for with no word of yours (AGENT_MAY). Anthony,
  26 November 2026: the agent may set values and add, bypass, enable and reorder devices on existing tracks itself:
  act, then undo. The command can do nothing else: no device is removed, no track made, no routing or clip
  changed, no code run. It checks the whole batch before anything moves (the set's own names and ranges, never a
  monitor track, never Main's desk devices), saves a version first, and is one History row that one undo takes
  back. Every other move (`mix.set`, `transport`, `live.run`, ...) still needs your word from an agent.
- `live.propose` is a move that an agent may NOT ask for on its own, and the way it gets your word. Anthony,
  26 November 2026: structure and code are "ask first". The batch may also remove a device, make a track and run
  code. `live.propose.check` (a read) checks it whole and writes its card; the Ask tool gate shows the card in the
  chat and waits for your tap; only after "Do it" does the gate send `live.propose` with your word
  (zpkt.app.propose, zpkt.app.ask.tools). Like `live.run` it is for the API's callers, never the web page. Undo
  takes back its values and its added or moved devices, and leaves a removed device, a new track and code.
- `ability.run` is a move, and the second move an agent may ask for with no word of yours at the time (AGENT_MAY).
  Anthony, 26 November 2026: "an 'Always' button which adds the code to an auto allowed set, as new abilities with
  documentation and everything, run the same as other tools." The word was given before: an ability is a code
  step of a proposal that you answered with "Always", kept as the exact code the card showed (zpkt.app.abilities).
  What an agent chooses at a run is the arguments, which are checked against the declared parameters and passed
  as data. The command can run nothing that was not kept that way. `ability.remove` takes the standing yes back
  at once; it is a make (a file goes), and it is yours only: its callers are the page and the command line.
- The `steps.*` commands that change a pattern or the set (`steps.toggle`, `steps.set`, `steps.write`, `steps.line`,
  `steps.paint`, `steps.erase`, `steps.new_track`) are moves: they write
  notes and clips into the Arrangement or make a track. Anthony, 26 November 2026, asked for a step sequencer for
  himself and his controller: the page and the API's callers may use them, and an agent only the reads
  (`steps.tracks`, `steps.sounds`, `steps.read`, `steps.kits`).
- `render.bounce` is a move, and the third move an agent may ask for with no word of yours (AGENT_MAY). Anthony,
  26 November 2026: "The agent thinks it can't run a render. It should know how to bounce tracks and projects. And
  efficiently access the results without pulling them fully into context." It is a move because it takes Live for
  the export, stops playback and leaves a heard reference for Now. It changes no value of the mix, writes only
  new files in the bounce folder, and puts the loop and a heard Pin back, so it saves no version and leaves no
  History row. It can render nothing but the mix and the set's own tracks (never a monitor track), at most four
  files and ten minutes of audio a call. `render.measure` only reads audio files and answers in a few numbers.
- `daw.render` and `daw.edit` are makes. Anthony, 27 December 2026: "we don't go to Live by default. We build
  inside our own daw by default going forward." A render in the engine (zpkt.daw) writes new files in the project's
  own folders and never sends a stage to Live; an edit changes the project's own file and never the Live set it
  came from, and `zpkt daw set PROJECT --clear` drops every edit. So an agent may, with no word of yours.
- `midi.tidy` is a move, and the fourth move an agent may ask for with no word of yours (AGENT_MAY). Anthony,
  7 December 2026: "The purpose is to be able to clean up messy midi ... talk to agent to update it", then "Build
  some clean up tools". It is the rule of 26 November 2026, "act, then undo", for notes: it rewrites the notes of
  one MIDI clip (quantize, legato, a phrase put back on its figure, ghost notes out, velocities) and nothing else,
  never a monitor track, only a clip that starts and ends on whole bars and plays once through, and it is one
  History row that undo takes back exactly. `midi.look` only reads, and with moves it previews them.
- `lane.words` is a move, and the fifth move an agent may ask for with no word of yours (AGENT_MAY). Anthony,
  7 December 2026: "split the voice tracks in HW003 into individual words", then "give it to ZPKT as a tool. No app
  gui needed". It cuts a collage lane's clips into their words and the sound between them, end to end, so the lane
  sounds as it did; only sounds the lane already plays, one History row that undo takes back.
- `project.open` is a move, and the sixth move an agent may ask for with no word of yours (AGENT_MAY). Anthony,
  8 December 2026, after Live's "Save changes?" prompt had stopped every open: the agent needs to "open projects
  past prompts". It opens the set of one of the projects' steps, as the Songs sheet does; the set in front is saved
  first when it is one of the rig's sets. When Live has unsaved changes it cannot save, the open is refused
  (`unsaved`), and the agent may open again with `unsaved: "discard"` (Don't Save), as the person's "Open without
  saving" does; the reply names the set whose changes were dropped and the agent says so. It cannot be undone.
  `song.open` stays the person's.
- The `song.*` commands that change which song Live has (`song.new`, `song.save`, `song.save_as`, `song.open`)
  are moves, for the person at the page and the command line only (Anthony, 27 November 2026: "we need to build
  song management so we can create new, save, and load projects"). Each saves the song in front first, and the
  desk then follows the song (zpkt.app.songs). `song.list` is a read.
- `moves.keep`, `moves.add`, `moves.go` and `moves.drop` are moves though they touch no Live: they write the
  versions of the person's Moves piece (zpkt.app.moves_commands), so an agent's are refused as its collage edits
  are. `moves.read` and `project.list` (zpkt.app.projects) are reads.
- `project.open` and `project.advance` change which set Live has, as the `song.*` commands do: moves for the person
  at the page and the command line only, let through the wrong-set check because they are how to get to a set.
- `key.set` is a move (the song's root and scale in Live 12, and its scale mode); `key.get` is a read.
  `surface.mixer` is a make, like `page.make`: it writes a surface with every track's volume and Main's, for a
  song of its own, which has none of desk.json's pages (the persona walkthrough, 27 November 2026: "No mixer in
  the app, only Ask").
- The `reference.*` commands that change a song's references (`reference.add`, `reference.use`,
  `reference.remove`) are moves: they add or delete a monitor track in Live, or change what C plays (the persona
  walkthrough, 28 November 2026: no way to load a reference for a new song). The person's only. `reference.list`
  is a read. The page's upload (POST /api/references/upload) only writes a file into the reference library.
- `steps.focus` is a move though it writes nothing into Live: it says what the sequencer has in hand, and with that
  what the MiniLab's pads will do, under your hands (as `page.arm` does). `steps.loop` moves the transport's loop.
- The `collage.*` commands that place, move or delete a clip (`collage.add`, `collage.move`, `collage.delete`) are
  moves: they change the Arrangement's audio clips on the Collage group's lanes. Anthony, 3 December 2026, asked
  for a phone page to lay out the audio collage under a Short himself: the page and the API's callers may use them,
  and an agent only the reads (`collage.read`, `collage.tray`, `collage.peaks`). `collage.peaks` reads only files
  the tray lists or a collage clip plays (or the source an edited clip was cut from), so a read cannot be turned
  on any other file.
- `collage.edit` (slice, fade, reverse and gain of one clip), `collage.split`, `collage.duplicate` and
  `collage.own_lane` are moves like them: each changes the Arrangement's audio clips on a collage lane, and the
  first two also write a prepared sound file under the song's collage folder. Anthony, 3 December 2026: "I can and
  want to slice the clips, so that needs to be simple and easy; start, end, fade in fade out, volume." The person's
  only.
- `lane.put` is a move like `collage.edit`: the lane editor (Anthony, 7 December 2026: "I need an audio lane
  editor") sends one collage lane's regions back, split, moved, faded, with gains, and the lane holds exactly those
  clips, overlaps mixed into crossfade clips cut offline. It plays only sounds the lane already plays. The
  person's only. `lane.read` is a read: the lane as regions and the outlines of its own sounds.
- `collage.fx` is a move: it adds a stock Live device to a collage lane's track and sets its values (one amount and
  one character per effect, zpkt.app.collage_moves), as a batch of `live.change` would, with one History row. It is
  held to collage lanes, so unlike `live.change` it is the person's only: an agent that wants an effect there sends
  `live.change`, which has its own rails.
- `collage.warp` is a move like `collage.edit`: it switches Live's own warping of one clip on a collage lane, sets
  the tempo the sound is taken to have (so the clip's length) and the warp mode. `collage.metronome` is a move
  that writes nothing into the song: it switches Live's metronome. Anthony, 3 December 2026: the tray's loops and
  lyrics "dont match each other or the 153 bpm of the track. Please add a metronome and options to warp (ableton
  warp) the sounds, both automatically and by stretching." The person's only.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from zpkt.app.bus import Bus, Command, Effect, Reply, Spec

EFFECTS: dict[str, Effect] = {
    # the desk (zpkt.app.commands)
    "page.arm": "move",
    "mix.toggle": "move",
    "mix.set": "move",
    "page.set": "move",
    "mix.reset": "move",
    "mix.describe": "read",
    "tempo.set": "move",
    "tempo.scale": "move",
    "key.get": "read",
    "key.set": "move",
    "surface.mixer": "make",
    "transport": "move",
    "monitor.choose": "move",
    "monitor.hear": "move",
    "monitor.pin": "make",
    "monkey.say": "make",  # a monkey test says how it is going (zpkt.app.monkey): the pages show it
    "pager.restart": "move",
    "page.lint": "read",
    "page.make": "make",
    "page.layout": "read",
    "page.list": "read",
    "page.organize": "move",
    "page.open": "move",
    "page.compare": "move",
    "surface.make": "make",
    "surface.save": "make",
    "surface.remove": "move",
    "history.undo": "move",
    "history.redo": "move",
    "history.checkpoint": "make",
    "history.revert": "move",
    "history.back": "move",
    "meter.install": "move",
    "arrangement.read": "read",
    "arrangement.clips": "read",
    "arrangement.peaks": "read",
    # a batch of changes, checked whole (zpkt.app.change)
    "live.change": "move",
    # a batch that waits for your tap: structure and code (zpkt.app.propose)
    "live.propose.check": "read",
    "live.propose": "move",
    # code you allowed for good (zpkt.app.abilities; the commands are in zpkt.app.propose)
    "ability.list": "read",
    "ability.remove": "make",
    "ability.run": "move",
    # Steps: a pattern on the Song (zpkt.app.steps_commands)
    "steps.tracks": "read",
    "steps.sounds": "read",
    "steps.read": "read",
    "steps.kits": "read",
    "steps.toggle": "move",
    "steps.set": "move",
    "steps.write": "move",
    "steps.line": "move",
    "steps.paint": "move",
    "steps.erase": "move",
    "steps.new_track": "move",
    "steps.focus": "move",
    "steps.loop": "move",
    # Collage: sounds on lanes by role (zpkt.app.collage_commands)
    "collage.read": "read",
    "collage.tray": "read",
    "collage.peaks": "read",
    "collage.add": "move",
    "collage.move": "move",
    "collage.delete": "move",
    "collage.edit": "move",
    "collage.split": "move",
    "collage.duplicate": "move",
    "collage.own_lane": "move",
    "collage.fx": "move",
    "collage.warp": "move",
    "collage.metronome": "move",
    "collage.length": "move",
    # Moves' versions (zpkt.app.moves_commands) and the projects (zpkt.app.projects)
    "moves.read": "read",
    "moves.keep": "move",
    "moves.add": "move",
    "moves.go": "move",
    "moves.drop": "move",
    "project.list": "read",
    "project.open": "move",
    "project.advance": "move",
    # rounds: versions the person hears side by side and picks from (zpkt.app.rounds)
    "round.read": "read",
    "round.new": "move",
    "round.take": "move",
    "round.spread": "move",
    "round.levels": "move",
    "round.take_all": "move",
    "round.ready": "move",
    "round.verdict": "move",
    "round.restore": "move",
    # bounce and measure: how an agent hears (zpkt.app.bounce_commands)
    "render.bounce": "move",
    "render.measure": "read",
    "audio.known": "read",
    # the DAW of our own: a render in the engine and an edit of a project; Live is not used (zpkt.app.daw_commands)
    "daw.render": "make",
    "daw.edit": "make",
    # tidying a MIDI clip's notes (zpkt.app.tidy_commands)
    "midi.look": "read",
    "midi.tidy": "move",
    "lane.read": "read",
    "lane.put": "move",
    "lane.markers": "move",  # warp markers on one clip of a lane: the clip stays whole, its timing moves
    "lane.words": "move",
    # the timeline's own state (zpkt.app.line_commands): a file of the app's, one History row a change
    "line.read": "read",
    "line.apply": "make",
    # the jobs (zpkt.app.jobs)
    "live.run": "move",
    "live.read": "read",
    "live.open_set": "move",
    "reference.list": "read",
    "reference.add": "move",
    "reference.use": "move",
    "reference.remove": "move",
    "song.list": "read",
    "song.new": "move",
    "song.save": "move",
    "song.save_as": "move",
    "song.open": "move",
    "song.reload": "move",
    "live.render_loop": "move",
    "live.save_set": "move",
    "live.set_tempo": "move",
    "live.transport": "move",
    "state.take": "read",
    "state.put": "move",
    "panel.apply": "move",
    "page.apply": "move",  # the older name of panel.apply
    "describe": "read",
    # the agents' commands (zpkt.app.agent_commands)
    "page.draft": "make",
    "desk.state": "read",
    "state.read": "read",  # the older name of desk.state
    "measurement.read": "read",
}


# The moves an agent may ask for on its own. The docstring above has the reason for each; tests/app/test_effects.py
# writes this set out again.
AGENT_MAY: frozenset[str] = frozenset(
    {"live.change", "ability.run", "render.bounce", "midi.tidy", "lane.words", "project.open"}
)

# The moves an agent may also ask for on its own, but only on a song of its own: a song whose set is named
# OWN_SONG_PREFIX (Mossy's, built through ZPKT: becker929/zpkt#234; Anthony, 30 November 2026, "proceed as written").
# Anthony's own songs stay as protected as before. The bus asks the desk whether a command is on such a song
# (Bus.owns): song.new and song.open by the song they name, the rest by the song the desk is on, which the gate and the
# wrong-set guard hold Live to.
OWN_SONG_PREFIX = "song_mossy_"
OWN_SONG_MAY: frozenset[str] = frozenset(
    {
        "song.new",
        "song.open",
        "song.save",
        "song.reload",
        "tempo.set",
        "steps.new_track",
        "steps.write",
        "steps.line",
        "steps.paint",
        "steps.erase",
    }
)


# The lab (Anthony, 30 November 2026, asked "May lab agents make tracks and run code on lab_ sets without your tap?":
# "Yes on permissions."). On a set whose name starts with LAB_PREFIX, and only there, an agent may run these jobs on
# its own: code in Live (`live.run`, which also makes tracks and clips), opening a lab set, tempo, transport, a
# render through the Export dialog, and putting a mix state back. The bus holds each one to the set the call
# names (`expect_set`, or `name` for opening a set), which must start with LAB_PREFIX; the wrong-set guard then asks
# Live, inside the lock, that this is the set it has open. Every one is still logged with who "agent", and the gate
# still refuses while Anthony is working on music. Opening a lab set throws away the lab set it leaves, and saves
# any other set it leaves, as `zpkt ableton_live open` does, so nothing of his is lost. tests/app/test_effects.py writes the set out again.
LAB_PREFIX = "lab_"
LAB_MAY: frozenset[str] = frozenset(
    {
        "live.run",
        "live.open_set",
        "live.set_tempo",
        "live.transport",
        "live.render_loop",
        "live.save_set",
        "state.put",
    }
)
# live.save_set joined on 1 December 2026, when Anthony said to rebuild the tutorials' sounds with the HW002 plugins
# ("Yes proceed"): COLDFIRE, LFOTool and Serum 2 keep their settings in the set file, so the lab saves its own set,
# edits the file and opens it again. It saves a lab set only (zpkt.app.jobs.save_set).


def effect_of(kind: str) -> Effect:
    """The class of a command kind. A kind with no line is an error that says where to add it."""
    try:
        return EFFECTS[kind]
    except KeyError:
        raise ValueError(
            f"the command {kind!r} has no class: add it to EFFECTS in zpkt.app.effects as a read, a make or a move"
        ) from None


def register(bus: Bus, kind: str, handler: Callable[[Command], Reply], **spec: Any) -> None:
    """Put `handler` on the bus as `kind`, with the class the table gives. `spec` is the rest of the Spec."""
    bus.register(
        kind, Spec(handler, effect_of(kind), agent_may=kind in AGENT_MAY, own_song_may=kind in OWN_SONG_MAY, **spec)
    )
