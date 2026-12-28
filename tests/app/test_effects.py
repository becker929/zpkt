"""Every command is a read, a make or a move, by one table (zpkt.app.effects). The whole list is written out here, so
a new command, or one whose class changes, fails this test until someone decides and writes it down."""

from __future__ import annotations

import pytest

from zpkt.app import effects
from zpkt.app.bus import Bus, Command, Spec

READS = {
    "round.read",
    "moves.read",
    "project.list",
    "ability.list",
    "arrangement.read",
    "arrangement.clips",
    "arrangement.peaks",
    "describe",
    "live.propose.check",
    "live.read",
    "measurement.read",
    "mix.describe",
    "page.layout",
    "page.lint",
    "page.list",
    "render.measure",
    "audio.known",
    "midi.look",
    "lane.read",
    "line.read",
    "desk.state",
    "song.list",
    "reference.list",
    "key.get",
    "state.read",
    "checkpoint.take",
    "steps.kits",
    "steps.read",
    "collage.read",
    "collage.tray",
    "collage.peaks",
    "steps.sounds",
    "steps.tracks",
}
MAKES = {
    "daw.render",
    "daw.edit",
    "ability.remove",
    "history.checkpoint",
    "monitor.pin",
    "monkey.say",
    "page.draft",
    "line.apply",
    "page.make",
    "page.mixer",
    "surface.make",
    "surface.save",
}
MOVES = {
    "project.open",
    "project.advance",
    "round.new",
    "round.take",
    "round.spread",
    "round.levels",
    "round.take_all",
    "round.ready",
    "round.verdict",
    "round.restore",
    "moves.keep",
    "moves.add",
    "moves.go",
    "moves.drop",
    "song.new",
    "reference.add",
    "reference.use",
    "reference.remove",
    "key.set",
    "song.open",
    "song.reload",
    "song.save",
    "song.save_as",
    "ability.run",
    "history.back",
    "history.redo",
    "history.revert",
    "history.undo",
    "live.change",
    "live.open_set",
    "live.propose",
    "live.render_loop",
    "live.run",
    "live.save_set",
    "live.set_tempo",
    "live.transport",
    "meter.install",
    "mix.reset",
    "mix.set",
    "mix.toggle",
    "monitor.choose",
    "monitor.hear",
    "page.arm",
    "page.compare",
    "page.open",
    "page.organize",
    "page.set",
    "minilab_link.restart",
    "render.bounce",
    "sound_test.apply",
    "checkpoint.put",
    "steps.erase",
    "steps.focus",
    "steps.loop",
    "midi.tidy",
    "lane.put",
    "lane.markers",
    "lane.words",
    "collage.add",
    "collage.move",
    "collage.delete",
    "collage.edit",
    "collage.split",
    "collage.duplicate",
    "collage.own_lane",
    "collage.fx",
    "collage.warp",
    "collage.metronome",
    "collage.length",
    "steps.new_track",
    "steps.paint",
    "steps.set",
    "steps.toggle",
    "steps.write",
    "steps.line",
    "surface.remove",
    "tempo.scale",
    "tempo.set",
    "transport",
}


# The moves an agent may ask for with no word of the user's. One, by Anthony's decision of 26 November 2026: a batch
# of value and device steps, checked whole, undone as one (zpkt.app.change). Adding a kind here is a decision.
# `live.propose` (structure and code) is NOT here: it needs the person's tap (zpkt.app.propose).
# `ability.run`, by his decision of the same day ("an 'Always' button which adds the code to an auto allowed set"):
# it runs only code the person kept with "Always" on a card, so the word was given before (zpkt.app.abilities).
# `render.bounce`, by his decision of the same day ("It should know how to bounce tracks and projects"): it renders
# the mix or the set's own tracks to new files and changes no value of the mix (zpkt.app.bounce_commands).
# `midi.tidy`, 7 December 2026 ("Build some clean up tools"): one clip's notes, act then undo.
# `lane.words`, 8 December 2026 ("give it to ZPKT as a tool"): a lane's clips cut into words, undone as one.
# `project.open`, 8 December 2026 ("open projects past prompts"): a project's step opened, Don't Save when asked.
AGENT_MAY = {"live.change", "ability.run", "render.bounce", "midi.tidy", "lane.words", "project.open"}


def test_an_agent_may_make_exactly_these_moves_on_its_own(asked):
    assert effects.AGENT_MAY == AGENT_MAY and AGENT_MAY <= MOVES
    table = asked.rig.desk.bus.table
    assert {kind for kind, spec in table.items() if spec.agent_may} == AGENT_MAY
    for kind in sorted(MOVES - AGENT_MAY):
        code, body = asked.rig.desk.bus.submit(Command(kind, "agent", {}))
        assert code == 403 and "cannot change Live" in body["error"], kind


# The lab's jobs, which an agent may run on its own on a lab set only (Anthony, 30 November 2026: "Yes on
# permissions"). Adding a kind here is a decision.
# live.save_set joined on 1 December 2026 (the rebuilds with the HW002 plugins: "Yes proceed").
LAB_MAY = {
    "live.run",
    "live.open_set",
    "live.set_tempo",
    "live.transport",
    "live.render_loop",
    "live.save_set",
    "checkpoint.put",
}


def test_the_lab_kinds_are_exactly_these_and_all_are_moves_for_the_api(asked):
    assert effects.LAB_MAY == LAB_MAY and LAB_MAY <= MOVES and effects.LAB_PREFIX == "lab_"
    table = asked.rig.desk.bus.table
    for kind in sorted(LAB_MAY):
        assert table[kind].callers is not None and "you" not in table[kind].callers, kind
        assert table[kind].own_set or kind == "live.open_set", kind


def test_an_agent_opens_only_a_lab_set_on_its_own(asked):
    bus = asked.rig.desk.bus
    code, body = bus.submit(Command("live.open_set", "agent", {"name": "HW002_121_pp_finish"}))
    assert code == 403 and "cannot change Live" in body["error"]


def test_the_table_is_exactly_this_list():
    listed = {**dict.fromkeys(READS, "read"), **dict.fromkeys(MAKES, "make"), **dict.fromkeys(MOVES, "move")}
    assert len(listed) == len(READS) + len(MAKES) + len(MOVES)  # no kind in two classes
    assert listed == effects.EFFECTS


def test_every_command_on_the_running_app_has_the_class_the_table_gives(asked):
    """The whole app: the desk's commands, the jobs, the agents' and the Song's."""
    table = asked.rig.desk.bus.table
    assert set(table) == set(effects.EFFECTS)
    assert {kind: spec.effect for kind, spec in table.items()} == effects.EFFECTS


def test_reloading_the_pager_and_arming_a_page_are_moves(rig):
    """They change what the MiniLab link and the MiniLab's controls do, so an agent needs your word and the wrong-set
    guard holds them."""
    for kind, args in (("minilab_link.restart", {}), ("page.arm", {"page": 0})):
        code, body = rig.desk.bus.submit(Command(kind, "agent", args))
        assert code == 403 and "cannot change Live" in body["error"], kind
        assert rig.desk.bus.submit(Command(kind, "you", args))[0] == 200, kind


def test_a_kind_the_table_does_not_have_cannot_be_classed():
    with pytest.raises(ValueError, match=r"zpkt\.app\.effects"):
        effects.effect_of("brand.new")


def test_registering_by_the_table_takes_the_class_from_it():
    bus = Bus()
    effects.register(bus, "mix.set", lambda cmd: (200, {}))
    assert bus.table["mix.set"] == Spec(bus.table["mix.set"].handler, "move")
    with pytest.raises(ValueError, match=r"brand\.new"):
        effects.register(bus, "brand.new", lambda cmd: (200, {}))


def test_save_set_saves_a_lab_set_and_no_other(monkeypatch):
    import pytest

    from zpkt.app import jobs
    from zpkt.app.bus import BadRequest

    saved: list[str] = []
    monkeypatch.setattr(jobs.session, "save", lambda name: saved.append(name) or True)
    code, body = jobs.save_set(None, Command("live.save_set", "agent", {"expect_set": "lab_rb01.als"}))
    assert code == 200 and body["name"] == "lab_rb01" and saved == ["lab_rb01"]
    for name in ("HW002_121_pp_finish", "song_lab_x"):
        with pytest.raises(BadRequest):
            jobs.save_set(None, Command("live.save_set", "agent", {"expect_set": name}))
    assert saved == ["lab_rb01"]
