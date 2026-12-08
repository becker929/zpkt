"""One clip in detail on /line/ (Anthony, 7 December 2026: "a view in timeline where I click on a clip and shows that
clip in detail. And I want it have music notation option for midi clips"). The page's wiring, and score.js, which
writes a MIDI clip as ABC for abcjs to engrave, run in WebKit. The WebKit part is skipped when playwright or its
WebKit is missing."""

from __future__ import annotations

from pathlib import Path

import pytest

from zpkt.app import clipview, line_commands

from .test_shell_static import fetch

SHELL = Path(line_commands.__file__).parent / "static" / "shell"


def test_a_tap_on_a_clip_opens_it_and_the_score_is_served(rig):
    js, html = (SHELL / "line.js").read_text(), (SHELL.parent / "line" / "index.html").read_text()
    assert 'id="tlclip"' in html and "/app/shell/score.js" in html
    assert 'data-r="${esc(r.id)}"' in js and "return openClip(rg.dataset.r);" in js
    assert '"/app/shell/abcjs-basic-min.js"' in js and "window.Score.abc(" in js
    assert "clip open: " in js  # the agent hears which clip is open
    for name in ("score.js", "abcjs-basic-min.js"):
        assert fetch(rig, f"/app/shell/{name}")[0] == 200
    assert (SHELL / "abcjs-LICENSE.md").is_file()


def test_a_drum_racks_clip_names_its_pads():
    assert "can_have_drum_pads" in clipview.READ and '_d["pads"]' in clipview.READ


playwright_sync = pytest.importorskip("playwright.sync_api")


@pytest.fixture(scope="module")
def page():
    with playwright_sync.sync_playwright() as p:
        try:
            b = p.webkit.launch()
        except Exception as exc:
            pytest.skip(f"WebKit is not available: {str(exc)[:80]}")
        pg = b.new_page()
        pg.set_content("<div id=x></div>")
        pg.add_script_tag(path=str(SHELL / "abcjs-basic-min.js"))
        pg.add_script_tag(path=str(SHELL / "score.js"))
        yield pg
        b.close()


def abc(page, notes, **opts) -> tuple[str, list[str]]:
    opts = {"from": 0, "to": 4, "beatsPerBar": 4, **opts}
    got = page.evaluate(
        "([n, o]) => { const t = Score.abc(n, o); return [t, ABCJS.renderAbc('x', t)[0].warnings || []]; }",
        [notes, opts],
    )
    return got[0], got[1]


def music(text: str) -> str:
    return text.strip().split("\n")[-1]


def test_a_minor_line_is_spelled_in_its_key_and_held_notes_are_tied(page):
    notes = [[57, 0, 0.5, 100], [60, 0.5, 0.5, 100], [64, 1, 0.5, 100], [68, 1.5, 0.5, 100], [69, 2, 3, 100]]
    text, warnings = abc(page, notes, to=8)
    assert warnings == []
    assert "K:Am clef=treble" in text  # A3 at the bottom still reads on the treble staff
    assert music(text).startswith("A,2C2 E2^G2 A8- | A4")  # G sharp, a minor key's leading tone; tied over the bar


def test_both_hands_go_on_a_grand_staff_and_a_low_part_an_octave_down(page):
    text, warnings = abc(page, [[64, 0, 4, 80], [67, 0, 4, 80], [36, 0, 2, 100], [31, 2, 2, 100]])
    assert warnings == [] and "%%score {1 | 2}" in text and "V:2 clef=bass" in text
    text, _ = abc(page, [[29, 0, 1, 100], [31, 1, 1, 100], [33, 2, 2, 100]])
    assert "clef=bass-8" in text and music(text).startswith("F,,4 G,,4")  # written an octave up under the 8


def test_lengths_split_at_the_beat_and_accidentals_hold_through_the_bar(page):
    text, _ = abc(page, [[61, 0.5, 1, 100], [61, 1.5, 0.5, 100], [60, 2, 1, 100]])
    assert music(text) == "z2^C2- C2C2 =C4 z4 |]"  # tied over beat 2; the sharp holds, the natural is written


def test_legato_overlap_is_not_a_chord_and_drums_get_a_percussion_staff(page):
    text, _ = abc(page, [[60, 0, 1.25, 100], [62, 1, 3, 100]])
    assert "[" not in music(text)
    pads = {"36": "Kick", "38": "Snare", "42": "Closed Hat"}
    text, warnings = abc(page, [[36, 0, 0.25, 100], [42, 0, 0.25, 80], [38, 1, 0.25, 100]], pads=pads)
    assert warnings == [] and "clef=perc" in text and "!style=x!g" in text and "c" in music(text)
