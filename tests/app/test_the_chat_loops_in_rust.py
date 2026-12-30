"""To hear bars again never changes the song. The messages are those of December 29, 2026, when they were made as copies."""

from __future__ import annotations

import json

import pytest

from tests.app.test_chat_in_rust import PROGRAM
from tests.app.test_several_models_in_rust import Page, lines, page, song  # noqa: F401  (page is a fixture)

pytestmark = pytest.mark.skipif(not PROGRAM, reason="ZPKT_RUST_PROGRAM names no program")


def move(does: str, track: str, bars: list[int], goal: int) -> str:
    return json.dumps({"do": does, "track": track, "bars": bars, "goal": goal})


def test_every_way_to_ask_for_a_loop_is_played(page: Page) -> None:  # noqa: F811
    was = song()
    for text, first, last in [
        ("Loop 8 bars starting at 9", 9, 16),
        ("Loop 4 bars", 9, 12),
        ("Extend the looo to 8 bars long", 9, 16),
        ("Loop 5 thru 12", 5, 12),
        ("Play the track looped from 13 to 16", 13, 16),
        ("No what plays is 5 thru 7", 13, 16),
        ("Please update the playback region to 9 thru 16", 9, 16),
        ("make it 4 bars longer", 9, 20),
        ("loop the last 8 bars", 17, 24),
        ("Loop 16 bars starting at 13", 13, 24),
    ]:
        take = page.say("deepseek", text)
        assert take["plays"] == {"from": first, "to": last}, (text, take)
        assert f"Bars {first} to {last}, round and round." in str(take["replies"]) and len(take["replies"]) == 1, text
    assert "The song ends at bar 24." in str(take["replies"])
    assert page.models.told == {"deepseek": [], "claude": [], "lfm3": []} and song() == was


def test_a_copy_for_one_who_only_listens_waits_for_a_pick(page: Page) -> None:  # noqa: F811
    was = song()
    page.models.say["deepseek"] = lambda _: move("copy", "Hats", [1, 4], 9)
    take = page.say("deepseek", "let the loop thing go round bars 1 and 4 for the hats")
    assert song() == was and take["used"] == "now" and [key["key"] for key in take["keys"]] == ["now", "A"]
    assert 'type "loop bars 9 to 16"' in take["replies"][-1]["said"]
    take = page.say("deepseek", "copy the hats of bars 1 to 4 to bar 9")
    assert take["used"] == "after" and len(lines()) == 1  # that is what was asked for


def test_an_edit_that_is_said_twice_is_made_once(page: Page) -> None:  # noqa: F811
    """A second move of the same bars found nothing there, and cleared what the first one had brought."""
    page.models.say["deepseek"] = lambda _: "\n".join([move("move", "Hats", [13, 16], 1)] * 2)
    page.say("deepseek", "move bars 13 to 16 of the hats to bar 1")
    assert len(lines()) == 1
    was = song()
    page.models.say["claude"] = page.models.say["deepseek"]
    take = page.say("deepseek", "move bars 13 to 16 of the hats to bar 1")
    assert song() == was and "Hats has nothing in bars 13 to 16 to move" in str(take)


def test_a_muted_track_is_heard_alone_and_stays_muted(page: Page) -> None:  # noqa: F811
    page.say("deepseek", "hats down")
    page.models.say["deepseek"] = lambda _: json.dumps({"do": "mute", "track": "Pad"})
    page.say("deepseek", "mute the pad")
    was = song()
    take = page.say("deepseek", "solo the pad and the kick")
    assert [key["name"] for key in take["keys"]] == ["All", "Kick", "Pad"] and take["solo"]
    assert "Pad is muted in the song, and stays so." in str(take["replies"]) and set(take["sounds"]) == {
        "before",
        "solo1",
        "solo2",
    }
    take = page.say("deepseek", "unsolo")
    assert take["plays"]["from"] == take["bars"][0] and len(page.models.told["deepseek"]) == 2 and song() == was


def test_an_edit_and_then_a_solo(page: Page) -> None:  # noqa: F811
    page.models.say["deepseek"] = lambda _: json.dumps({"do": "mute", "track": "Pad"})
    page.say("deepseek", "mute the pad")
    page.models.say["deepseek"] = lambda _: json.dumps({"do": "unmute", "track": "Pad"})
    take = page.say("deepseek", "Unmute and solo the pad")
    assert take["message"] == "Unmute and solo the pad" and take["then"] == "solo the pad"  # the page sends that next
    assert (
        page.models.told["deepseek"][-1]["messages"][-1]["content"].endswith("Unmute the pad")
        and take["used"] == "after"
    )
    assert "then" not in page.say("deepseek", take["then"])


def test_a_question_of_zpkt_is_seen(page: Page) -> None:  # noqa: F811
    """There is no card for it, so it was never shown, and the same message was sent four times."""
    page.models.say["deepseek"] = lambda _: json.dumps({"do": "delete", "track": "Pad"})
    was = song()
    take = page.say("deepseek", "delete the pad")
    assert "Should I" in take["replies"][-1]["said"] and song() == was, take
    page.say("deepseek", "yes")
    assert song() != was


def test_a_model_gives_what_only_plays_back_to_zpkt(page: Page) -> None:  # noqa: F811
    was = song()
    page.models.say["deepseek"] = lambda _: '{"do":"zpkt","say":"loop bars 9 to 16"}'
    take = page.say("deepseek", "I want to vibe with the second half of it")
    assert take.get("then") == "loop bars 9 to 16", take
    assert not take["failed"] and len(take["replies"]) == 1 and song() == was
    assert "loop, bars 9 to 16" not in str(take) and "zpkt does that itself" in take["replies"][-1]["said"]
    assert (
        page.say("deepseek", take["then"])["plays"] == {"from": 9, "to": 16} and len(page.models.told["deepseek"]) == 3
    )
    page.models.say["deepseek"] = lambda _: '{"do":"zpkt","say":"delete Pad"}'
    page.models.say["claude"] = page.models.say["deepseek"]
    take = page.say("deepseek", "I want to vibe with the pad gone")
    assert "then" not in take and song() == was  # it can only ever play


def test_all_other_tracks_are_not_those_just_muted(page: Page) -> None:  # noqa: F811
    page.models.say["deepseek"] = lambda _: json.dumps({"do": "mute", "track": "Pad"})
    page.say("deepseek", "mute the pad")
    both = [json.dumps({"do": "unmute", "track": name}) for name in ("Pad", "Hats")]
    page.models.say["deepseek"] = lambda _: "\n".join([json.dumps({"do": "level", "track": "Hats", "by": -1}), *both])
    page.say("deepseek", "hats down 1 dB, and unmute all other tracks")
    made = "\n".join(lines())
    assert "Hats.volume" in made and "Pad.on=true" not in made, made


def test_a_plain_message_may_go_back_to_zpkt_too(page: Page) -> None:  # noqa: F811
    """This one asks for no versions, so one answer is read, not three."""
    page.models.say["deepseek"] = lambda _: '{"do":"zpkt","say":"solo the Pad"}'
    take = page.say("deepseek", "is the Pad in tune with the others in bar 9?")
    assert take.get("then") == "solo the Pad" and lines() == [], take
