"""`zpkt app check-audio`: is sound getting from Live to the page? Each stage of the way is asked on its own.

The chain is Live, its Main, the capture, the app's stream, the page's player. A check plays a known sound at one
end of a stretch and measures at the other. The known sound is the test tone (400 Hz, its peak 8 dB under full scale;
zpkt.app.listen.probe), from two places: the app's own stream (`?tone=1`, no Live in it), and a file on a free
collage lane in Live. So a failure names its stretch:

    tone            the measurement itself: it finds the tone in the tone, and refuses silence and another tone
    stream-tone     the app serves the tone, and a plain client reads it back as sent
    browser-tone    the page's player (WebKit, through Playwright) hands the audio output the tone as sent
    live-ready      Live answers through the app, the listen device is on Main, a collage lane is free
    live-meter      with the tone on that lane, Live plays, and the lane's meter and Main's show it (numbers)
    live-screen     Live's window shows it: Main's meter is lit with the tone and dark without (zpkt.ableton_live.screenmeter)
    stream-live     the app's stream carries Live's tone: 400 Hz, clean, no holes (its level is Main's chain's)
    browser-live    the page's player hands the audio output the same, at the stream's level
    silence         with Live stopped again, the stream is silent
    log             the app's audio log saw the capture and its level (/app/listen/log)

The stages with the app's tone test the checks themselves: when they pass, a failure further on is Live's side or the
capture's, not the measuring. The Live stages take the transport for about fifteen seconds, play the tone where the Mac's
sound goes, and put everything back: the clip is deleted, and the playhead, the loop and playing are as they were.
Nothing is asked of a model, and nothing here reads the screen but `live-screen`.

It talks to the running app as the `zpkt` command does (zpkt.app.client): code in Live goes through `live.run`.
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
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from zpkt.app import client as client_mod
from zpkt.app.client import AppClient
from zpkt.app.listen import FRAME
from zpkt.app.listen.probe import TONE_DBFS, measure, tone, tone_faults, write_wav
from zpkt.ableton_live.transport import McpResult, Transport

WEB = "http://127.0.0.1:8985"
TONE_NAME = "zpkt probe tone"
TONE_SECONDS = (
    30.0  # the loop's wrap jumps the tone's phase (an impure tone to a check), so the Live stages fit in one pass
)
TRACK_WITHIN_DB = 1.5  # Live's meter is only that good near its top (zpkt.ableton_live.probe.METER_DB)
SILENT_DB = -70.0
SETTLE_MS = 1500  # after a stream starts, the page's player drops a little sound once to get to its usual delay
STAGES = (
    "tone", "stream-tone", "browser-tone", "live-ready", "live-meter", "live-screen", "stream-live", "browser-live",
    "silence", "log",
)  # fmt: skip


@dataclass
class Stage:
    name: str
    state: str = "skipped"  # ok | failed | skipped
    said: str = ""  # one line: what was found, or why not
    found: dict[str, Any] = field(default_factory=dict)

    def ok(self, said: str, **found: Any) -> Stage:
        self.state, self.said, self.found = "ok", said, found
        return self

    def fail(self, said: str, **found: Any) -> Stage:
        self.state, self.said, self.found = "failed", said, found
        return self

    def skip(self, said: str) -> Stage:
        self.state, self.said = "skipped", said
        return self


class LiveVia(Transport):
    """Code in Live through the running app (`live.run`), as the transport zpkt.ableton_live's functions take."""

    def __init__(self, client: AppClient) -> None:
        self.client = client

    def execute(self, code: str) -> McpResult:
        status, reply = self.client.run(code)
        inner = reply.get("reply") or {}
        if status != 200 or not inner:
            return McpResult("error", error=str(reply.get("error") or f"the app answered {status}"))
        return McpResult(
            "ok" if inner.get("status") == "ok" and not inner.get("error") else "error",
            result=inner.get("result"),
            error=inner.get("error"),
            warning=inner.get("warning"),
            elapsed=inner.get("elapsed"),
            traceback=inner.get("traceback"),
        )


def words(m: dict[str, Any]) -> str:
    if m["rms_db"] <= -90:
        return "silence"
    return f"{m['hz']:g} Hz, peak {m['peak_db']:g} dBFS, RMS {m['rms_db']:g}, {m['pure']:.1%} pure, {m['holes']} holes"


def read_stream(web: str, seconds: float, tone_on: bool = False, skip: float = 0.4) -> tuple[int, bytes]:
    """`seconds` of the app's PCM stream as a plain client reads it, after `skip` seconds: (rate, s16le stereo)."""
    url = f"{web}/app/listen/stream.pcm" + ("?tone=1" if tone_on else "")
    return client_mod.read_pcm(url, seconds, skip, FRAME)


class NoBrowser(RuntimeError):
    """WebKit could not be started on this machine."""


class Browser:
    """The check page in headless WebKit, listening. `heard` is what its player hands the audio output."""

    def __init__(self, web: str) -> None:
        from playwright.sync_api import sync_playwright

        self._pw = sync_playwright().start()
        try:
            self._browser = self._pw.webkit.launch()
        except Exception as exc:
            self._pw.stop()
            raise NoBrowser(str(exc).splitlines()[0][:200]) from exc
        try:
            self.page = self._browser.new_page(viewport={"width": 375, "height": 812})
            self.page.goto(web + "/app/listen/check")
            self.page.wait_for_function("window.zpktListen && zpktListen.state !== 'connecting'", timeout=10000)
        except Exception:
            self.close()
            raise

    def tone(self, on: bool) -> None:
        if bool(self.page.evaluate("zpktListen.tone")) != on:
            self.page.locator("#tone").click()

    def listen(self) -> None:
        if self.page.evaluate("zpktListen.state") not in ("on", "connecting"):  # a tap while connecting stops it
            self.page.locator("#listen button").click()
        self.page.wait_for_function("zpktListen.state === 'on' && zpktListen.stats.bytes > 20000", timeout=10000)

    def heard(self, seconds: float) -> tuple[int, bytes, dict[str, Any]]:
        self.page.wait_for_timeout(SETTLE_MS)  # the player's buffer has what plays now, and has trimmed its start
        got = self.page.evaluate("s => zpktListen.captureS16(s)", seconds)
        stats = self.page.evaluate("({...zpktListen.stats, log: zpktListen.log.slice(-8)})")
        return int(got["rate"]), base64.b64decode(got["pcm"]), stats

    def close(self) -> None:
        with contextlib.suppress(Exception):
            if getattr(self, "_browser", None) is not None:
                self._browser.close()
        with contextlib.suppress(Exception):
            self._pw.stop()


def check(
    web: str = WEB,
    client: AppClient | None = None,
    live: bool = True,
    browser: bool = True,
    screen: bool = True,
    say: Callable[[Stage], None] = lambda s: None,
    tone_file: Path | None = None,
) -> list[Stage]:
    """Run the stages in order; `say` hears each as it ends. Stages that cannot run are skipped with the reason."""
    out: dict[str, Stage] = {n: Stage(n) for n in STAGES}

    def done(stage: Stage) -> Stage:
        say(stage)
        return stage

    # ---- the measurement itself
    s = out["tone"]
    own = measure(tone(48000, 1.0), 48000)
    wrong = tone_faults(measure(tone(48000, 1.0, hz=440.0), 48000))
    quiet = tone_faults(measure(bytes(48000 * FRAME), 48000))
    if tone_faults(own) or not wrong or quiet != ["silence"]:
        done(s.fail(f"the measurement is wrong: the tone reads as {words(own)}", own=own, wrong=wrong, quiet=quiet))
    else:
        done(s.ok(f"{words(own)}; another tone and silence are refused", own=own))

    # ---- the app's own tone: through the stream, then through the page
    s = out["stream-tone"]
    try:
        rate, pcm = read_stream(web, 2.0, tone_on=True)
        m = measure(pcm, rate)
        faults = tone_faults(m)
        done(s.fail("; ".join(faults), rate=rate, **m) if faults else s.ok(f"{words(m)} at {rate} Hz", rate=rate, **m))
    except (OSError, IndexError, ValueError) as exc:
        done(s.fail(f"the app's stream could not be read at {web}: {exc}"))
    page: Browser | None = None
    s = out["browser-tone"]
    if not browser:
        done(s.skip("not asked for"))
    else:
        try:
            page = Browser(web)
            page.tone(True)
            page.listen()
            rate, pcm, stats = page.heard(1.5)
            m = measure(pcm, rate)
            faults = tone_faults(m) if stats.get("mode") == "pcm" else [f"the page plays {stats.get('mode')}, not PCM"]
            said = f"{words(m)} at {rate} Hz; buffer {stats.get('ms', 0):.0f} ms, {stats.get('under')} dry"
            done(s.fail("; ".join(faults), stats=stats, **m) if faults else s.ok(said, stats=stats, **m))
        except ImportError:
            done(s.skip("Playwright is not installed (uv sync --all-extras)"))
        except NoBrowser as exc:
            done(s.skip(f"WebKit did not start (playwright install webkit): {exc}"))
        except Exception as exc:
            done(s.fail(f"the page did not play the tone: {str(exc)[:300]}"))

    # ---- Live
    from zpkt.ableton_live import collage, probe, screenmeter

    via = LiveVia(client or AppClient())
    lane: dict[str, Any] | None = None
    held: probe.Held | None = None
    at = 0.0
    s = out["live-ready"]
    if not live:
        done(s.skip("not asked for"))
    else:
        try:
            now = probe.meters(via)
            # far past the last clip. Not past song_length: Live keeps that where the last probe was.
            info = via.run(
                "_last = 0.0\n"
                "for _t in song.tracks:\n"
                "    if _t.is_foldable:\n"
                "        continue\n"
                "    for _c in _t.arrangement_clips:\n"
                "        _last = max(_last, float(_c.end_time))\n"
                "result = {'tempo': float(song.tempo), 'length': _last}"
            )
            at = max(2400.0, math.ceil((info["length"] + 64) / 400) * 400.0)
            beats = TONE_SECONDS * info["tempo"] / 60
            lane = probe.free_lane(via, at, beats)
            device = "zpkt listen" in now["main_devices"]
            if lane is None:
                done(s.fail("no collage lane is free and unmuted for the tone", **now))
            else:
                held = probe.hold(via)
                note = "" if device else "; no 'zpkt listen' device on Main, so the stream is the screen capture"
                done(s.ok(f"Live answers; tone goes on {lane['name']} at beat {at:g}{note}", device=device, lane=lane))
        except Exception as exc:
            lane = None
            done(s.fail(f"Live could not be asked through the app: {str(exc)[:300]}"))

    sound_shot = None
    live_m: dict[str, Any] | None = None
    if lane is not None and held is not None:
        wav = write_wav(tone_file or _tone_file(), 44100, TONE_SECONDS)
        placed = False
        try:
            did = collage.add(via, lane["index"], wav, at, beats, TONE_NAME)
            if "clip" not in did:
                done(out["live-meter"].fail(f"the tone could not be placed: {did}"))
            else:
                placed = True
                probe.loop_play(
                    via, at, math.floor(beats)
                )  # on the rig Live stops at once when started with the loop off
                time.sleep(0.8)
                s = out["live-meter"]
                got = probe.listen(via, [lane["index"]], seconds=1.5)
                track, main = (max(probe.db(x["left"]), probe.db(x["right"])) for x in (got["tracks"][0], got["main"]))
                found = {"track_db": track, "main_db": main, "playing": got["playing"], "raw": got}
                if not got["playing"]:
                    done(s.fail("Live did not play (no audio device, or the transport is held)", **found))
                elif abs(track - TONE_DBFS) > TRACK_WITHIN_DB:
                    done(s.fail(f"the lane's meter reads {track:g} dBFS, not {TONE_DBFS:g}", **found))
                elif main <= -60:
                    done(s.fail(f"the lane sounds ({track:g} dBFS) but Main's meter does not ({main:g})", **found))
                else:
                    done(s.ok(f"lane {track:g} dBFS, Main {main:g} dBFS (after its fader)", **found))
                if screen:
                    try:
                        sound_shot = screenmeter.snapshot()
                    except screenmeter.ScreenError as exc:
                        done(out["live-screen"].skip(str(exc)))
                s = out["stream-live"]
                try:
                    rate, pcm = read_stream(web, 2.0)
                    live_m = measure(pcm, rate)
                    faults = tone_faults(live_m, level=False)
                    said = f"{words(live_m)} at {rate} Hz"
                    done(s.fail("; ".join(faults), rate=rate, **live_m) if faults else s.ok(said, rate=rate, **live_m))
                except (OSError, IndexError, ValueError) as exc:
                    done(s.fail(f"the stream could not be read: {exc}"))
                s = out["browser-live"]
                if page is None:
                    done(s.skip("no browser" if browser else "not asked for"))
                else:
                    try:
                        page.tone(False)
                        page.listen()
                        rate, pcm, stats = page.heard(1.5)
                        m = measure(pcm, rate)
                        faults = tone_faults(m, level=False)
                        if live_m and not faults and abs(m["rms_db"] - live_m["rms_db"]) > 0.5:
                            faults.append(
                                f"the page plays {m['rms_db']:g} dBFS RMS; the stream had {live_m['rms_db']:g}"
                            )
                        said = f"{words(m)} at {rate} Hz; buffer {stats.get('ms', 0):.0f} ms, {stats.get('under')} dry"
                        done(s.fail("; ".join(faults), stats=stats, **m) if faults else s.ok(said, stats=stats, **m))
                    except Exception as exc:
                        done(s.fail(f"the page did not play Live: {str(exc)[:300]}"))
        except Exception as exc:
            first = next(
                (out[n] for n in ("live-meter", "stream-live") if out[n].state == "skipped"), out["live-meter"]
            )
            done(first.fail(f"Live's side broke off: {str(exc)[:300]}"))
        finally:
            try:
                probe.put_back(via, held)
                if placed:
                    collage.delete(via, lane["index"], at)
            except Exception as exc:
                done(
                    Stage("put-back").fail(
                        f"LIVE WAS NOT PUT BACK ({str(exc)[:200]}): the clip '{TONE_NAME}' may be on {lane['name']} at beat {at:g}"
                    )
                )

        # ---- and without the tone
        time.sleep(2.0)
        s = out["live-screen"]
        if screen and sound_shot is not None:
            try:
                lit = screenmeter.lit(sound_shot, screenmeter.snapshot())
                main = lit["main"]
                if main is None:
                    done(s.fail("Live's window shows no lit track meter while the tone plays", **lit))
                else:
                    done(
                        s.ok(
                            f"Main's meter is lit ({main['fill']:.0%} of its height) with the tone, dark without; {len(lit['bars'])} bars lit",
                            **lit,
                        )
                    )
            except screenmeter.ScreenError as exc:
                done(s.fail(str(exc)))
        elif s.state == "skipped" and not s.said:
            done(s.skip("not asked for" if not screen else "no picture was taken"))
        s = out["silence"]
        try:
            rate, pcm = read_stream(web, 1.0)
            m = measure(pcm, rate)
            was = "" if not held["playing"] else " (Live plays on, as before the check)"
            if held["playing"]:
                done(s.skip(f"Live was playing before the check and plays again: {words(m)}"))
            elif m["rms_db"] > SILENT_DB:
                done(s.fail(f"Live is stopped but the stream is not silent: {words(m)}", **m))
            else:
                done(s.ok(f"silent ({m['peak_db']:g} dBFS peak){was}", **m))
        except (OSError, IndexError, ValueError) as exc:
            done(s.fail(f"the stream could not be read: {exc}"))
    else:
        for n in ("live-meter", "live-screen", "stream-live", "browser-live", "silence"):
            done(out[n].skip("Live is not ready" if live else "not asked for"))
    if page is not None:
        page.close()

    s = out["log"]
    try:
        kept = client_mod.read_json(f"{web}/app/listen/log")
        events = [e["event"] for e in kept["events"]]
        loud = max((lv for _, lv in kept["levels"]), default=-120.0)
        if "tone started" not in events:
            done(s.fail("the log has no 'tone started'", events=events[-10:]))
        elif live and lane is not None and ("capture started" not in events or loud < -40):
            done(
                s.fail(
                    f"the log did not see Live's sound (captures: {events.count('capture started')}, loudest second {loud:g} dBFS)",
                    events=events[-10:],
                )
            )
        else:
            done(s.ok(f"{len(events)} events; loudest second of capture {loud:g} dBFS", events=events[-10:]))
    except (OSError, ValueError, KeyError) as exc:
        done(s.fail(f"the log could not be read: {exc}"))
    return [*out.values()]


def _tone_file() -> Path:
    from zpkt.app.listen.capture import cache_dir

    return cache_dir() / "tone-400hz-8dbfs.wav"


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="zpkt app check-audio",
        description="Check the sound's way from Live to the page, stage by stage, with a 400 Hz test tone. "
        "The Live stages play the tone on the Mac for about fifteen seconds and put Live back as it was.",
    )
    p.add_argument("--web", default=os.environ.get("ZPKT_WEB_URL", WEB), help=f"the app's pages (default {WEB})")
    p.add_argument("--no-live", action="store_true", help="only the app's own tone: nothing is asked of Live")
    p.add_argument("--no-browser", action="store_true", help="leave the page's player out")
    p.add_argument("--no-screen", action="store_true", help="do not photograph Live's window")
    p.add_argument("--json", action="store_true", help="the stages as JSON")
    args = p.parse_args(list(sys.argv[1:] if argv is None else argv))
    mark = {"ok": "ok     ", "failed": "FAILED ", "skipped": "skipped"}

    def say(s: Stage) -> None:
        if not args.json:
            print(f"{mark[s.state]}  {s.name:<13} {s.said}", flush=True)

    try:
        stages = check(
            args.web.rstrip("/"), live=not args.no_live, browser=not args.no_browser, screen=not args.no_screen, say=say
        )
    except urllib.error.URLError as exc:
        print(f"zpkt app check-audio: the app does not answer at {args.web}: {exc}", file=sys.stderr)
        return 2
    failed = [s for s in stages if s.state == "failed"]
    if args.json:
        print(json.dumps([s.__dict__ for s in stages], indent=1, default=str))
    elif failed:
        print(f"\nThe sound's way breaks at: {failed[0].name}. {failed[0].said}")
    else:
        skipped = [s.name for s in stages if s.state == "skipped"]
        print("\nSound gets from Live to the page." + (f" Not checked: {', '.join(skipped)}." if skipped else ""))
    return 1 if failed else 0
