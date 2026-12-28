"""`zpkt app check-moves`: Moves from end to end, with the sound in the loop.

The check is a person at a phone: the real page in WebKit (through Playwright), tapping the keys of Moves on the
Song tab. After every move three things are asked, each by numbers:

    the page    it settled: not busy, no Sync key, no error said
    Live        its clips from the piece's first bar on are the clips the page's tree wants (file, place, length, warp)
    the sound   while "Hear it" plays the piece round, one round of the app's stream (a plain client) and one round of
                what the page's player hands the audio output are each compared with the piece as it should sound

"As it should sound" is made here from the files: every clip's loudness over time, laid where the tree puts it and
stretched as the tree stretches it, summed over one round of the loop. A round that was heard is the same curve
shifted by an unknown delay and changed by Main's chain, so the two are compared as shapes (decibels, floored, the
best shift round the loop): `match`. A piece too even to have a shape is only asked to sound.

The moves, in order: open, seed (the tray's shortest sound), hear, after (the next shortest), layer (the first again,
on top), repeat, half, stretch, deal (This or that, kind Time, A is heard), keep, undo, pause (the stream is silent),
copy ("+": the piece again in a new version, changed there), zero (the empty piece: Live has none of it), back (the
first version as it was left), reset (the bin asks, then deletes both versions), close (the loop is as it was). A
version of the person's that was open is left as it was: the check starts from zero and goes back to it. Short sounds keep a round under ten seconds.
The page's own dice are seeded, so the same moves are dealt every time.

The piece starts where Moves starts a new one: the first bar 101, 201, ... past every clip, so no clip of the set is
touched, and the check ends with Start over. Whatever happens, clips from that bar on are deleted and the transport
is put back. It takes the transport for about two minutes and plays where the Mac's sound goes.

Nothing is asked of a model. It talks to the running app as the `zpkt` command does (zpkt.app.client).
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import json
import math
import os
import sys
import time
import urllib.error
from collections.abc import Callable, Sequence
from typing import Any

from zpkt.app.audiocheck import SILENT_DB, WEB, LiveVia, NoBrowser, Stage, read_stream
from zpkt.app.client import AppClient
from zpkt.app.listen import CHANNELS, FRAME

STAGES = (
    "open", "seed", "hear", "after", "layer", "repeat", "half", "stretch", "deal", "keep", "undo", "pause", "copy",
    "zero", "back", "reset", "close",
)  # fmt: skip
HOP_S = 0.05  # the loudness curve's step
FLOOR_DB = -40.0  # under the round's loudest step, a step is "quiet", however quiet
R_MIN = 0.6  # a round and the piece agree in shape from here up (the same piece reads 0.8 to 1, another under 0.4)
EVEN_DB = 1.5  # a piece whose curve varies less than this has no shape to compare
SOUND_DB = -50.0  # a round's RMS over this is sound
NEAR = 0.02  # beats: Live's clip is where the tree wants it
WAIT_MS = 120000  # a move on a real Live is a dozen calls of a second or two
SEED = 20261204  # of the page's dice
DICE = (
    "(() => { let a = %d; Math.random = () => { a = (a + 0x6D2B79F5) | 0; let t = Math.imul(a ^ (a >>> 15), 1 | a);"
    " t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t; return ((t ^ (t >>> 14)) >>> 0) / 4294967296; }; })()"
)
SHOWN = "(zpktMoves.state.aud !== null && zpktMoves.state.deal ? zpktMoves.state.deal[zpktMoves.state.aud].st : zpktMoves.state.st)"
IDLE = "zpktMoves.state.open && !zpktMoves.state.busy && !document.querySelector('#moves.busy')"


# ---- the sound as it should be, and how alike two rounds are -----------------------------------------------------------
def mono(pcm: bytes) -> Any:
    """s16le stereo as one channel of floats (-1 to 1)."""
    import numpy as np

    data = np.frombuffer(pcm[: len(pcm) - len(pcm) % FRAME], dtype="<i2").astype(np.float64) / 32768.0
    return data.reshape(-1, CHANNELS).mean(axis=1)


def power(samples: Any, n: int) -> Any:
    """The mean power of `samples` in `n` equal steps (an empty step is 0)."""
    import numpy as np

    out = np.zeros(n)
    if len(samples) == 0:
        return out
    edges = np.linspace(0, len(samples), n + 1).astype(int)
    sums = np.concatenate([[0.0], np.cumsum(np.asarray(samples, dtype=np.float64) ** 2)])
    width = np.diff(edges)
    got = sums[edges[1:]] - sums[edges[:-1]]
    np.divide(got, width, out=out, where=width > 0)
    return out


def read_file(path: str) -> tuple[Any, int]:
    """A sound file as one channel of floats, and its rate."""
    import soundfile as sf

    data, rate = sf.read(path, dtype="float64", always_2d=True)
    return data.mean(axis=1), int(rate)


def should_sound(
    clips: Sequence[dict[str, Any]],
    origin: float,
    total: float,
    tempo: float,
    n: int,
    read: Callable[[str], tuple[Any, int]] = read_file,
) -> Any:
    """The piece's loudness (RMS, not decibels) over one round of `total` beats from beat `origin`, in `n` steps.
    A clip is the page's own word for it (moves.js `wanted`): `file` from its start for `out` seconds, laid at beat
    `start` over `warp` beats when it is stretched, else over `len` beats. A clip past the round's end comes round."""
    import numpy as np

    out = np.zeros(n)
    for c in clips:
        samples, rate = read(str(c["file"]))
        frames = max(1, round(float(c["out"]) * rate))
        src = np.zeros(frames)
        src[: min(frames, len(samples))] = samples[:frames]
        beats = float(c["warp"] or c["len"])
        k = max(1, round(beats / total * n))
        first = round((float(c["start"]) - origin) / total * n)
        for j, p in enumerate(power(src, k)):
            out[(first + j) % n] += p
    return np.sqrt(out)


def shape(curve: Any) -> Any:
    """A loudness curve as decibels under its own top, floored at FLOOR_DB; None for silence."""
    import numpy as np

    top = float(np.max(curve)) if len(curve) else 0.0
    if top <= 1e-7:
        return None
    return 20 * np.log10(np.maximum(np.asarray(curve) / top, 10 ** (FLOOR_DB / 20)))


def match(heard: Any, should: Any) -> dict[str, Any]:
    """How alike a round that was heard and the round as it should be are, as shapes: {"r" (1 is the same; None when
    the piece is too even to tell, or either is silent), "shift" (steps the heard round is late), "even"}."""
    import numpy as np

    a, b = shape(heard), shape(should)
    if a is None or b is None:
        return {"r": None, "shift": 0, "even": False}
    if float(b.std()) < EVEN_DB:
        return {"r": None, "shift": 0, "even": True}
    if float(a.std()) < 1e-9:
        return {"r": 0.0, "shift": 0, "even": False}
    a, b = a - a.mean(), b - b.mean()
    xc = np.fft.irfft(np.fft.rfft(a) * np.conj(np.fft.rfft(b)), n=len(a)) / (len(a) * a.std() * b.std())
    k = int(xc.argmax())
    return {"r": round(float(xc[k]), 3), "shift": k, "even": False}


def rms_db(samples: Any) -> float:
    import numpy as np

    v = float(np.sqrt(np.mean(np.asarray(samples) ** 2))) if len(samples) else 0.0
    return round(20 * math.log10(v), 1) if v > 1e-6 else -120.0


def judge(samples: Any, should: Any) -> tuple[str | None, dict[str, Any]]:
    """One round that was heard against the piece: (what is wrong or None, the numbers)."""
    level = rms_db(samples)
    m = {**match(power(samples, len(should)) ** 0.5, should), "rms_db": level}
    if level < SOUND_DB:
        return f"silence ({level:g} dBFS)", m
    if m["r"] is not None and m["r"] < R_MIN:
        return f"it sounds ({level:g} dBFS) but not as the piece should (alike {m['r']:g}, wanted {R_MIN:g})", m
    return None, m


def said(m: dict[str, Any]) -> str:
    alike = "too even to compare" if m["r"] is None else f"alike {m['r']:g}"
    return f"{m['rms_db']:g} dBFS, {alike}"


# ---- the page ------------------------------------------------------------------------------------------------------------
class Page:
    """Moves on the Song tab in headless WebKit, at a phone's size, with seeded dice."""

    def __init__(self, web: str) -> None:
        from playwright.sync_api import sync_playwright

        self._pw = sync_playwright().start()
        try:
            self._browser = self._pw.webkit.launch()
        except Exception as exc:
            self._pw.stop()
            raise NoBrowser(str(exc).splitlines()[0][:200]) from exc
        self.errors: list[str] = []
        try:
            self.page = self._browser.new_page(viewport={"width": 375, "height": 812})
            self.page.on("pageerror", lambda e: self.errors.append(str(e)))
            self.page.add_init_script(DICE % SEED)
            self.page.goto(web + "/app/#song")
        except Exception:
            self.close()
            raise

    def js(self, code: str, arg: Any = None) -> Any:
        return self.page.evaluate(code, arg)

    def tap(self, selector: str) -> None:
        self.page.locator(selector).first.click(timeout=15000)

    def until(self, js: str, timeout: int = WAIT_MS) -> None:
        self.page.wait_for_function(js, timeout=timeout)

    def open(self) -> None:
        self.page.wait_for_selector('#songnew [data-cg="open"]', timeout=20000)
        self.tap('#songnew [data-cg="open"]')
        self.page.wait_for_selector('#collage [data-mv="open"]', timeout=30000)
        self.tap('#collage [data-mv="open"]')
        self.until("window.zpktMoves && " + IDLE + " && window.zpktCollage.state.data", 30000)

    def settled(self, then: str = "true") -> str | None:
        """Wait for the move to be in Live (`then`: what the page's state is after it). What is wrong, or None."""
        try:
            self.until(f"({then}) && {IDLE}")
        except Exception as exc:
            return f"the page did not settle: {self.toast() or str(exc).splitlines()[0][:160]}"
        if self.js("zpktMoves.state.dirty"):
            return f"the page shows Sync: {self.toast() or 'Live did not take the move'}"
        if self.errors:
            return f"the page threw: {self.errors[0][:200]}"
        return None

    def toast(self) -> str:
        return str(self.js("(document.querySelector('#toast.on') || {}).textContent || ''"))

    def pick(self, sound: str) -> None:
        """A sound in the sheet, by its id: "Three others" until it is offered."""
        key = f'#mv-sheet [data-mv="pick"][data-id="{sound}"]'
        for _ in range(12):
            if self.page.locator(key).count():
                return self.tap(key)
            self.tap('#mv-sheet [data-mv="others"]')
        raise RuntimeError(f"the sheet never offered the sound {sound}")

    def focus(self, node: int) -> None:
        self.tap(f'#mv-strip [data-mv="focus"][data-id="{node}"]')
        self.until(f"zpktMoves.state.st.focus === {node}", 5000)

    def time(self, kind: str) -> bool:
        """Time, then one of its keys; False when the key is off for the sound in focus."""
        self.tap('.mv-compass [data-k="time"]')
        key = self.page.locator(f'#mv-sheet [data-mv="time"][data-k="{kind}"]')
        if key.is_disabled():
            self.tap('#mv-sheet [data-mv="unsheet"]')
            return False
        key.click()
        return True

    def listen(self) -> None:
        if self.js("zpktListen.state") not in ("on", "connecting"):
            self.tap("#listen button")
        self.until("zpktListen.state === 'on' && zpktListen.stats.bytes > 20000", 15000)

    def heard(self, seconds: float) -> tuple[int, bytes]:
        got = self.js("s => zpktListen.captureS16(s)", seconds)
        return int(got["rate"]), base64.b64decode(got["pcm"])

    def close(self) -> None:
        with contextlib.suppress(Exception):
            if getattr(self, "_browser", None) is not None:
                self._browser.close()
        with contextlib.suppress(Exception):
            self._pw.stop()


# ---- Live ----------------------------------------------------------------------------------------------------------------
def collage(client: AppClient) -> dict[str, Any]:
    status, body = client.submit("collage.read", {})
    if status != 200 or not body.get("ok"):
        raise RuntimeError(f"the collage could not be read: {body.get('error') or status}")
    return body


def held_clips(found: dict[str, Any], origin: float) -> list[tuple[str, float, float, bool]]:
    """Live's clips from beat `origin` on, as the tree names them: (the sound's file, start, length, warped)."""
    return sorted(
        (str((c.get("edit") or {}).get("source") or c["file"]), float(c["start"]), float(c["end"] - c["start"]), bool(c["warping"]))
        for lane in found["lanes"]
        for c in lane["clips"]
        if c["start"] >= origin - 1e-3
    )  # fmt: skip


def differs(want: Sequence[dict[str, Any]], have: Sequence[tuple[str, float, float, bool]]) -> str | None:
    """What Live holds against what the tree wants; None when they are the same clips."""
    left = list(have)
    for w in want:
        hit = next(
            (
                h
                for h in left
                if h[0] == w["file"]
                and abs(h[1] - w["start"]) < NEAR
                and abs(h[2] - w["len"]) < NEAR
                and h[3] == bool(w["warp"])
            ),
            None,
        )
        if hit is None:
            return (
                f"Live has no clip of {w['name']} at beat {w['start']:g}, {w['len']:g} beats"
                f"{', warped' if w['warp'] else ''} (it has {len(have)} of the piece's {len(want)})"
            )
        left.remove(hit)
    if left:
        return f"Live has {len(left)} clip(s) the piece does not want, the first at beat {left[0][1]:g}"
    return None


def check(
    web: str = WEB,
    client: AppClient | None = None,
    audio: bool = True,
    say: Callable[[Stage], None] = lambda s: None,
) -> list[Stage]:
    """Run the moves in order; `say` hears each stage as it ends. After the first failure the rest are skipped and
    Live is cleaned up. Without `audio`, only the page and Live's clips are asked (no transport is expected to run)."""
    from zpkt.ableton_live import probe

    client = client or AppClient()
    out: dict[str, Stage] = {n: Stage(n) for n in STAGES}
    broke = False

    def done(stage: Stage) -> Stage:
        nonlocal broke
        broke = broke or stage.state == "failed"
        say(stage)
        return stage

    via = LiveVia(client)
    held: probe.Held | None = None
    page: Page | None = None
    origin: float | None = None
    tempo, per = 120.0, 4.0
    before = 0
    was_on = 0
    made: list[int] = []  # the versions the check made and has not taken away
    restored = False  # the version open before the check is in Live again

    def state() -> tuple[list[dict[str, Any]], dict[str, Any]]:
        assert page is not None
        want = page.js(f"zpktMoves.wanted({SHOWN})")
        return want, collage(client)

    def verify(stage: Stage, then: str, what: str, sound: bool = True) -> bool:
        """The page settled, Live holds the tree's clips, and (when the piece plays) it sounds as it should."""
        assert page is not None and origin is not None
        wrong = page.settled(then)
        if wrong:
            done(stage.fail(wrong))
            return False
        want, found = state()
        wrong = differs(want, held_clips(found, origin))
        if wrong:
            done(stage.fail(wrong, want=want))
            return False
        found_words = f"{what}: {len(want)} clip{'s' if len(want) != 1 else ''} in Live"
        if not (audio and sound):
            done(stage.ok(found_words, clips=len(want)))
            return True
        now = probe.hold(via)
        total, start = now["loop_length"], now["loop_start"]
        if not now["playing"] or not now["loop"] or abs(start - origin) > NEAR:
            done(
                stage.fail(
                    f"{found_words}, but Live does not play the piece round (playing {now['playing']}, loop "
                    f"{'on' if now['loop'] else 'off'} from beat {start:g}, the piece is at {origin:g})",
                    transport=dict(now),
                )
            )
            return False
        seconds = total * 60 / tempo
        n = max(8, round(seconds / HOP_S))
        should = should_sound(want, origin, total, tempo, n)
        time.sleep(0.6)  # the edit's own gap is past
        _, pcm = read_stream(web, seconds)
        s_wrong, s = judge(mono(pcm), should)
        _, p_pcm = page.heard(seconds)
        p_wrong, p = judge(mono(p_pcm), should)
        nums = {"stream": s, "page": p, "round_s": round(seconds, 2), "beats": total, "clips": len(want)}
        if s_wrong:
            done(stage.fail(f"{found_words}; the stream: {s_wrong}", **nums))
        elif p_wrong:
            done(stage.fail(f"{found_words}; the stream is right ({said(s)}) but the page's player: {p_wrong}", **nums))
        elif abs(s["rms_db"] - p["rms_db"]) > 1.5:
            done(
                stage.fail(f"the page plays {p['rms_db']:g} dBFS over a round; the stream had {s['rms_db']:g}", **nums)
            )
        else:
            done(stage.ok(f"{found_words}; a round of {seconds:.1f} s: stream {said(s)}; page {said(p)}", **nums))
        return not (s_wrong or p_wrong) and stage.state == "ok"

    try:
        # ---- open
        s = out["open"]
        first = collage(client)
        tempo, per = float(first["tempo"]), float(first["beats_per_bar"])
        if not first.get("has_collage"):
            done(s.fail("the set has no Collage group"))
            return [*out.values()]
        _, tray = client.submit("collage.tray", {})
        sounds = sorted((x for x in tray.get("sounds", []) if x.get("seconds")), key=lambda x: float(x["seconds"]))
        if len(sounds) < 2:
            done(s.fail(f"the tray has {len(sounds)} sound(s) with a length; the check wants two"))
            return [*out.values()]
        a, b = sounds[0], sounds[1]
        ends = [c["end"] / per for lane in first["lanes"] for c in lane["clips"]]
        _, slots = client.submit("moves.read", {})
        was_on, was_slots = int(slots.get("on") or 0), [int(n) for n in slots.get("slots") or []]
        # the versions there already lie from their own bar on; with none, the piece starts past every clip
        bar = slots.get("origin") or max(101, math.ceil((max([0.0, *ends]) + 1) / 100) * 100 + 1)
        origin = (bar - 1) * per
        held = probe.hold(via)
        try:
            page = Page(web)
            page.open()
        except ImportError:
            done(s.skip("Playwright is not installed (uv sync --all-extras)"))
            return [*out.values()]
        except NoBrowser as exc:
            done(s.skip(f"WebKit did not start (playwright install webkit): {exc}"))
            return [*out.values()]
        if page.js("zpktMoves.state.on") != was_on:
            done(s.fail(f"the page is on version {page.js('zpktMoves.state.on')}; the app says {was_on}"))
            return [*out.values()]
        if was_on:  # a version of the person's is in Live: the check starts from zero, and goes back to it at the end
            page.tap('.mv-slots [data-mv="slot"][data-k="0"]')
            wrong = page.settled("zpktMoves.state.on === 0")
            if wrong or held_clips(collage(client), origin):
                done(s.fail(wrong or "zero left clips of the version that was open in Live"))
                return [*out.values()]
        if page.js("!!zpktMoves.state.st.root"):
            done(s.fail("zero has a piece: Moves did not start empty"))
            return [*out.values()]
        offered = page.page.locator(".mv-seed .key").count()
        done(s.ok(f"Moves is open with {offered} sounds to start from; the piece will start at beat {origin:g}"))

        # ---- seed: the shortest sound
        s = out["seed"]
        page.tap(f'.mv-seed [data-mv="seed"][data-id="{a["id"]}"]')
        if not verify(s, "zpktMoves.state.st.root", f"{a['name']} placed", sound=False):
            return [*out.values()]
        got_origin = (float(page.js("zpktMoves.state.st.origin")) - 1) * per
        if abs(got_origin - origin) > NEAR:
            done(s.fail(f"the piece starts at beat {got_origin:g}; past every clip is beat {origin:g}"))
            return [*out.values()]
        seed_id = int(page.js("zpktMoves.state.st.root.id"))
        mine = int(page.js("zpktMoves.state.on"))
        if mine == 0 or mine in was_slots:
            done(s.fail(f"the first sound went into version {mine}: zero must open a new one"))
            return [*out.values()]
        made.append(mine)

        # ---- hear it
        s = out["hear"]
        if audio:
            page.listen()
        page.tap("#mv-hear")
        try:
            page.until("zpktMoves.state.heard" + (" && zpkt.S.state.playing" if audio else ""), 20000)
        except Exception:
            done(s.fail(f"Hear it did not start Live: {page.toast() or 'the page never showed it playing'}"))
            return [*out.values()]
        now = probe.hold(via)
        if not (origin - NEAR <= now["pos"] < now["loop_start"] + now["loop_length"]) or not now["playing"]:
            done(
                s.fail(
                    f"Hear it started Live at beat {now['pos']:g}, not in the piece (beat {origin:g} on; "
                    f"playing {now['playing']})",
                    transport=dict(now),
                )
            )
            return [*out.values()]
        if audio:
            time.sleep(1.0)
            lanes = [
                lane["index"]
                for lane in collage(client)["lanes"]
                if any(c["start"] >= origin - 1e-3 for c in lane["clips"])
            ]
            seen = probe.listen(via, lanes, seconds=2.0)
            lane_db = max(probe.db(max(t["left"], t["right"])) for t in seen["tracks"])
            if lane_db <= -60:
                done(
                    s.fail(
                        f"Live plays but the sound's lane shows nothing on its meter ({lane_db:g} dBFS)",
                        meters=dict(seen),
                    )
                )
                return [*out.values()]
        if not verify(s, "zpktMoves.state.heard", "Live plays the piece round"):
            return [*out.values()]

        # ---- after: the next shortest
        page.tap('.mv-compass [data-k="after"]')
        page.pick(str(b["id"]))
        if not verify(out["after"], "zpktMoves.state.st.n === 2", f"{b['name']} after it"):
            return [*out.values()]
        b_id = int(page.js("zpktMoves.state.st.focus"))

        # ---- layer: the first sound again, on top of the second
        page.tap('.mv-compass [data-k="layer"]')
        page.pick(str(a["id"]))
        if not verify(out["layer"], "zpktMoves.state.st.n === 3", f"{a['name']} on top of {b['name']}"):
            return [*out.values()]

        # ---- time moves: repeat the layer, cut the second to its first half, stretch the first
        moves = 3
        for name, node, kind, what in (
            ("repeat", None, "repeat", f"{a['name']} twice"),
            ("half", b_id, "half", f"the first half of {b['name']}"),
            ("stretch", seed_id, "stretch", f"{a['name']} at half speed"),
        ):
            if node is not None:
                page.focus(node)
            if not page.time(kind):
                done(out[name].skip("the key is off for this sound (too short)"))
                continue
            moves += 1
            if not verify(out[name], f"zpktMoves.state.st.n === {moves}", what):
                return [*out.values()]

        # ---- this or that: a Time move is dealt and heard, kept, and undone
        s = out["deal"]
        page.tap('.mv-head [data-mv="tab"][data-k="duel"]')
        page.tap('.mv-kinds [data-mv="kind"][data-k="time"]')
        page.until("zpktMoves.state.deal && zpktMoves.state.kind === 'time'", 5000)
        if not page.js("zpktMoves.state.deal.length"):
            for n in ("deal", "keep", "undo"):
                done(out[n].skip("no Time move is left to deal"))
        else:
            text = str(page.js("zpktMoves.state.deal[0].text"))
            page.tap('[data-mv="aud"][data-i="0"]')
            if not verify(s, "zpktMoves.state.aud === 0 && zpktMoves.state.heard", f'A is heard ("{text}")'):
                return [*out.values()]
            page.tap('[data-mv="keepdeal"][data-i="0"]')
            if not verify(
                out["keep"], f"zpktMoves.state.st.n === {moves + 1} && zpktMoves.state.aud === null", "A is the piece"
            ):
                return [*out.values()]
            page.tap('.mv-foot [data-mv="undo"]')
            if not verify(out["undo"], f"zpktMoves.state.st.n === {moves}", "the piece as before A"):
                return [*out.values()]

        # ---- pause: Live stops and the stream is silent
        s = out["pause"]
        page.tap("#mv-hear")
        if not audio:
            wrong = page.settled("!zpktMoves.state.heard")
            done(s.fail(wrong) if wrong else s.ok("the Hear key is off"))
        else:
            try:
                page.until("!zpkt.S.state.playing", 20000)
            except Exception:
                done(s.fail("the Hear key did not stop Live"))
                return [*out.values()]
            time.sleep(2.0)
            _, pcm = read_stream(web, 1.0)
            level = rms_db(mono(pcm))
            if level > SILENT_DB:
                done(s.fail(f"Live is stopped but the stream is not silent ({level:g} dBFS)"))
                return [*out.values()]
            done(s.ok(f"Live stopped; the stream is silent ({level:g} dBFS)"))
        if broke:
            return [*out.values()]

        # ---- copy: "+" is the piece again in a new version; Live's clips stay
        s = out["copy"]
        page.tap('.mv-slots [data-mv="plus"]')
        wrong = page.settled(f"zpktMoves.state.on !== {mine} && zpktMoves.state.on !== 0")
        if wrong:
            done(s.fail(wrong))
            return [*out.values()]
        copy = int(page.js("zpktMoves.state.on"))
        made.append(copy)
        want_mine = page.js("JSON.stringify(zpktMoves.wanted(zpktMoves.state.st))")
        page.tap('.mv-head [data-mv="tab"][data-k="compass"]')
        page.focus(seed_id)
        changed = page.time("repeat")  # the copy goes its own way
        if not verify(s, "true", f"version {copy}, a copy" + (" with one more move" if changed else ""), sound=False):
            return [*out.values()]

        # ---- zero: the empty piece; Live has none of it
        s = out["zero"]
        page.tap('.mv-slots [data-mv="slot"][data-k="0"]')
        wrong = page.settled("zpktMoves.state.on === 0 && !zpktMoves.state.st.root")
        left = held_clips(collage(client), origin)
        if wrong or left:
            done(s.fail(wrong or f"zero left {len(left)} clip(s) in Live, the first at beat {left[0][1]:g}"))
            return [*out.values()]
        done(s.ok("zero: Live has none of the piece's clips"))

        # ---- back: the first version is as it was left, in the page and in Live
        s = out["back"]
        page.tap(f'.mv-slots [data-mv="slot"][data-k="{mine}"]')
        if not verify(s, f"zpktMoves.state.on === {mine} && !!zpktMoves.state.st.root", f"version {mine}", sound=False):
            return [*out.values()]
        if page.js("JSON.stringify(zpktMoves.wanted(zpktMoves.state.st))") != want_mine:
            done(s.fail(f"version {mine} is not the piece it was before the copy was changed"))
            return [*out.values()]
        _, kept = client.submit("moves.read", {})
        if kept.get("on") != mine or sorted(kept.get("slots") or []) != sorted([*was_slots, *made]):
            done(s.fail(f"the app keeps versions {kept.get('slots')}, on {kept.get('on')}; the page has {mine}"))
            return [*out.values()]

        # ---- the bin: asks first, then the version is gone and zero is what is left
        s = out["reset"]
        for slot in (mine, copy):
            if page.js("zpktMoves.state.on") != slot:
                page.tap(f'.mv-slots [data-mv="slot"][data-k="{slot}"]')
                wrong = page.settled(f"zpktMoves.state.on === {slot}")
                if wrong:
                    done(s.fail(wrong))
                    return [*out.values()]
            page.tap('.mv-foot [data-mv="reset"]')
            if page.js("zpktMoves.state.on") != slot or not page.js("zpktMoves.state.armed"):
                done(s.fail("one tap on the bin took the version away: it must ask first"))
                return [*out.values()]
            page.tap('.mv-foot [data-mv="reset"]')
            wrong = page.settled("zpktMoves.state.on === 0 && !zpktMoves.state.st.root")
            left = held_clips(collage(client), origin)
            if wrong or left:
                done(s.fail(wrong or f"the bin left {len(left)} clip(s) in Live, the first at beat {left[0][1]:g}"))
                return [*out.values()]
            made.remove(slot)
        if was_on:  # the version that was open before the check is in Live again
            page.tap(f'.mv-slots [data-mv="slot"][data-k="{was_on}"]')
            wrong = page.settled(f"zpktMoves.state.on === {was_on}")
            if wrong:
                done(s.fail(f"version {was_on}, open before the check, did not come back: {wrong}"))
                return [*out.values()]
            restored = True
        done(
            s.ok(
                "both versions deleted: Live has none of their clips"
                + (f"; version {was_on} is back" if was_on else "")
            )
        )

        # ---- close: the loop is as it was
        s = out["close"]
        page.tap('.mv-head [data-mv="close"]')
        page.until("!zpktMoves.shown()", 20000)
        time.sleep(1.5 if audio else 0.2)
        now = probe.hold(via)
        same = all(abs(now[k] - held[k]) < NEAR for k in ("loop_start", "loop_length")) and now["loop"] == held["loop"]
        if not same:
            done(
                s.fail(
                    f"the loop was beat {held['loop_start']:g} + {held['loop_length']:g} ({'on' if held['loop'] else 'off'}); "
                    f"after Moves it is {now['loop_start']:g} + {now['loop_length']:g} ({'on' if now['loop'] else 'off'})"
                )
            )
        else:
            done(s.ok(f"Moves closed; the loop is as it was (beat {now['loop_start']:g} + {now['loop_length']:g})"))
    except Exception as exc:
        first_open = next((x for x in out.values() if x.state == "skipped" and not x.said), out["close"])
        done(first_open.fail(f"the check broke off: {str(exc).splitlines()[0][:300]}"))
    finally:
        if page is not None:
            page.close()
        if origin is not None and held is not None:
            try:
                for slot in made:
                    client.submit("moves.drop", {"slot": slot, "forget": True})
                if not restored:
                    for lane in collage(client)["lanes"]:
                        for c in lane["clips"]:
                            if c["start"] >= origin - 1e-3:
                                before += 1
                                client.submit("collage.delete", {"track": lane["index"], "start": c["start"]})
                    if was_on:  # its clips are not in Live: the page shows Sync when Moves is opened next
                        client.submit("moves.go", {"slot": was_on})
                probe.put_back(via, held)
            except Exception as exc:
                done(Stage("put-back").fail(f"LIVE WAS NOT PUT BACK ({str(exc)[:200]}): look from beat {origin:g} on"))
            else:
                if before:
                    done(Stage("put-back").ok(f"{before} clip(s) the moves left were deleted; the transport is back"))
    for stage in out.values():
        if stage.state == "skipped" and not stage.said:
            stage.skip("an earlier stage failed" if broke else "not reached")
    return [*out.values()]


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="zpkt app check-moves",
        description="Make a small piece with Moves in a real browser, and check after every move that Live holds it "
        "and that the stream and the page play it. Takes the transport for about two minutes; ends with Start over.",
    )
    p.add_argument("--web", default=os.environ.get("ZPKT_WEB_URL", WEB), help=f"the app's pages (default {WEB})")
    p.add_argument("--no-audio", action="store_true", help="only the page and Live's clips: nothing is listened to")
    p.add_argument("--json", action="store_true", help="the stages as JSON")
    args = p.parse_args(list(sys.argv[1:] if argv is None else argv))
    mark = {"ok": "ok     ", "failed": "FAILED ", "skipped": "skipped"}

    def say(s: Stage) -> None:
        if not args.json:
            print(f"{mark[s.state]}  {s.name:<9} {s.said}", flush=True)

    try:
        stages = check(args.web.rstrip("/"), audio=not args.no_audio, say=say)
    except (urllib.error.URLError, RuntimeError) as exc:
        print(f"zpkt app check-moves: the app does not answer at {args.web}: {exc}", file=sys.stderr)
        return 2
    failed = [s for s in stages if s.state == "failed"]
    if args.json:
        print(json.dumps([s.__dict__ for s in stages], indent=1, default=str))
    elif failed:
        print(f"\nMoves breaks at: {failed[0].name}. {failed[0].said}")
    else:
        skipped = [s.name for s in stages if s.state == "skipped"]
        print("\nMoves works, and is heard." + (f" Not checked: {', '.join(skipped)}." if skipped else ""))
    return 1 if failed else 0
