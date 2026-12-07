"""The timeline (/line/): its page and parts are served, and it has a conversation of its own with its own guide."""

from __future__ import annotations

from pathlib import Path

import pytest

from zpkt.app import line_commands
from zpkt.app.adapters.agents import LINE_GUIDE
from zpkt.app.ask.service import Ask
from zpkt.app.ask.store import Refused
from zpkt.app.ask.testing import ScriptedProvider
from zpkt.app.ask.tools import ToolGate
from zpkt.app.bus import Bus

from .test_shell_static import fetch


def make(tmp_path: Path) -> Ask:
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    said = {"type": "message", "role": "assistant", "content": "ok", "delta": True}
    ask = Ask(tmp_path / "ask", {"claude": ScriptedProvider("claude", [said])}, ToolGate(Bus()), "GUIDE", home=tmp_path)
    ask.workspaces.list.insert(0, {"id": "work", "name": "Work", "path": str(work)})
    return ask


def test_the_page_and_its_parts_are_served(rig):
    code, ctype, page = fetch(rig, "/line/")
    assert code == 200 and ctype.startswith("text/html")
    assert b"/app/shell/line.js" in page and b"/app/shell/line.css" in page and b'id="cmdin"' in page
    for name in ("line.js", "line.css"):
        assert fetch(rig, f"/app/shell/{name}")[0] == 200


def test_the_timeline_has_its_own_conversation_and_guide(tmp_path):
    ask = make(tmp_path)
    with pytest.raises(Refused, match="Unknown kind"):
        ask.main("work", "line")  # no guide for it: no such conversation
    ask.kind_guides["line"] = "LINE RULES"
    chat, line = ask.main("work"), ask.main("work", "line")
    assert line["id"] != chat["id"] and line["kind"] == "line" and line["title"] == "Line"
    assert ask.main("work", "line")["id"] == line["id"] and ask.main("work")["id"] == chat["id"]
    assert ask.archive("work") == []  # neither is an earlier chat
    for s in (chat, line):
        ask.send(ask.store.get(s["id"]), "hello", engine="claude")
        ask.wait_idle()
    seen = ask.providers["claude"].seen
    assert seen[0].system == "GUIDE" and seen[1].system.startswith("GUIDE") and seen[1].system.endswith("LINE RULES")


def test_the_guide_names_every_action_and_the_page_does_its_own():
    guide = LINE_GUIDE.read_text()
    js = (Path(__file__).resolve().parents[2] / "src/zpkt/app/static/shell/line.js").read_text()
    for action in (*line_commands.STATE_ACTS, *line_commands.PAGE_ACTS):
        assert f'"do": "{action}"' in guide, action
    for action in line_commands.PAGE_ACTS:
        assert f'a.do === "{action}"' in js, action
    assert "```line" not in guide  # the actions go through the timeline tool, never as text


def test_the_page_answers_the_agents_questions_without_always():
    """A turn that asks (propose_live) waits for the person: /line/ shows the card and answers it, "Do it" or
    "Don't" (Anthony, 5 December 2026: "Zpkt keeps 'asking you' and then doing nothing")."""
    static = Path(line_commands.__file__).parent / "static"
    js = (static / "shell" / "line.js").read_text()
    html = (static / "line" / "index.html").read_text()
    assert 'id="lask"' in html
    assert 'e.type === "permission"' in js and 'e.type === "permission_answer"' in js
    assert "/permission`" in js
    assert 'o.kind === "allow_once" || o.kind === "reject_once"' in js  # never "Always" from this page


def test_a_turn_cannot_be_stopped_from_the_page():
    """Anthony, 5 December 2026: "Remove stop button altogether". The send key is only disabled while a turn runs,
    and a change of Live reads "Changing Live" (it had read "Asking you", though nothing asks)."""
    js = (Path(line_commands.__file__).parent / "static" / "shell" / "line.js").read_text()
    assert "/stop`" not in js and "if (L.running) return;" in js and '$("#cmdgo").disabled = on;' in js
    assert '"Asking you"]' not in js and '[/propose/i, "Changing Live"]' in js


def test_a_change_of_live_says_what_it_does():
    """Anthony, 5 December 2026: "Make changing live say more detail"."""
    js = (Path(line_commands.__file__).parent / "static" / "shell" / "line.js").read_text()
    assert "function liveChange(e)" in js and "st.does || st.text" in js
    assert "change && change.why ? change.why : word" in js  # its words, until Haiku's line for it comes


def test_the_activity_line_shows_haikus_lines_and_the_answer_word_for_word():
    """Anthony, 6 December 2026: thoughts and tool uses "summarized by a haiku"; answers stay as the agent said them."""
    js = (Path(line_commands.__file__).parent / "static" / "shell" / "line.js").read_text()
    assert 'e.type === "gist"' in js and "tick(e.text" in js
    assert "tick(lastLine(L.turn.thought)" not in js  # the raw thinking is not shown
    assert "const last = say || L.turn.gist" in js


def test_the_agents_messages_follow_the_same_rule_as_haikus_lines():
    """Anthony, 6 December 2026: "the agent needs to follow the same rule for answers". One rule text, in both
    prompts; the answer is the last message only (an early "rerunning" note was stuck to the answer)."""
    from zpkt.app.ask.gist import LINE_RULE, SYSTEM

    raw = LINE_GUIDE.read_text()
    assert raw.count("{line rule}") == 1 and "at most 15 words" not in raw
    assert LINE_RULE in SYSTEM and "At most 10 words" in LINE_RULE
    adapter = (Path(line_commands.__file__).parent / "adapters" / "agents.py").read_text()
    assert '.replace("{line rule}", LINE_RULE)' in adapter
    js = (Path(line_commands.__file__).parent / "static" / "shell" / "line.js").read_text()
    assert "e.delta && !L.turn.next ? L.turn.text + e.content : e.content" in js


def test_the_activity_line_shows_the_kind_of_line_by_its_type():
    """Anthony, 6 December 2026: "blue italic as thinking, orange as tool call, black as answer"."""
    static = Path(line_commands.__file__).parent / "static" / "shell"
    css, js = (static / "line.css").read_text(), (static / "line.js").read_text()
    assert "#mq.think{font-style:italic;color:var(--pind)}" in css and "#mq.act{color:#a85400}" in css
    assert "#mq.say{color:var(--ink)}" in css
    assert 'L.turn.gistKind = e.of === "thought" ? "think" : "act"' in js
    assert 'busy(true, "Thinking", "think")' in js


def test_the_page_has_transport_keys_and_a_ruler_that_seeks():
    """Anthony, 5 December 2026: "Add transport controls"."""
    static = Path(line_commands.__file__).parent / "static"
    html = (static / "line" / "index.html").read_text()
    js = (static / "shell" / "line.js").read_text()
    assert 'id="tstart"' in html and 'id="tplay"' in html
    assert 'move(L.state.playing ? "stop" : "play")' in js and 'move("seek", {beat: 0})' in js
    assert 'e.target.closest(".row .tr")' in js and "Math.round((a - 1) * per() + at * beats)" in js


def test_nothing_is_drawn_over_the_timeline_and_activity_loops_on_its_line():
    """Anthony, 5 December 2026: thinking and activity as a looping marquee where the activity line is; "Don't
    obscure the timeline anymore"."""
    static = Path(line_commands.__file__).parent / "static"
    html = (static / "line" / "index.html").read_text()
    js = (static / "shell" / "line.js").read_text()
    timeline = html[html.index('<section id="tl"') : html.index("</section>", html.index('<section id="tl"'))]
    assert "tlcap" not in html and "lask" not in timeline and 'id="tick"' in html
    assert 'e.type === "thought"' in js and "function tick(text, kind, live)" in js


def test_the_timeline_asks_sonnet():
    """Anthony, 5 December 2026: "I want to use sonnet 5.5"."""
    js = (Path(line_commands.__file__).parent / "static" / "shell" / "line.js").read_text()
    assert 'const MODEL = "claude-sonnet-5-5";' in js and "model: MODEL" in js


def test_the_activity_line_always_scrolls_at_one_speed():
    """Anthony, 5 December 2026: "always scrolls at a standard, readable speed"."""
    js = (Path(line_commands.__file__).parent / "static" / "shell" / "line.js").read_text()
    assert "const MQ_PX_S = 90;" in js and "requestAnimationFrame(roll)" in js
    assert "it fits: no need to move" not in js


def test_the_timeline_zooms_and_scrolls_and_a_drag_is_not_a_tap():
    """Anthony, 5 December 2026: "be able to zoom in and out and scroll the timeline"."""
    static = Path(line_commands.__file__).parent / "static"
    js = (static / "shell" / "line.js").read_text()
    css = (static / "shell" / "line.css").read_text()
    assert 'data-z="${d}"' in js and 'zk("in", "Zoom in"' in js and 'zk("out", "Zoom out"' in js
    assert '"pointermove"' in js and '"wheel"' in js and "{passive: false}" in js
    assert "if (L.dragged) { L.dragged = false; return; }" in js
    assert "#tlrows{touch-action:none}" in css


def test_the_clips_show_what_they_play_and_the_tracks_zoom():
    """Anthony, 6 December 2026: "The timeline needs vertical zoom and to render waveform/midi in the clips"."""
    js = (Path(line_commands.__file__).parent / "static" / "shell" / "line.js").read_text()
    assert 'command("arrangement.clips")' in js and 'command("arrangement.peaks"' in js
    assert "function wave(" in js and "function notes(" in js and "function setRows(" in js
    assert 'data-z="${d}"' in js and '"tall"' in js and '"short"' in js


def test_a_pan_moves_what_is_drawn_and_glides_and_clips_stay_off_the_names():
    """Anthony, 6 December 2026: "Horizontal panning is too slow and insensitive. Fix both types of pans to be
    smoother and faster" and "The clips cover the track names on the left"."""
    static = Path(line_commands.__file__).parent / "static" / "shell"
    js, css = (static / "line.js").read_text(), (static / "line.css").read_text()
    assert "function shift()" in js and "function glide(" in js and "function placeRows()" in js
    assert "overflow:hidden}" in css.split(".row>.tr{", 1)[1].split("\n", 1)[0]
