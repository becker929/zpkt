"""The chat page (/daw/chat): a message, its sound before and after, a pick. The model is invented; the sound is rendered."""

from __future__ import annotations

import dataclasses
import io
import json
import re
import stat
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import soundfile as sf

from tests.app.test_daw_examples_page import PHONES, raw
from tests.daw.chat_song import KEY, RATE, OpenRouter, a_song
from zpkt.ableton_live import config
from zpkt.app.adapters import AppContext
from zpkt.app.adapters.studio import StudioAdapter
from zpkt.app.chat_page import ChatMount, ChatPage
from zpkt.daw import chat, chat_punch, edits, runs

PAGE, SONG = "/daw/chat", "Secret name"


def answer(body: dict[str, Any]) -> str:
    text = body["messages"][-1]["content"]
    text = text if isinstance(text, str) else text[-1]["text"]
    if "hit harder" in text:
        by = -1 - next(n for n, way in enumerate(chat_punch.WAYS) if text.endswith(way))
        return json.dumps({"do": "level", "track": "Kick", "by": by})
    if "mute the pad" in text:
        return json.dumps({"do": "mute", "track": "Pad"})
    if "bigger" in text:
        by = 3 + len(text) % 7 / 10  # each way is asked in other words, so each version is another
        return json.dumps({"do": "level", "track": "Kick", "by": round(by, 1), "bars": [9, 12]})
    if "drums" in text or "tops" in text:  # one message with two meanings. Those of the tops sound the same
        some = [("Clap", "Hats"), ("Tops",)] if "tops" in text else [("Clap", "Hats"), ("Kick",)]
        rows = [[{"do": "reading", "says": f"turn {' and '.join(who)} down"}, *({"do": "level", "track": t, "by": -4} for t in who)] for who in some]  # fmt: skip
        return "\n".join(json.dumps(row) for rows_ in rows for row in rows_)
    if "loud" in text:
        return "The kick is at -4 dB."
    if "cowbell" in str(body["messages"][-3:]):  # also when it is asked to put that right
        return json.dumps({"do": "level", "track": "Cowbell", "by": 1})
    return json.dumps({"do": "level", "track": "Hats", "by": -6, "bars": [17, 20]})


@pytest.fixture
def app(rig: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    for name, value in {"CONFIG_DIR": tmp_path / "config", "RIG_CONFIG": tmp_path / "rig.toml", "DAW_KEEP": "off",
                        "DAW_CHAT_KEY": tmp_path / "key.txt", "DAW_CHAT": "true"}.items():  # fmt: skip
        monkeypatch.setenv(f"ZPKT_{name}", str(value))
    (tmp_path / "key.txt").write_text(KEY)
    config.rig.cache_clear()
    a_song(tmp_path)
    model = OpenRouter(answer)
    talks = list[chat.Chat]()

    def talk(name: str) -> chat.Chat:
        talks.append(chat.Chat(lambda: runs.find(name), door=model.door(tmp_path / "key.txt")))
        return talks[-1]

    rig.desk.settings = dataclasses.replace(rig.desk.settings, page_secret_file=tmp_path / "page-secret")
    rig.page = ChatPage(talk)
    rig.desk.mounts.add(PAGE, ChatMount(rig.page))
    yield rig
    for one in talks:
        one._get_old()  # else its render speaks in the next test
    model.close()
    config.rig.cache_clear()


def page_of(app: Any) -> dict[str, str]:
    cookie = raw(app, "GET", PAGE, {})[2]["Set-Cookie"].split(";")[0]
    return {"Cookie": cookie, "Origin": app.url}


def ask(app: Any, path: str, body: Any = None, code: int = 200) -> Any:
    got = raw(app, "POST" if body is not None else "GET", PAGE + path, page_of(app), body)
    assert got[0] == code, got[1][:300]
    return json.loads(got[1])


def follow(app: Any, job: int) -> list[dict[str, Any]]:
    news, done = list[dict[str, Any]](), False
    while not done:
        got = ask(app, f"/news?job={job}&from={len(news)}")
        news, done = news + got["news"], got["done"]
    return news


def called(pg: Any, key: str) -> str:
    """What the page calls this version: its letter, or the name that it has."""
    return str(pg.locator(f".take .key[data-key={key}] span").inner_text())


def heard(app: Any, mark: str, more: str = "") -> tuple[np.ndarray, int]:
    code, body, head = raw(app, "GET", f"{PAGE}/sound/{mark}.flac{more}", page_of(app))
    assert code == 200 and head["Content-Type"] == "audio/flac"
    return sf.read(io.BytesIO(body))


def test_nobody_but_the_page_can_send_a_message(app: Any) -> None:
    page = page_of(app)
    cookie = {"Cookie": page["Cookie"]}
    for path in ("/songs.json", "/news?job=1", "/now?song=x", "/versions?song=x", "/sound/abc.flac"):
        assert raw(app, "GET", PAGE + path, {})[0] == 401
    for path in ("/open", "/say", "/keep", "/why", "/save", "/put-back"):
        for nobody in ({}, cookie, {**page, "Authorization": "Bearer x"}):
            assert raw(app, "POST", PAGE + path, nobody, {"song": SONG, "text": "a"})[0] == 401
    assert ask(app, "/say", {"song": SONG, "text": " "}, 409)["error"] == "say what to change"
    assert "not here" in ask(app, "/say", {"song": "../x", "text": "a"}, 409)["error"]
    assert ask(app, "/say", {"text": "a"}, 400) and ask(app, "/news?job=99", None, 409)
    assert raw(app, "GET", f"{PAGE}/sound/..%2f..%2fkey.txt.flac", page)[0] == 404
    assert raw(app, "GET", f"{PAGE}/index.html", page)[0] == 404


def test_it_is_off_until_you_turn_it_on(app: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ZPKT_DAW_CHAT", "false")
    config.rig.cache_clear()
    assert ask(app, "/songs.json") == {"on": False, "songs": [SONG]}
    assert ask(app, "/open", {"song": SONG})["on"] is False
    assert "off" in ask(app, "/say", {"song": SONG, "text": "hats down"}, 409)["error"]


def test_the_homepage_leads_to_it_while_it_is_on(app: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    studio = StudioAdapter(AppContext(app.desk.bus, app.desk, app.desk.settings))
    studio.start()
    link = f'<a class=chat href="{PAGE}">'.encode()
    home = raw(app, "GET", "/", {})[1]
    assert link in home and home.index(link) < home.index(b'<a href="/app/">')  # it comes first
    assert b'<a id="home" href="/"' in raw(app, "GET", PAGE, {})[1]
    monkeypatch.setenv("ZPKT_DAW_CHAT", "false")
    config.rig.cache_clear()
    assert link not in raw(app, "GET", "/", {})[1]
    monkeypatch.setenv("ZPKT_DAW_CHAT", "true")
    config.rig.cache_clear()
    app.desk.mounts.remove(PAGE)  # the daw adapter does not run
    assert link not in raw(app, "GET", "/", {})[1]
    studio.stop()


def test_an_edit_that_nobody_hears_says_so(app: Any) -> None:
    song = runs.find(SONG)
    edits.change(song, "Hats.on=false")
    song.save()
    ask(app, "/open", {"song": SONG})
    take = follow(app, ask(app, "/say", {"song": SONG, "text": "hats 6 dB down in bars 17 to 20"})["job"])[-1]["take"]
    assert take["silent"] == "Bars 17 to 21 sound the same as before. Hats: it is muted."


def test_a_message_is_heard_before_and_after_and_either_one_is_kept(app: Any) -> None:
    song = ask(app, "/open", {"song": SONG})
    assert song["song"] == {"name": SONG, "tempo": 240.0, "bars": 24} and song["takes"] == []
    news = follow(app, ask(app, "/say", {"song": SONG, "text": "hats 6 dB down in bars 17 to 20"})["job"])
    assert news[0]["what"] == "edits" and news[-1]["what"] == "done"
    take = news[-1]["take"]
    assert (take["used"], take["bars"], take["changed"], take["blind"]) == ("after", [17, 21], [17, 20], False)
    assert str(app.page.sounds.find(take["sounds"]["after"])) not in json.dumps(news) and "/" not in json.dumps(take)
    (old, rate), (new, _) = (heard(app, take["sounds"][k]) for k in ("before", "after"))
    assert old.shape == new.shape and len(old) == 5 * rate and np.abs(old - new).max() > 0.01  # a bar is a second here
    wide = [heard(app, take["whole"][k], "?bars=17-21&tempo=240")[0] for k in ("before", "after")]
    n = len(new) - rate // 40  # the short one fades at its end
    assert np.abs(wide[0][:n] - old[:n]).max() < 1e-3 and np.abs(wide[1][:n] - new[:n]).max() < 1e-3

    for name in ("before", "after", "before"):
        job = ask(app, "/keep", {"song": SONG, "id": take["id"], "name": name, "heard": ["before", "after"]})["job"]
        kept = follow(app, job)[-1]["take"]
        assert kept["used"] == name and kept["sounds"]["before"] == take["sounds"]["before"]
        gain = [t for t in runs.find(SONG).data.get("edits", []) if "Hats" in t]
        assert bool(gain) == (name == "after")
    assert ask(app, "/open", {"song": SONG})["takes"][-1]["used"] == "before"


def test_the_answer_plays_what_you_listen_to(app: Any) -> None:
    here = {"bars": [15, 20], "at": 16}
    news = follow(app, ask(app, "/say", {"song": SONG, "text": "hats 6 dB down in bars 17 to 20", "here": here})["job"])
    assert news[-1]["take"]["bars"] == [15, 20] and news[-1]["take"]["changed"] == [17, 20]


def test_each_track_alone_has_a_key(app: Any, browser: Any) -> None:
    pg = browser.new_context(viewport=PHONES[0]).new_page()
    wrong = list[str]()
    pg.on("pageerror", lambda e: wrong.append(str(e)))
    pg.goto(app.url + PAGE)
    pg.locator(".play:enabled").wait_for()
    was = runs.find(SONG).data
    box = pg.get_by_label("What should change?")
    box.fill("solo each track on its own key in bars 13 to 16")
    box.press("Enter")
    pg.locator(".keys.solo .key[data-key=solo4]:enabled").wait_for()
    assert pg.locator(".key").all_inner_texts() == ["All", "1 Kick", "2 Hats", "3 Clap", "4 Pad"]
    assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth")
    pg.get_by_role("button", name="Clap").click()
    pg.wait_for_function("Player.on === 'solo3' && Player.playing")
    pg.get_by_role("button", name="Write its name").click()
    assert box.input_value() == "Clap "
    assert pg.locator(".use").all_inner_texts() == ["Write its name", "One after another"]  # none puts it into the song
    assert runs.find(SONG).data == was and wrong == []


def test_bars_that_you_ask_for_play_in_the_open_card(app: Any, browser: Any) -> None:
    pg = browser.new_context(viewport=PHONES[0]).new_page()
    wrong = list[str]()
    pg.on("pageerror", lambda e: wrong.append(str(e)))
    pg.goto(app.url + PAGE)
    pg.locator(".play:enabled").wait_for()
    was, box = runs.find(SONG).data, pg.get_by_label("What should change?")

    def send(text: str) -> None:
        box.fill(text)
        pg.locator("body:not(.works)").wait_for()  # the message before is done
        box.press("Enter")

    send("loop 13 to 16")
    pg.wait_for_function("Player.playing && Player.deck.loop.join() === '12,16'")  # seconds: a bar is one here
    send("play from bar 9")
    pg.wait_for_function("Player.playing && Player.deck.loop.join() === '0,24' && Player.position() >= 8")
    assert pg.locator(".take").count() == 1 and runs.find(SONG).data == was
    send("stop")
    pg.wait_for_function("!Player.playing")
    send("hats 6 dB down in bars 17 to 20")
    pg.locator(".key[data-key=after]:enabled").wait_for()
    send("play bars 17 to 18")
    pg.wait_for_function("Player.playing && Player.on === 'after' && Player.deck.loop.join() === '16,18'")
    assert pg.locator(".take").count() == 1 and pg.locator("#list > :last-child.take").count() == 1  # below the answer
    pg.get_by_role("button", name="Before").first.click()
    pg.wait_for_function("Player.on === 'before'")
    assert wrong == []


def test_tracks_alone_go_one_after_another(app: Any, browser: Any) -> None:
    pg = browser.new_context(viewport=PHONES[0]).new_page()
    pg.goto(app.url + PAGE)
    pg.locator(".play:enabled").wait_for()
    box = pg.get_by_label("What should change?")
    box.fill("play each track one at a time in order in bars 13 to 14")
    box.press("Enter")
    for key in ("solo1", "solo2", "solo3", "solo4"):
        pg.wait_for_function(f"Player.playing && Player.on === '{key}'")
    pg.wait_for_function("!Player.playing")
    assert "1 Kick, 2 Hats, 3 Clap and 4 Pad." in pg.locator("#list").inner_text()
    # It goes on from the track that was chosen. From the last one a busy machine had 2 s for the next tap, and missed it.
    pg.locator(".key[data-key=solo1]").click()
    pg.get_by_role("button", name="One after another").click()
    pg.get_by_role("button", name="Stay on this one").click()
    stays = pg.evaluate("Player.playing && Player.on")
    assert stays in ("solo1", "solo2", "solo3", "solo4")
    box.fill("mute this one")
    with pg.expect_request(re.compile("/daw/chat/(say|send)$")) as asked:
        box.press("Enter")
    assert asked.value.post_data_json["here"]["key"] == stays


def test_the_sounds_of_tracks_alone_are_the_pages(app: Any) -> None:
    take = follow(app, ask(app, "/say", {"song": SONG, "text": "solo the pad and the kick in bars 5 to 6"})["job"])[-1][
        "take"
    ]
    assert take["solo"] and [key["name"] for key in take["keys"]] == ["All", "Kick", "Pad"]
    assert set(take["sounds"]) == {"before", "solo1", "solo2"} and take["used"] == "before" and not take["whole"]
    assert len(heard(app, take["sounds"]["solo2"])[0]) == 2 * RATE
    assert ask(app, "/open", {"song": SONG})["takes"][-1]["keys"] == take["keys"]


def test_a_vague_one_has_versions_and_the_pick_is_noted_on_this_machine_only(app: Any) -> None:
    news = follow(app, ask(app, "/say", {"song": SONG, "text": "make bars 9 to 12 bigger"})["job"])
    take = news[-1]["take"]
    assert news[0]["what"] == "versions" and take["blind"] and not take["picked"] and take["used"] == "now"
    names = [k["key"] for k in take["keys"]]
    assert names[:2] == ["now", "A"] and set(take["sounds"]) == set(names)
    kept = follow(app, ask(app, "/keep", {"song": SONG, "id": take["id"], "name": "A", "heard": ["A"]})["job"])[-1]["take"]  # fmt: skip
    assert kept["used"] == "A" and kept["picked"] and kept["what"] and set(kept["whole"]) == {"now", "A"}
    ask(app, "/why", {"song": SONG, "id": take["id"], "why": "it hits"})
    file = runs.home() / "chat" / "picks.jsonl"
    pick, why = (json.loads(line) for line in file.read_text().splitlines())
    assert (pick["picked"], pick["message"], pick["heard"]) == ("A", "make bars 9 to 12 bigger", ["A"])
    assert set(pick["versions"]) == set(names) - {"now"} and why["why"] == "it hits"
    assert stat.S_IMODE(file.stat().st_mode) == 0o600


def test_a_version_is_saved_and_opened_and_nothing_is_lost(app: Any) -> None:
    assert ask(app, f"/versions?song={SONG.replace(' ', '%20')}") == {"versions": []}
    first = ask(app, "/save", {"song": SONG, "name": "as it began"})
    assert (first["n"], first["new"]) == (1, True) and ask(app, "/save", {"song": SONG})["new"] is False
    follow(app, ask(app, "/say", {"song": SONG, "text": "hats 6 dB down in bars 17 to 20"})["job"])
    (runs.find(SONG).dir.parent / "private folder" / "Pad.wav").touch()
    got = ask(app, "/put-back", {"song": SONG, "n": 1})
    assert got["opened"]["name"] == "as it began" and got["saved"]["n"] == 2
    assert got["notes"] == ["Pad.wav was changed since"]  # a file's name, and not where it is
    assert not runs.find(SONG).data.get("edits") and ask(app, "/open", {"song": SONG})["takes"] == []
    kept = ask(app, f"/versions?song={SONG.replace(' ', '%20')}")["versions"]
    assert [(v["n"], v["now"]) for v in kept] == [(2, False), (1, True)]
    ask(app, "/put-back", {"song": SONG, "n": 2})
    assert len(runs.find(SONG).data["edits"]) > 0
    assert "no version 9" in ask(app, "/put-back", {"song": SONG, "n": 9}, 409)["error"]


def test_an_edit_without_sound_still_has_the_song_before_it(app: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    assert ask(app, f"/now?song={SONG.replace(' ', '%20')}")["ready"]
    monkeypatch.setattr(chat.Chat, "_render", lambda *_: ("", "zpkt daw can't play this yet. Hats: Wavetable"))
    take = follow(app, ask(app, "/say", {"song": SONG, "text": "hats down"})["job"])[-1]["take"]
    assert take["no_sound"] and not take["sounds"] and list(take["whole"]) == ["before"]
    assert take["missing"] == [] and take["short"] == {}
    follow(app, ask(app, "/keep", {"song": SONG, "id": take["id"], "name": "before", "heard": []})["job"])
    assert not runs.find(SONG).data.get("edits")


def test_what_changes_nothing_says_why(app: Any) -> None:
    said = follow(app, ask(app, "/say", {"song": SONG, "text": "the kick is loud"})["job"])[-1]["take"]
    assert said["said"] == "The kick is at -4 dB." and said["keys"] == []
    wrong = follow(app, ask(app, "/say", {"song": SONG, "text": "cowbell up"})["job"])[-1]["take"]
    assert "Cowbell" in wrong["failed"] and wrong["keys"] == []


@pytest.mark.parametrize("viewport", PHONES, ids=lambda v: str(v["width"]))
def test_an_edit_is_made_heard_and_taken_back_on_a_phone(app: Any, browser: Any, viewport: Any) -> None:
    pg = browser.new_context(viewport=viewport).new_page()
    wrong = list[str]()
    pg.on("pageerror", lambda e: wrong.append(str(e)))
    asked = list[Any]()
    pg.on("request", lambda r: asked.append(r.post_data_json["here"]) if r.url.endswith(("/say", "/send")) else None)
    pg.goto(app.url + PAGE)
    play = pg.get_by_role("button", name="Play", exact=True)
    pg.locator(".play:enabled").wait_for()  # the song as it is
    play.click()
    pg.wait_for_function("Player.playing")
    assert pg.locator("footer button:visible:not(#send, .to)").count() == 0  # play and stop are not beside the text box

    box = pg.get_by_label("What should change?")
    box.fill("hats 6 dB down in bars 17 to 20")
    box.press("Enter")
    pg.locator(".key[data-key=before]:enabled").wait_for()
    after, before = pg.locator(".key[data-key=after]"), pg.locator(".key[data-key=before]")
    pg.wait_for_function("Player.on === 'after' && Player.playing")
    assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth")
    small = "all => all.filter(b => b.offsetParent && (b.offsetHeight < 44 || b.offsetWidth < 44)).map(b => b.outerHTML)"  # fmt: skip
    assert pg.locator("button").evaluate_all(small) == []
    was = pg.evaluate("Player.position()")
    before.click()
    assert before.get_attribute("aria-pressed") == "true" and after.get_attribute("aria-pressed") == "false"
    went = pg.evaluate("[Player.position(), Player.deck.loop]")
    assert (went[0] - was) % (went[1][1] - went[1][0]) < 1.5  # the music went on, from the same place
    pg.get_by_role("button", name="Use Before").click()
    pg.get_by_text("Before is in the song").wait_for()
    pg.locator(".far button", has_text="Whole song").click()
    pg.wait_for_function("Player.deck.loop[1] - Player.deck.loop[0] > 20")

    box.fill("make bars 9 to 12 bigger")
    pg.locator("body:not(.works)").wait_for()  # the answer before is whole
    box.press("Enter")
    pg.locator(".key[data-key=A]:enabled").wait_for()
    assert [one["bars"] for one in asked] == [[1, 24], [1, 24]] and asked[0]["at"] < 24  # what was playing
    assert pg.locator(".past").count() == 2 and pg.locator(".tells").is_hidden()
    name = called(pg, "A")
    pg.get_by_role("button", name=f"Use {name}").click()
    pg.get_by_text(f"{name} is in the song").wait_for()
    assert "Kick" in pg.locator(".take .what").inner_text()  # what it does shows after the pick
    pg.get_by_label("Why?").fill("it hits")
    pg.get_by_role("button", name="Save").click()
    pg.get_by_text("“it hits”").wait_for()

    box.fill("seven ways to make the kick hit harder")
    pg.locator("body:not(.works)").wait_for()  # the answer before is whole
    box.press("Enter")
    pg.locator(".take .key[data-key=G]:enabled").wait_for()
    assert pg.locator(".take .key").count() == 8 and pg.locator("button").evaluate_all(small) == []
    assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth")

    pg.set_viewport_size({"width": viewport["width"], "height": 380})  # the keyboard is up: the versions still fit
    pg.locator(".take .far").wait_for(state="hidden")
    pg.set_viewport_size(viewport)

    pg.reload()  # what was said is still there
    pg.locator(".key[data-key=A]:enabled").wait_for()
    assert pg.locator(".said").all_inner_texts() == ["hats 6 dB down in bars 17 to 20", "make bars 9 to 12 bigger", "seven ways to make the kick hit harder"]  # fmt: skip
    assert wrong == []


def test_each_meaning_of_a_message_has_its_name_before_the_pick(app: Any, browser: Any) -> None:
    pg = browser.new_context(viewport=PHONES[0]).new_page()
    wrong = list[str]()
    pg.on("pageerror", lambda e: wrong.append(str(e)))
    pg.goto(app.url + PAGE)
    pg.locator(".play:enabled").wait_for()
    box = pg.get_by_label("What should change?")
    box.fill("the drums down 4 dB")
    box.press("Enter")
    pg.locator(".take .key[data-key=B]:enabled").wait_for()
    what = pg.locator(".take .what > div").first
    a, b = called(pg, "A"), called(pg, "B")
    assert what.inner_text().split("\n") == [
        "Which of these did you mean?",
        f"{a}: turn Clap and Hats down",
        f"{b}: turn Kick down",
    ]
    assert pg.evaluate("Player.on") == "A" and pg.locator(".take .key").count() == 3
    pg.locator(".take .key[data-key=B]").click()
    assert pg.locator(".tells").inner_text().startswith(f"{b}: Kick")  # what zpkt would do, in its own words
    assert not runs.find(SONG).data.get("edits")
    pg.get_by_role("button", name=f"Use {b}").click()
    pg.get_by_text(f"{b} is in the song").wait_for()
    assert "Kick" in what.inner_text() and "Which" not in what.inner_text()

    box.fill("the tops down 4 dB")
    pg.locator("body:not(.works)").wait_for()
    box.press("Enter")
    pg.locator(".take .key[data-key=after]:enabled").wait_for()  # both sound the same, so it is one edit
    pg.wait_for_function("Player.on === 'after'")
    assert (
        pg.locator(".take .key").all_inner_texts() == ["Before", called(pg, "after")]
        and "Which" not in what.inner_text()
    )
    assert wrong == []


def test_versions_that_come_while_the_first_one_loads_can_be_heard_too(app: Any, browser: Any) -> None:
    pg = browser.new_context(viewport=PHONES[0]).new_page()
    pg.goto(app.url + PAGE)
    pg.locator(".play:enabled").wait_for()
    held = list[Any]()
    pg.route("**/sound/*.flac*", lambda route: route.continue_() if held else held.append(route))
    box = pg.get_by_label("What should change?")
    box.fill("seven ways to make the kick hit harder")
    box.press("Enter")
    pg.locator(".take .key[data-key=G]").wait_for()
    box.fill("the next one")
    pg.locator("body:not(.works)").wait_for()  # the answer is whole, and the first sound still isn't here
    held[0].continue_()
    pg.locator(".take .key[data-key=G]:enabled").wait_for(timeout=10_000)
    assert pg.locator(".take .key:enabled").count() == 8 and pg.evaluate("Player.on") == "A"


def test_a_version_is_saved_and_opened_on_a_phone(app: Any, browser: Any) -> None:
    pg = browser.new_context(viewport=PHONES[0]).new_page()
    wrong = list[str]()
    pg.on("pageerror", lambda e: wrong.append(str(e)))
    pg.goto(app.url + PAGE)
    pg.locator(".play:enabled").wait_for()
    shelf = pg.get_by_role("button", name="Versions")
    shelf.click()
    pg.get_by_text("None yet.").wait_for()
    pg.get_by_label("Name of the version").fill("as it began")
    pg.get_by_role("button", name="Save").click()
    pg.get_by_text("Saved: as it began").wait_for()
    pg.get_by_text("In the song now").wait_for()
    small = "all => all.filter(b => b.offsetHeight < 44 || b.offsetWidth < 44).map(b => b.outerHTML)"
    assert pg.locator("#versions button").evaluate_all(small) == []
    assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth")
    pg.get_by_role("button", name="Close").click()

    box = pg.get_by_label("What should change?")
    box.fill("hats 6 dB down in bars 17 to 20")
    box.press("Enter")
    pg.locator(".key[data-key=before]:enabled").wait_for()
    shelf.click()
    pg.get_by_role("button", name="Open as it began").click()
    pg.get_by_text('The song from before is saved as "before opening 1".').wait_for()
    pg.locator(".play:enabled").wait_for()
    assert pg.locator(".said").count() == 0 and not runs.find(SONG).data.get("edits")
    assert wrong == []


LONG = "; ".join(f"Track number {n}: nothing plays on it" for n in range(40))


def test_what_cannot_be_played_says_so_first_and_is_undone_with_a_tap(
    app: Any, browser: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    pg = browser.new_context(viewport=PHONES[0]).new_page()
    wrong = list[str]()
    pg.on("pageerror", lambda e: wrong.append(str(e)))
    pg.goto(app.url + PAGE)
    pg.locator(".play:enabled").wait_for()
    monkeypatch.setattr(chat.Chat, "_render", lambda *_: ("", f"zpkt daw can't play this yet. {LONG}"))
    monkeypatch.setattr(chat.chat_words, "in_words", lambda *_, **__: [f"{LONG} on again"])
    box = pg.get_by_label("What should change?")
    box.fill("hats 6 dB down")
    box.press("Enter")
    pg.get_by_text("Done, but it can't be played yet").wait_for()
    undo = pg.get_by_role("button", name="Undo")

    def sees(what: str) -> None:  # the page scrolls to its end a moment after a card grew
        pg.wait_for_function(
            """what => { const r = [...document.querySelectorAll(what)].find(e => e.offsetParent).getBoundingClientRect();
            return r.top >= 0 && r.bottom <= document.querySelector('footer').getBoundingClientRect().top; }""", arg=what,
        )  # fmt: skip

    pg.locator(".play:enabled").wait_for()  # the song before it plays
    pg.get_by_role("button", name="Before, bars 1 to 24").wait_for()
    assert pg.locator(".key:visible").count() == 0  # no key that does nothing
    sees(".take")  # all of it is in sight, though the lists are long
    tall = pg.locator(".take").evaluate("e => e.offsetHeight")
    pg.get_by_role("button", name="More").click()
    assert pg.locator(".text").evaluate("e => e.scrollHeight > e.clientHeight")  # the whole list, in a box that scrolls
    sees(".play")
    sees(".keep")
    pg.get_by_role("button", name="Less").click()
    assert pg.locator(".take").evaluate("e => e.offsetHeight") == tall
    assert runs.find(SONG).data["edits"]
    undo.click()
    pg.get_by_text("The song is as it was").wait_for()
    pg.get_by_role("button", name="Redo").wait_for()
    assert app.page.talk(SONG).history()[-1]["kept"] == "before"
    assert wrong == []


def test_every_edit_can_be_undone_with_a_tap(app: Any, browser: Any) -> None:
    pg = browser.new_context(viewport=PHONES[0]).new_page()
    pg.goto(app.url + PAGE)
    pg.locator(".play:enabled").wait_for()
    box = pg.get_by_label("What should change?")
    box.fill("hats 6 dB down in bars 17 to 20")
    box.press("Enter")
    pg.wait_for_function("Player.on === 'after' && Player.playing")
    pg.locator(".key[data-key=before]:enabled").wait_for()
    pg.get_by_role("button", name="Undo").click()
    pg.get_by_text("Before is in the song").wait_for()
    assert pg.evaluate("Player.on") == "before"  # you hear what is in the song
    pg.locator(".key[data-key=after]").click()
    pg.get_by_role("button", name=f"Use {called(pg, 'after')}").click()
    pg.get_by_role("button", name="Undo").wait_for()


def a_gap() -> None:
    """The song plays in bars 1 to 8 and 61 to 76, and is silent between them."""
    song = runs.find(SONG)
    for track in song.data["tracks"]:
        for clip in track["clips"]:
            if clip["start"] >= 32:
                clip["start"], clip["end"] = clip["start"] + 208, clip["end"] + 208
    song.save()


def test_the_bars_that_have_sound_are_measured(app: Any) -> None:
    a_gap()
    mark = ask(app, "/now?song=Secret%20name")["whole"]
    assert ask(app, f"/sound/{mark}.json?tempo=240") == {"loud": [[1, 8], [61, 76]]}
    assert "not here" in ask(app, "/sound/abc.json?tempo=240", None, 404)["error"]
    assert raw(app, "GET", f"{PAGE}/sound/{mark}.json?tempo=240", {})[0] == 401


def test_a_silent_part_says_so_and_a_tap_goes_to_the_next_sound(app: Any, browser: Any) -> None:
    a_gap()
    pg = browser.new_context(viewport=PHONES[0]).new_page()
    pg.goto(app.url + PAGE)
    pg.get_by_text("Silent from bar 9").wait_for()
    pg.get_by_role("button", name="Next sound: bar 61").click()
    pg.get_by_role("button", name="Bars 45 to 76").wait_for()
    pg.wait_for_function("Player.playing && Player.position() >= 60")  # bar 61: a bar is a second long
    assert pg.evaluate("Player.position()") < 64
    assert pg.locator(".quiet").is_hidden()


# The page's own AudioContext, so that a test can pause it as a phone does. The page is not told of it by the test.
HELD = "const Real = AudioContext; window.made = []; window.AudioContext = class extends Real { constructor(...a) { super(...a); made.push(this); } };"  # fmt: skip


def test_the_page_notices_that_the_phone_paused_the_sound(app: Any, browser: Any) -> None:
    pg = browser.new_context(viewport=PHONES[0]).new_page()
    pg.add_init_script(HELD)
    pg.goto(app.url + PAGE)
    pg.locator(".play:enabled").wait_for()
    pg.get_by_role("button", name="Play", exact=True).click()
    pg.wait_for_function("Player.position() > 1 && Player.position() < 9")
    pg.evaluate("made[0].suspend()")
    pg.get_by_role("button", name="Play", exact=True).wait_for()  # and not "Stop", with nothing to hear
    was = pg.evaluate("Player.position()")
    pg.evaluate("made[0].resume()")  # the call is over: the music goes on from there by itself
    pg.get_by_role("button", name="Stop").wait_for()
    assert -0.1 < pg.evaluate("Player.position()") - was < 2

    pg.evaluate("made[0].suspend()")
    pg.get_by_role("button", name="Play", exact=True).click()  # or with one tap, on a new connection
    pg.wait_for_function(f"made.length === 2 && Player.playing && Player.position() > {was + 0.5}")
    pg.wait_for_function("made[0].state === 'closed'")

    pg.evaluate("Object.assign(AudioContext.prototype, {resume() { return this.suspend(); }}); made[1].suspend()")
    pg.get_by_role(
        "button", name="Play", exact=True
    ).click()  # the phone gives nothing: the key doesn't go on saying "Stop"
    pg.get_by_role("button", name="Stop").wait_for()
    pg.get_by_role("button", name="Play", exact=True).wait_for()


def test_a_tap_on_play_makes_a_new_connection_to_the_speaker(app: Any, browser: Any) -> None:
    """An iPhone's went silent, and still said that it was running. Only a new one had sound again."""
    pg = browser.new_context(viewport=PHONES[0]).new_page()
    wrong = list[str]()
    pg.on("pageerror", lambda e: wrong.append(str(e)))
    pg.add_init_script(HELD)
    pg.goto(app.url + PAGE)
    pg.locator(".play:enabled").wait_for()
    assert pg.evaluate("made.length") == 0  # none before a tap: a phone keeps such a one shut
    assert pg.get_by_role("button", name="No sound?").is_hidden()
    pg.get_by_role("button", name="Play", exact=True).click()
    pg.wait_for_function("Player.position() > 1 && Player.position() < 9")
    pg.get_by_role("button", name="Stop").click()
    was = pg.evaluate("Player.position()")
    pg.evaluate("(now => { Date.now = () => now() + 60000; })(Date.now)")  # a minute later
    pg.get_by_role("button", name="Play", exact=True).click()
    pg.wait_for_function(f"made.length === 2 && made[1].state === 'running' && Player.position() > {was + 0.2}")
    assert pg.evaluate("Player.position()") - was < 5  # from the same place

    pg.get_by_role("button", name="No sound?").click()
    pg.get_by_text("send a picture of this line: running, ").wait_for()
    assert "clock 0.00" not in pg.locator(".take").inner_text()
    pg.wait_for_function("made.length === 3 && Player.playing")  # and the music goes on
    pg.wait_for_function("made[0].state === 'closed' && made[1].state === 'closed'")
    assert wrong == []


IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 19_2 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/19.2 Mobile/15E148 Safari/604.1"  # fmt: skip
# A connection that can lie as a phone's does: `lie` holds what it says of itself, and whether it answers at all.
LIAR = """const Real = AudioContext; window.made = [];
window.AudioContext = class extends Real {
  constructor(...a) { super(...a); this.lie = {}; made.push(this); }
  get state() { return this.lie.state ?? super.state; }
  get currentTime() { return this.lie.at ?? super.currentTime; }
  resume() { return this.lie.dead ? new Promise(() => {}) : super.resume(); }
};
let hides = false;
Object.defineProperty(document, "hidden", { get: () => hides });
window.leaves = on => { hides = on; document.dispatchEvent(new Event("visibilitychange")); };"""
LIES = {
    "it says running, and stands still": "c.lie = {state: 'running', at: c.currentTime, dead: true}",
    "it stays interrupted, and never answers": "c.lie = {state: 'interrupted', at: c.currentTime, dead: true}",
    "it is shut": "c.close()",
}


def on_an_iphone(app: Any, browser: Any) -> Any:
    """The page plays, a second or more into the song."""
    pg = browser.new_context(viewport=PHONES[0], user_agent=IPHONE).new_page()
    pg.add_init_script(LIAR)
    pg.goto(app.url + PAGE)
    pg.locator(".play:enabled").click()
    pg.wait_for_function("Player.position() > 1 && Player.position() < 9")
    return pg


def test_the_music_goes_on_when_you_come_back_from_another_app(app: Any, browser: Any) -> None:
    pg = on_an_iphone(app, browser)
    pg.evaluate("leaves(true)")
    pg.wait_for_function("made[0].state === 'suspended' && !Player.playing")  # the page lets go by itself
    was = pg.evaluate("Player.position()")
    pg.evaluate("leaves(false)")
    pg.wait_for_function(f"Player.playing && Player.position() > {was + 0.3}")
    assert pg.evaluate("Player.position()") - was < 5 and pg.evaluate("made.length") == 1
    assert pg.locator("#again").is_hidden()


@pytest.mark.parametrize("lie", LIES.values(), ids=LIES)
def test_one_tap_anywhere_brings_the_sound_back(app: Any, browser: Any, lie: str) -> None:
    pg = on_an_iphone(app, browser)
    pg.evaluate("leaves(true)")
    pg.wait_for_function("made[0].state === 'suspended'")
    was = pg.evaluate("Player.position()")
    pg.evaluate(f"(c => {{ {lie} }})(made[0])")
    pg.evaluate("leaves(false)")
    pg.get_by_role("button", name="Tap to go on playing").wait_for()
    pg.locator("#thread").click(position={"x": 100, "y": 20})  # not on a key
    pg.wait_for_function(f"made.length === 2 && Player.playing && Player.position() > {was + 0.3}")
    assert pg.evaluate("Player.position()") - was < 5  # from the same place
    pg.locator("#again").wait_for(state="hidden")

    pg.evaluate("leaves(true)")  # and once more, by the Play key
    pg.wait_for_function("made[1].state === 'suspended'")
    pg.evaluate("made[1].lie = {state: 'interrupted', dead: true}; leaves(false)")
    pg.get_by_role("button", name="Tap to go on playing").wait_for()
    pg.get_by_role("button", name="Play", exact=True).click()
    pg.wait_for_function("made.length === 3 && made[2].state === 'running' && Player.playing")
    assert pg.evaluate("made.slice(0, 2).every(c => { c.lie = {}; return c.state === 'closed'; })")  # one at a time


def test_a_clock_that_stands_still_is_no_sound(app: Any, browser: Any) -> None:
    pg = on_an_iphone(app, browser)
    pg.wait_for_function("made[0].currentTime > 4.2")  # it was well at first
    pg.evaluate("made[0].lie = {state: 'running', at: made[0].currentTime, dead: true}")
    pg.get_by_role("button", name="Tap to go on playing").click()
    pg.wait_for_function("made.length === 2 && Player.playing && made[1].currentTime > 0.3")


def test_a_sound_that_the_phone_cut_is_asked_for_again(app: Any, browser: Any) -> None:
    pg = browser.new_context(viewport=PHONES[0], user_agent=IPHONE).new_page()
    cut = list[str]()

    def once(route: Any) -> None:
        cut.append(route.request.url)
        route.abort() if len(cut) == 1 else route.continue_()

    pg.route("**/sound/*.flac*", once)
    pg.goto(app.url + PAGE)
    pg.locator(".play:enabled").wait_for()
    assert len(cut) > 1


# ---- the whole song, in a tab beside the chat ----------------------------------------------------------------------------


def test_the_whole_song_is_told_and_only_when_it_changed(app: Any) -> None:
    assert raw(app, "GET", f"{PAGE}/whole?song={SONG.replace(' ', '%20')}", {})[0] == 401
    path = f"/whole?song={SONG.replace(' ', '%20')}"
    got = ask(app, path)
    assert [t["name"] for t in got["tracks"]][:4] == ["Kick", "Hats", "Clap", "Pad"] and "private folder" not in str(
        got
    )
    assert ask(app, f"{path}&had={got['rev']}") == {"same": True}
    project = runs.find(SONG)
    edits.change(project, "Hats.on=false")
    project.save()
    again = ask(app, f"{path}&had={got['rev']}")
    assert again["rev"] != got["rev"] and again["tracks"][1]["hush"] == "it is muted"
    mark = next(iter(got["clips"].values()))["file"]
    drawn = ask(app, f"/outline/{mark}.json")
    assert max(drawn["peaks"]) > 90 and drawn["seconds"] == pytest.approx(1.0)
    assert ask(app, "/outline/nothing.json", code=404) and raw(app, "GET", f"{PAGE}/sound/{mark}.flac", page_of(app))[0] == 404  # fmt: skip


def test_the_song_is_a_tab_beside_the_chat(app: Any, browser: Any) -> None:
    pg = browser.new_context(viewport=PHONES[0]).new_page()
    wrong = list[str]()
    pg.on("pageerror", lambda e: wrong.append(str(e)))
    pg.goto(app.url + PAGE)
    pg.locator(".play:enabled").wait_for()
    pg.get_by_role("button", name="Play", exact=True).click()
    pg.wait_for_function("Player.playing")
    box = pg.get_by_label("What should change?")
    box.fill("hats 6 dB down in b")

    pg.get_by_role("tab", name="Song").click()
    row = lambda name: pg.locator("#tlrows .trk", has_text=name)  # noqa: E731
    row("Kick").wait_for()
    assert pg.locator("#tlrows .trk").count() == 4  # a bus has no clips of its own
    pg.locator("#tlrows .cc path").first.wait_for()  # what plays is drawn
    assert pg.evaluate("Player.playing") and not box.is_visible()  # the sound went on
    pg.wait_for_function("Player.position() > 0.5")
    assert pg.locator("#tlhead").is_visible()
    small = "all => all.filter(b => b.offsetParent && (b.offsetHeight < 44 || b.offsetWidth < 44)).map(b => b.outerHTML)"  # fmt: skip
    assert pg.locator("button").evaluate_all(small) == []
    assert pg.evaluate("document.documentElement.scrollWidth <= innerWidth")

    pg.get_by_role("button", name="Stop", exact=True).click()
    pg.wait_for_function("!Player.playing")
    area = row("Hats").locator(".tr").bounding_box()  # the hats rest in bars 9 to 12 of 24
    pg.mouse.click(area["x"] + area["width"] * 9.5 / 24, area["y"] + area["height"] / 2)
    pg.wait_for_function(
        "Math.abs(Player.position() - 9.5) < 0.3"
    )  # a bar is a second. It goes there, and stays silent
    assert not pg.evaluate("Player.playing")
    row("Pad").locator(".rg").first.click()
    assert "Pad" in pg.locator("#tlclip .cn").inner_text()
    pg.get_by_role("button", name="Back to the song").click()

    project = runs.find(SONG)  # an edit that this page knows nothing of
    edits.change(project, "Tops.on=false")
    project.save()
    pg.wait_for_function("document.querySelectorAll('#tlrows .trk.muted').length === 2")
    row("Clap").locator(".rg").first.click()
    assert "silent: Tops is muted" in pg.locator("#tlclip .cn").inner_text()

    pg.get_by_role("tab", name="Chat").click()
    assert box.input_value() == "hats 6 dB down in b" and box.is_visible()
    assert wrong == []


def test_the_song_tab_follows_an_edit_its_undo_and_a_version(app: Any, browser: Any) -> None:
    pg = browser.new_context(viewport=PHONES[0]).new_page()
    pg.goto(app.url + PAGE)
    pg.locator(".play:enabled").wait_for()
    seen = "([name, muted]) => [...document.querySelectorAll('#tlrows .trk')].some(t => t.innerText.includes(name) && t.classList.contains('muted') === muted)"  # fmt: skip
    chat_, song = pg.get_by_role("tab", name="Chat"), pg.get_by_role("tab", name="Song")
    app.page.talk(SONG).save("before")
    box = pg.get_by_label("What should change?")
    box.fill("mute the pad")
    box.press("Enter")
    pg.locator(".key[data-key=after]").wait_for()
    after = called(pg, "after")
    pg.get_by_text(f"{after} is in the song").wait_for()
    song.click()
    pg.wait_for_function(seen, arg=["Pad", True])
    chat_.click()
    pg.get_by_role("button", name="Undo", exact=True).click()
    pg.get_by_text("Before is in the song").wait_for()
    song.click()
    pg.wait_for_function(seen, arg=["Pad", False])
    chat_.click()
    pg.locator(".key[data-key=after]").click()
    pg.get_by_role("button", name=f"Use {after}").click()
    pg.get_by_text(f"{after} is in the song").wait_for()
    song.click()
    pg.wait_for_function(seen, arg=["Pad", True])
    pg.get_by_role("button", name="Versions").click()
    pg.get_by_role("button", name="Open before").click()
    pg.wait_for_function(seen, arg=["Pad", False])  # the Song tab stays open, and shows the version


@pytest.mark.parametrize("count", [30, 56])
def test_a_song_of_many_tracks_can_be_read_on_a_phone(app: Any, browser: Any, count: int) -> None:
    project = runs.find(SONG)
    kick = project.track("Kick")
    project.data["tracks"] += [
        {**kick, "id": 100 + n, "name": f"mon {n}", "clips": kick["clips"][n % 20 :], "on": n % 3 > 0}
        for n in range(count - 4)
    ]
    project.save()
    pg = browser.new_context(viewport=PHONES[0]).new_page()
    pg.goto(app.url + PAGE)
    pg.get_by_role("tab", name="Song").click()
    pg.locator("#tlrows .trk").first.wait_for()
    assert pg.locator("#tlrows .trk").count() == count  # also a track that is called as the monitors in Live are
    # The names can be read. (The tracks are drawn anew as the pictures of their clips come in.)
    pg.wait_for_function("(e => e && parseFloat(getComputedStyle(e).fontSize) >= 10 && e.offsetHeight >= 12)(document.querySelector('#tlrows .trk .ln'))")  # fmt: skip
