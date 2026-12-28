"""`zpkt app check-line`: the timeline (/line/) in a real browser, with Live and the sound in the loop.

The page is driven in headless WebKit at a phone's size. Its actions go the way the agent's do (`zpktLine.script`:
`line.apply`, kept by the app and a History row, as the person's), so every stage but `agent` is the same each run,
and every row it makes is undone again: the song's timeline is as it was. Live plays what the page asks, and the sound is measured twice: the app's stream as a plain client reads
it, and what the page's player hands the audio output (zpkt.app.audiocheck, zpkt.app.listen.probe).

    page        /line/ loads: the song's lanes, the conversation, no scroll, no error
    labels      many marks and notes at once: kept by the app, no two names overlap, the caption and a pin show
    songs       the songs sheet: projects with their steps, songs, Save, New version, New song; Close saves and leaves the
                list (kept over a reload); Open brings the timeline back
    undo        the head's undo takes them away and redo brings them back (the app's History), then undo again
    lane        a measured lane (render.measure, detail "shape") is drawn, a cell per bar
    listen      the page's Listen button plays the app's test tone as sent (400 Hz, -8 dBFS)
    live-ready  Live answers; the sound to expect: the tone on a free collage lane, else the song where it has clips
    play        a `play` action: Live plays from that bar, the page's playhead moves
    stream      the app's stream carries it (the tone: 400 Hz, clean; the song: sound with no holes)
    heard       the page's player hands the output the same, at the stream's level for the tone
    stop        a `stop` action: Live stops and the stream goes silent
    agent       (--agent only) a real command to the agent: it answers in one short sentence and Live plays
    put-back    the tone clip goes, the transport is as it was

The Live stages play sound on the Mac for about twenty seconds. A model is asked only with --agent.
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

from zpkt.ableton_live.inlive.tracks import MONITOR_PREFIX
from zpkt.app import bounce_commands
from zpkt.app.audiocheck import WEB, LiveVia, NoBrowser, Stage, read_stream, words
from zpkt.app.client import AppClient
from zpkt.app.listen.probe import measure, tone_faults, write_wav

STAGES = (
    "page",
    "songs",
    "labels",
    "undo",
    "lane",
    "listen",
    "live-ready",
    "play",
    "stream",
    "heard",
    "stop",
    "agent",
    "put-back",
)
TONE_NAME = "zpkt line probe"
TONE_SECONDS = 30.0
SOUND_DB = -45.0  # the song's RMS over this is sound
SILENT_DB = -70.0
SETTLE_MS = 1500
AGENT_S = 240.0  # a real turn: reading the state and answering
AGENT_WORDS = 25  # the guide asks for 15; a caption over this is not brief
MARKS = [  # crowded on purpose: short spans close together, long names
    {"do": "mark", "bars": [1, 2], "label": "intro first pass"},  # bars every song has
    {"do": "mark", "bars": [2, 3], "label": "overlapping second"},
    {"do": "mark", "bars": [3, 4], "label": "third crowded one"},
    {"do": "mark", "bars": [5, 12], "label": "build"},
    {"do": "mark", "bars": [6, 7], "label": "inside the build"},
    {"do": "note", "bars": [9, 9], "label": "a long note name here"},
    {"do": "note", "bars": [10, 10], "label": "and the next one"},
    {"do": "note", "bars": [20, 20], "label": "far away"},
]


class Page:
    """/line/ in headless WebKit at a phone's size."""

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
            self.page.goto(web + "/line/")
        except Exception:
            self.close()
            raise

    def js(self, code: str, arg: Any = None) -> Any:
        return self.page.evaluate(code, arg)

    def until(self, js: str, timeout: float = 15000) -> None:
        self.page.wait_for_function(js, timeout=timeout)

    def script(self, cmd: str, actions: list[dict[str, Any]], say: str) -> dict[str, Any]:
        """The actions through line.apply as the person's; the reply's body (ok, state, page, entry)."""
        got: dict[str, Any] = self.js("async ([c, a, s]) => (await zpktLine.script(c, a, s)).body", [cmd, actions, say])
        return got

    def state(self) -> dict[str, Any]:
        got: dict[str, Any] = self.js(
            "({marks: zpktLine.marks, notes: zpktLine.notes, lanes: zpktLine.lanes.map(l => l.name)})"
        )
        return got

    def listen(self) -> None:
        if self.js("zpktListen.state") not in ("on", "connecting"):
            self.page.locator("#listen button").click()
        self.until("zpktListen.state === 'on' && zpktListen.stats.bytes > 20000")

    def heard(self, seconds: float) -> tuple[int, bytes, dict[str, Any]]:
        self.page.wait_for_timeout(SETTLE_MS)
        got = self.js("s => zpktListen.captureS16(s)", seconds)
        stats = self.js("({...zpktListen.stats, log: zpktListen.log.slice(-8)})")
        return int(got["rate"]), base64.b64decode(got["pcm"]), stats

    def close(self) -> None:
        with contextlib.suppress(Exception):
            if getattr(self, "_browser", None) is not None:
                self._browser.close()
        with contextlib.suppress(Exception):
            self._pw.stop()


OVERLAPS = """() => {
  const shown = [...document.querySelectorAll('.ruler .mk:not(.hide) span, .ruler .nt:not(.hide) span')]
    .map(e => ({t: e.textContent, r: e.getBoundingClientRect()})).filter(x => x.r.width > 0);
  const hit = [];
  for (let i = 0; i < shown.length; i++) for (let j = i + 1; j < shown.length; j++) {
    const a = shown[i].r, b = shown[j].r;
    if (a.left < b.right - 1 && b.left < a.right - 1 && a.top < b.bottom - 1 && b.top < a.bottom - 1) hit.push([shown[i].t, shown[j].t]);
  }
  return {shown: shown.length, hidden: document.querySelectorAll('.ruler .hide').length, hit};
}"""


def check(
    web: str = WEB,
    client: AppClient | None = None,
    live: bool = True,
    agent: bool = False,
    say: Callable[[Stage], None] = lambda s: None,
) -> list[Stage]:
    """Run the stages in order; `say` hears each as it ends."""
    from zpkt.ableton_live import collage, probe

    out: dict[str, Stage] = {n: Stage(n) for n in STAGES}

    def done(stage: Stage) -> Stage:
        say(stage)
        return stage

    def rest(why: str, *names: str) -> None:
        for n in names:
            if out[n].state == "skipped" and not out[n].said:
                done(out[n].skip(why))

    # ---- the page by itself
    try:
        page = Page(web)
    except ImportError:
        done(out["page"].skip("Playwright is not installed (uv sync --all-extras)"))
        rest("no browser", *STAGES[1:])
        return [*out.values()]
    except NoBrowser as exc:
        done(out["page"].skip(f"WebKit did not start: {exc}"))
        rest("no browser", *STAGES[1:])
        return [*out.values()]
    via = LiveVia(client or AppClient())
    held: probe.Held | None = None
    lane: dict[str, Any] | None = None
    at = 0.0
    placed = False
    try:
        s = out["page"]
        try:
            page.until("window.zpktLine && zpktLine.song && zpktLine.sid", 20000)
            got = page.js(
                "({rows: document.querySelectorAll('#tlrows .trk').length, set: document.querySelector('#lset').textContent,"
                " bars: zpktLine.song.bars, scroll: document.scrollingElement.scrollHeight - innerHeight,"
                " input: !!document.querySelector('#cmdin'), listen: !!document.querySelector('#listen')})"
            )
            if page.errors:
                done(s.fail(f"the page threw: {page.errors[0][:200]}", **got))
            elif got["scroll"] > 1:
                done(s.fail(f"the page scrolls by {got['scroll']} px at 375 x 812", **got))
            elif not got["rows"]:
                done(s.fail("no lanes: the song was not drawn", **got))
            else:
                done(s.ok(f"{got['set']}: {got['rows']} lanes, {got['bars']} bars, no scroll", **got))
        except Exception as exc:
            done(s.fail(f"the page did not open: {str(exc).splitlines()[0][:200]}"))
            rest("the page did not open", *STAGES[1:])
            return [*out.values()]

        s = out["songs"]
        try:
            page.page.locator("#lset").click()
            page.until(
                "!document.querySelector('#lsheet').hidden && document.querySelectorAll('#lsheet .steps .k').length > 0",
                8000,
            )
            sh = page.js(
                "({rows: document.querySelectorAll('#lsheet .row2').length, steps: document.querySelectorAll('#lsheet .steps .k').length,"
                " keys: [...document.querySelectorAll('#lsheet [data-s]')].map(b => b.dataset.s),"
                " scroll: document.querySelector('#lsheet .rows').scrollHeight - document.querySelector('#lsheet .rows').clientHeight})"
            )
            page.page.locator('#lsheet [data-s="hide"]').click()
            page.until("document.querySelector('#lsheet').hidden", 4000)
            # Close: saved, then the song list is the page; Open on the same song brings the timeline back
            page.page.locator("#lset").click()
            page.page.locator('#lsheet [data-s="shut"]').click()
            page.until(
                "document.querySelector('#lsheet.full') && !!document.querySelector('#lsheet [data-s=\"reopen\"]')",
                30000,
            )
            gone = page.js("getComputedStyle(document.querySelector('#cmd')).visibility === 'hidden'")
            page.page.reload()
            page.until("!!document.querySelector('#lsheet.full [data-s=\"reopen\"]')", 15000)
            page.page.locator('#lsheet [data-s="reopen"]').first.click()
            page.until("document.querySelector('#lsheet').hidden && !document.body.classList.contains('closed')", 4000)
            need = {"save", "saveas", "new", "shut", "hide"}
            if not need <= set(sh["keys"]):
                done(s.fail(f"the sheet lacks {sorted(need - set(sh['keys']))}", **sh))
            elif not gone:
                done(s.fail("closed, but the command line still shows", **sh))
            elif sh["scroll"] > 1:
                done(s.fail("the sheet's list scrolls", **sh))
            else:
                done(
                    s.ok(
                        f"{sh['rows']} rows, {sh['steps']} step keys; Save, New version, New song; Close saves and shows the list, also after a reload, Open brings it back",
                        **sh,
                    )
                )
        except Exception as exc:
            done(s.fail(f"the songs sheet did not open: {str(exc).splitlines()[0][:200]}"))

        s = out["labels"]
        was = page.state()
        did = page.script("check: crowd the ruler", MARKS, "Eight marks and notes, close together.")
        page.page.wait_for_timeout(300)
        lab = page.js(OVERLAPS)
        cap = page.js(
            "({shown: !!document.querySelector('#mqt').textContent, text: document.querySelector('#mqt').textContent,"
            " pins: document.querySelectorAll('.ruler .pn').length, marks: zpktLine.marks.length})"
        )
        if not did.get("ok") or not did.get("entry"):
            done(s.fail(f"line.apply did not keep them: {did}", **lab))
        elif lab["hit"]:
            done(s.fail(f"names overlap: {lab['hit'][:3]}", **lab, caption=cap))
        elif not cap["shown"] or "Eight marks" not in cap["text"] or cap["marks"] < 5:
            done(s.fail(f"the answer was not shown on the activity line: {cap}", **lab))
        else:
            done(
                s.ok(
                    f"{lab['shown']} names shown, {lab['hidden']} hidden, none overlap; answer on the activity line, pin",
                    **lab,
                )
            )

        s = out["undo"]
        try:
            full = page.state()
            page.page.locator("#lundo").click()
            page.until(
                f"zpktLine.marks.length === {len(was['marks'])} && zpktLine.notes.length === {len(was['notes'])}", 8000
            )
            page.until("!document.querySelector('#lredo').disabled", 8000)
            page.page.locator("#lredo").click()
            page.until(
                f"zpktLine.marks.length === {len(full['marks'])} && zpktLine.notes.length === {len(full['notes'])}",
                8000,
            )
            page.until("!document.querySelector('#lundo').disabled", 8000)
            page.page.locator("#lundo").click()
            page.until(
                f"zpktLine.marks.length === {len(was['marks'])} && zpktLine.notes.length === {len(was['notes'])}", 8000
            )
            if page.state() != was:
                done(s.fail("after undo the timeline is not as it was", was=was, now=page.state()))
            else:
                done(
                    s.ok(
                        f"undo took the {len(full['marks']) - len(was['marks'])} marks away, redo brought them back, undo again"
                    )
                )
        except Exception as exc:
            done(s.fail(f"undo and redo did not work: {str(exc).splitlines()[0][:200]}"))

        s = out["lane"]
        tempo = float(page.js("zpktLine.state.tempo || 120"))
        # in the bounce folder: render.measure reads files there (and in home), not in the app's cache
        wav = write_wav(bounce_commands.folder() / "zpkt-line-probe.wav", 44100, TONE_SECONDS)
        page.script(
            "check: a lane",
            [{"do": "lane", "name": "probe", "file": str(wav), "bpm": tempo, "at": 1}],
            "A lane of the tone.",
        )
        try:
            mine = "zpktLine.lanes.find(l => l.name === 'probe')"
            page.until(f"{mine} && ({mine}.shape || {mine}.error)", 60000)
            ln = page.js(
                f"(() => {{ const l = {mine}, row = [...document.querySelectorAll('.mz')].find(r => r.textContent.startsWith('probe'));"
                " return {error: l.error || '', bars: l.shape ? l.shape.bars.length : 0,"
                " cells: row ? row.querySelectorAll('.ce').length : 0}; })()"
            )
            want = math.ceil(TONE_SECONDS / (240.0 / tempo) - 0.5)
            if ln["error"]:
                done(s.fail(f"the lane could not be measured: {ln['error']}", **ln))
            elif abs(ln["bars"] - want) > 1 or not ln["cells"]:
                done(s.fail(f"the lane has {ln['bars']} bars and {ln['cells']} cells; the tone is {want} bars", **ln))
            else:
                done(s.ok(f"{ln['bars']} bars measured, {ln['cells']} cells drawn", **ln))
        except Exception as exc:
            done(s.fail(f"the lane never came: {str(exc).splitlines()[0][:200]}"))
        with contextlib.suppress(Exception):  # the lane's row goes again: the timeline is as it was
            page.page.locator("#lundo").click()
            page.until("!zpktLine.lanes.find(l => l.name === 'probe')", 8000)

        s = out["listen"]
        try:
            page.js("zpktListen.setTone(true)")
            page.listen()
            rate, pcm, stats = page.heard(1.5)
            m = measure(pcm, rate)
            faults = tone_faults(m) if stats.get("mode") == "pcm" else [f"the page plays {stats.get('mode')}, not PCM"]
            line = f"{words(m)} at {rate} Hz; buffer {stats.get('ms', 0):.0f} ms"
            done(s.fail("; ".join(faults), stats=stats, **m) if faults else s.ok(line, stats=stats, **m))
        except Exception as exc:
            done(s.fail(f"Listen did not play the tone: {str(exc).splitlines()[0][:200]}"))
        with contextlib.suppress(Exception):
            page.js("zpktListen.setTone(false)")

        # ---- Live in the loop
        if not live:
            rest("not asked for", "live-ready", "play", "stream", "heard", "stop", "agent", "put-back")
            return [*out.values()]
        s = out["live-ready"]
        try:
            info = via.run(
                "_last = 0.0\n_first = None\n"
                "for _t in song.tracks:\n"
                f"    if _t.is_foldable or _t.name.startswith({MONITOR_PREFIX!r}):\n"
                "        continue\n"
                "    for _c in _t.arrangement_clips:\n"
                "        _last = max(_last, float(_c.end_time))\n"
                "        _first = float(_c.start_time) if _first is None else min(_first, float(_c.start_time))\n"
                "result = {'tempo': float(song.tempo), 'length': _last, 'first': _first or 0.0}"
            )
            held = probe.hold(via)
            at = max(2400.0, math.ceil((info["length"] + 64) / 400) * 400.0)
            beats = TONE_SECONDS * info["tempo"] / 60
            lane = probe.free_lane(via, at, beats)
            if lane is not None:
                added = collage.add(via, lane["index"], wav, at, beats, TONE_NAME)
                placed = "clip" in added
                if not placed:
                    raise RuntimeError(f"the tone could not be placed: {added}")
                page.until(
                    f"zpktLine.song && zpktLine.song.bars * zpktLine.per() > {at}", 20000
                )  # the page saw the clip
                done(s.ok(f"the tone is on {lane['name']} at bar {at / 4 + 1:g}", lane=lane, at=at))
            else:
                at = info["first"] + 32 * 4 if info["length"] > info["first"] + 40 * 4 else info["first"]
                done(s.ok(f"no free collage lane: the song itself is heard from bar {at / 4 + 1:g}", at=at))
        except Exception as exc:
            done(s.fail(f"Live could not be asked through the app: {str(exc)[:300]}"))
            rest("Live is not ready", "play", "stream", "heard", "stop", "agent")
            return [*out.values()]
        bar = at / float(page.js("zpktLine.per()")) + 1
        tone_mode = placed

        def sounds(m: dict[str, Any]) -> list[str]:
            if tone_mode:
                return tone_faults(m, level=False)
            faults = [] if m["rms_db"] > SOUND_DB else [f"too quiet for the song ({m['rms_db']:g} dBFS RMS)"]
            return faults + ([f"{m['holes']} holes"] if m["holes"] else [])

        s = out["play"]
        page.script("check: play", [{"do": "play", "bars": [bar, bar]}], f"Playing from bar {bar:g}.")
        try:
            page.until("zpktLine.state.playing === true", 8000)
            p0 = float(page.js("zpktLine.state.pos"))
            page.page.wait_for_timeout(1200)
            p1 = float(page.js("zpktLine.state.pos"))
            if not at - 1 <= p0 <= at + 16:
                done(s.fail(f"Live plays from beat {p0:g}, not {at:g}", p0=p0, p1=p1))
            elif p1 <= p0:
                done(s.fail("the page's playhead does not move", p0=p0, p1=p1))
            else:
                done(s.ok(f"Live plays from beat {p0:g}; the playhead moved {p1 - p0:.1f} beats", p0=p0, p1=p1))
        except Exception as exc:
            done(s.fail(f"Live did not play: {str(exc).splitlines()[0][:200]}"))

        s = out["stream"]
        live_m: dict[str, Any] | None = None
        try:
            rate, pcm = read_stream(web, 2.0)
            live_m = measure(pcm, rate)
            faults = sounds(live_m)
            line = f"{words(live_m)} at {rate} Hz"
            done(s.fail("; ".join(faults), **live_m) if faults else s.ok(line, **live_m))
        except (OSError, IndexError, ValueError) as exc:
            done(s.fail(f"the stream could not be read: {exc}"))

        s = out["heard"]
        try:
            rate, pcm, stats = page.heard(1.5)
            m = measure(pcm, rate)
            faults = sounds(m)
            if tone_mode and live_m and not faults and abs(m["rms_db"] - live_m["rms_db"]) > 0.5:
                faults.append(f"the page plays {m['rms_db']:g} dBFS RMS; the stream had {live_m['rms_db']:g}")
            line = f"{words(m)} at {rate} Hz; buffer {stats.get('ms', 0):.0f} ms, {stats.get('under')} dry"
            done(s.fail("; ".join(faults), stats=stats, **m) if faults else s.ok(line, stats=stats, **m))
        except Exception as exc:
            done(s.fail(f"the page did not play Live: {str(exc).splitlines()[0][:200]}"))

        s = out["stop"]
        page.script("check: stop", [{"do": "stop"}], "Stopped.")
        try:
            page.until("zpktLine.state.playing === false", 8000)
            time.sleep(1.5)
            rate, pcm = read_stream(web, 1.0)
            m = measure(pcm, rate)
            if m["rms_db"] > SILENT_DB:
                done(s.fail(f"Live stopped but the stream is not silent: {words(m)}", **m))
            else:
                done(s.ok(f"Live stopped; the stream is silent ({m['peak_db']:g} dBFS peak)", **m))
        except Exception as exc:
            done(s.fail(f"Live did not stop: {str(exc).splitlines()[0][:200]}"))

        s = out["agent"]
        if not agent:
            done(s.skip("not asked for (--agent asks the model once)"))
        else:
            try:
                n = int(page.js("zpktLine.pins.length"))
                page.page.locator("#cmdin").fill(f"Play from bar {bar:g}. Do not mark anything.")
                page.page.locator("#cmdgo").click()
                page.until(f"zpktLine.pins.length > {n} && !zpktLine.running", AGENT_S * 1000)
                pin = page.js("zpktLine.pins[zpktLine.pins.length - 1]")
                # the page seeks, then plays: Live's seek can take a second or two after the turn has ended
                with contextlib.suppress(Exception):
                    page.until("zpktLine.state.playing", 8000)
                playing = bool(page.js("zpktLine.state.playing"))
                page.page.wait_for_timeout(1500)
                rate, pcm, _ = page.heard(1.5)
                m = measure(pcm, rate)
                faults = sounds(m)
                count = len(str(pin.get("say", "")).split())
                if count > AGENT_WORDS or "```" in pin.get("say", ""):
                    done(s.fail(f"the answer is not brief ({count} words): {pin.get('say', '')[:200]}", pin=pin))
                elif not playing:
                    done(s.fail(f"the agent answered but Live is not playing: {pin.get('say', '')}", pin=pin))
                elif faults:
                    done(s.fail(f"Live plays but the page hears: {'; '.join(faults)}", pin=pin, **m))
                else:
                    done(s.ok(f'"{pin["say"]}" ({count} words); the page hears {words(m)}', pin=pin, **m))
            except Exception as exc:
                done(s.fail(f"the agent's turn did not end in play: {str(exc).splitlines()[0][:200]}"))
            with contextlib.suppress(Exception):
                page.script("check: stop", [{"do": "stop"}], "Stopped.")
    finally:
        s = out["put-back"]
        try:
            if held is not None:
                probe.put_back(via, held)
            if placed and lane is not None:
                collage.delete(via, lane["index"], at)
            if held is not None:
                done(
                    s.ok(
                        "the tone clip is gone and the transport is as it was"
                        if placed
                        else "the transport is as it was"
                    )
                )
        except Exception as exc:
            done(s.fail(f"LIVE WAS NOT PUT BACK ({str(exc)[:200]}): '{TONE_NAME}' may be at beat {at:g}"))
        page.close()
    return [*out.values()]


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="zpkt app check-line",
        description="Check the timeline (/line/) in a real browser with Live and the sound in the loop. "
        "The Live stages play sound on the Mac for about twenty seconds and put Live back as it was.",
    )
    p.add_argument("--web", default=os.environ.get("ZPKT_WEB_URL", WEB), help=f"the app's pages (default {WEB})")
    p.add_argument("--no-live", action="store_true", help="the page and the app's tone only: nothing is asked of Live")
    p.add_argument("--agent", action="store_true", help="also send one real command to the agent (asks a model)")
    p.add_argument("--json", action="store_true", help="the stages as JSON")
    args = p.parse_args(list(sys.argv[1:] if argv is None else argv))
    mark = {"ok": "ok     ", "failed": "FAILED ", "skipped": "skipped"}

    def say(s: Stage) -> None:
        if not args.json:
            print(f"{mark[s.state]}  {s.name:<11} {s.said}", flush=True)

    try:
        stages = check(args.web.rstrip("/"), live=not args.no_live, agent=args.agent, say=say)
    except urllib.error.URLError as exc:
        print(f"zpkt app check-line: the app does not answer at {args.web}: {exc}", file=sys.stderr)
        return 2
    failed = [s for s in stages if s.state == "failed"]
    if args.json:
        print(json.dumps([s.__dict__ for s in stages], indent=1, default=str))
    elif failed:
        print(f"\nThe timeline breaks at: {failed[0].name}. {failed[0].said}")
    else:
        skipped = [s.name for s in stages if s.state == "skipped"]
        print(
            "\nThe timeline works with Live and the sound."
            + (f" Not checked: {', '.join(skipped)}." if skipped else "")
        )
    return 1 if failed else 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
