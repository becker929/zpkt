#!/usr/bin/env python3
"""Container entrypoint for one space-time Xvfb QA instance against `zpkt pages`.

Runs inside Docker (`--network=none`):
  Xvfb :99 (430x932) + ffmpeg rolling 60s ring buffer + MockModelServer
  + real Rust `zpkt pages` + FaultProxy + real Chromium via CDP.

Verifies three oracles continuously:
  1. Hard faults: JS exceptions, console.error, non-injected HTTP 5xx, server crash.
  2. Liveness: UI never settles after an action within the liveness budget.
  3. Client-server divergence: DOM state disagrees with `zpkt` ground truth.

Dumps flight-recorder artifacts (video ring buffer, events.jsonl, replay.json,
screenshot, server/proxy/console logs) ONLY when an oracle trips (or --always-save).
"""

from __future__ import annotations

import argparse
import contextlib
import http.cookiejar
import json
import math
import os
import random
import shutil
import struct
import subprocess
import time
import urllib.request
import wave
from pathlib import Path
from typing import Any

from cdp import CDPClient
from mock_model import MockModelServer
from proxy import FaultProxy

ZPKT_PORT = 8985
PROXY_PORT = 8900
MODEL_PORT = 8910
CDP_PORT = 9222
SONG_NAME = "qa_song"
TRACK_SPECS = [
    ("Kick", 55.0, 0.45, "pulse"),
    ("Hats", 6400.0, 0.18, "noise"),
    ("Bass", 110.0, 0.30, "sine"),
    ("Chords", 261.63, 0.22, "chord"),
    ("Lead", 523.25, 0.20, "pluck"),
]


def write_wav(path: Path, freq: float, amp: float, kind: str, duration_s: float = 7.5, rate: int = 44100) -> None:
    """Generate a short stereo 16-bit PCM WAV clip (4 bars @ 128 BPM = 7.5 s)."""
    frames = int(duration_s * rate)
    rng = random.Random(int(freq * 100))
    buf = bytearray(frames * 4)
    beat_s = 60.0 / 128.0
    for i in range(frames):
        t = i / rate
        beat_pos = (t % beat_s) / beat_s
        if kind == "pulse":
            env = math.exp(-beat_pos * 12.0)
            s = math.sin(2.0 * math.pi * (freq + 90.0 * env) * t) * env
        elif kind == "noise":
            half_pos = (t % (beat_s / 2.0)) / (beat_s / 2.0)
            env = math.exp(-half_pos * 18.0) if half_pos > 0.45 else 0.0
            s = rng.uniform(-1.0, 1.0) * env
        elif kind == "chord":
            s = (
                math.sin(2.0 * math.pi * freq * t)
                + 0.7 * math.sin(2.0 * math.pi * freq * 1.25 * t)
                + 0.6 * math.sin(2.0 * math.pi * freq * 1.5 * t)
            ) / 2.3
        elif kind == "pluck":
            env = math.exp(-beat_pos * 5.0)
            s = math.sin(2.0 * math.pi * freq * t) * env
        else:
            s = math.sin(2.0 * math.pi * freq * t)
        val = max(-32767, min(32767, int(s * amp * 32767)))
        struct.pack_into("<hh", buf, i * 4, val, val)
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(buf)


def setup_environment(base: Path) -> tuple[dict[str, str], Path]:
    data_dir = base / "data"
    projects_dir = base / "projects"
    samples_dir = base / "samples"
    rig_file = base / "rig.toml"
    key_file = base / "key.txt"
    for d in (data_dir, projects_dir, samples_dir):
        d.mkdir(parents=True, exist_ok=True)
    key_file.write_text("sk-or-qa-dummy-local-stand-in\n", encoding="utf-8")
    rig_file.write_text(
        "\n".join(
            [
                f'data_dir = "{data_dir}"',
                f'projects_dir = "{projects_dir}"',
                "daw_chat = true",
                f'daw_chat_key = "{key_file}"',
                "",
            ]
        ),
        encoding="utf-8",
    )
    env = {
        **os.environ,
        "ZPKT_RIG_CONFIG": str(rig_file),
        "ZPKT_DATA_DIR": str(data_dir),
        "ZPKT_PROJECTS_DIR": str(projects_dir),
        "ZPKT_SETS_DIR": str(projects_dir),
        "ZPKT_DAW_KEEP": "off",
        "ZPKT_DAW_RUST": "on",
        "ZPKT_CHAT_STAND_IN": str(MODEL_PORT),
    }

    song_dir = projects_dir / SONG_NAME
    subprocess.run(
        ["zpkt", "daw", "new", SONG_NAME, "--tempo", "128", "--bars", "16", "--to", str(song_dir)], env=env, check=True
    )
    add_lines = [f"+track {name} audio" for name, _, _, _ in TRACK_SPECS]
    subprocess.run(["zpkt", "daw", "set", SONG_NAME, *add_lines], env=env, check=True)

    proj_path = song_dir / "project.json"
    if not proj_path.is_file():
        found = list(song_dir.rglob("project.json"))
        if not found:
            raise FileNotFoundError(f"No project.json created under {song_dir}")
        proj_path = found[0]
    proj = json.loads(proj_path.read_text(encoding="utf-8"))
    by_name = {t["name"]: t for t in proj.get("tracks", [])}
    for name, freq, amp, kind in TRACK_SPECS:
        wav_file = samples_dir / f"{name.lower()}.wav"
        write_wav(wav_file, freq, amp, kind, duration_s=7.5)
        trk = by_name[name]
        clips = []
        for bar_start in (0, 16, 32, 48):
            clips.append(
                {
                    "kind": "audio",
                    "name": f"{name} {bar_start // 4 + 1}",
                    "file": str(wav_file),
                    "start": float(bar_start),
                    "end": float(bar_start + 16),
                    "warped": False,
                    "mode": 0,
                    "from_s": 0.0,
                    "to_s": 7.5,
                    "gain": 1.0,
                    "pitch": 0.0,
                    "fade_in": 0.0,
                    "fade_out": 0.0,
                    "edge_in": True,
                    "edge_out": True,
                    "fades": True,
                    "loop": False,
                    "rel": 0.0,
                    "bpm": None,
                    "at_s": 0.0,
                    "free": False,
                    "stretchable": False,
                    "plain": True,
                }
            )
        trk["clips"] = clips
    proj_path.write_text(json.dumps(proj, indent=2), encoding="utf-8")
    return env, proj_path


class FlightRecorder:
    def __init__(self, work_dir: Path) -> None:
        self.dir = work_dir
        self.dir.mkdir(parents=True, exist_ok=True)
        self.events_path = self.dir / "events.jsonl"
        self.events: list[dict[str, Any]] = []
        self.t0 = time.monotonic()

    def log(self, kind: str, **fields: Any) -> None:
        entry = {"t": round(time.monotonic() - self.t0, 3), "kind": kind, **fields}
        self.events.append(entry)
        with self.events_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")


class Harness:
    def __init__(
        self,
        *,
        cdp: CDPClient,
        proxy: FaultProxy,
        mock_model: MockModelServer,
        zpkt_proc: subprocess.Popen[str],
        proj_path: Path,
        recorder: FlightRecorder,
        speed: float,
        seed: int,
    ) -> None:
        self.cdp = cdp
        self.proxy = proxy
        self.mock_model = mock_model
        self.zpkt_proc = zpkt_proc
        self.proj_path = proj_path
        self.rec = recorder
        self.speed = max(0.2, speed)
        self.rng = random.Random(seed)
        self.trips: list[dict[str, Any]] = []
        self.actions = 0
        self.faults_active = False
        self._truth_opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        # Prime the page session cookie from zpkt directly (bypassing fault proxy)
        with self._truth_opener.open(f"http://127.0.0.1:{ZPKT_PORT}/daw/chat", timeout=10) as r:
            r.read()

    def think(self, lo: float = 0.7, hi: float = 2.4) -> None:
        # Log-normal-like human pause scaled by speed profile
        raw = self.rng.lognormvariate(math.log((lo + hi) / 2.0), 0.35)
        wait = max(0.08, min(hi, max(lo, raw)) / self.speed)
        time.sleep(wait)

    def trip(self, oracle: str, detail: str, **extra: Any) -> None:
        entry = {"oracle": oracle, "detail": detail, "t": round(time.monotonic() - self.rec.t0, 3), **extra}
        self.trips.append(entry)
        self.rec.log("oracle_trip", **entry)

    def ground_truth(self) -> dict[str, Any]:
        with self._truth_opener.open(f"http://127.0.0.1:{ZPKT_PORT}/daw/chat/whole?song={SONG_NAME}", timeout=10) as r:
            whole = json.loads(r.read().decode("utf-8"))
        with self._truth_opener.open(
            f"http://127.0.0.1:{ZPKT_PORT}/daw/chat/versions?song={SONG_NAME}", timeout=10
        ) as r:
            versions = json.loads(r.read().decode("utf-8"))
        disk_proj = json.loads(self.proj_path.read_text(encoding="utf-8"))
        return {"whole": whole, "versions": versions, "disk": disk_proj}

    def dom_state(self) -> dict[str, Any]:
        js = """(() => {
            const $ = id => document.getElementById(id);
            const songSel = $('song');
            const toBtns = [...document.querySelectorAll('#to button.to')].map(b => ({
                to: b.dataset.to, disabled: b.disabled, thinks: b.classList.contains('thinks')
            }));
            const keys = [...document.querySelectorAll('.take:last-of-type .keys button.key')].map(b => ({
                key: b.dataset.key, pressed: b.getAttribute('aria-pressed'), disabled: b.disabled, failed: b.classList.contains('failed')
            }));
            const keepBtns = [...document.querySelectorAll('.take:last-of-type .keep button')].map(b => ({
                text: b.textContent.trim(), disabled: b.disabled
            }));
            const playBtn = document.querySelector('.take:last-of-type .play');
            const tlRows = document.querySelectorAll('#tlrows .trk, #tlrows .trks > div').length;
            const tlText = ($('tlrows')?.textContent || '').trim();
            return {
                song: songSel ? songSel.value : '',
                about: $('about')?.textContent?.trim() || '',
                works: !!document.body?.classList.contains('works'),
                tabChat: $('tab-chat')?.getAttribute('aria-selected') === 'true',
                tabWhole: $('tab-whole')?.getAttribute('aria-selected') === 'true',
                versionsOpen: !!$('versions')?.open,
                versionsCount: document.querySelectorAll('#vlist li').length,
                takesCount: document.querySelectorAll('#list .take').length,
                playDisabled: playBtn ? playBtn.disabled : true,
                playPressed: playBtn ? playBtn.getAttribute('aria-pressed') === 'true' : false,
                toBtns,
                keys,
                keepBtns,
                tlRows,
                tlHasTracks: tlText.length > 0,
                sendHidden: !!$('send')?.hidden,
                sendDisabled: !!$('send')?.disabled,
            };
        })()"""
        return self.cdp.evaluate(js) or {}

    def wait_settled(self, timeout_s: float = 25.0, label: str = "settle") -> bool:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            st = self.dom_state()
            if not st.get("works"):
                return True
            time.sleep(0.2)
        self.trip("liveness", f"UI stayed busy (body.works) past {timeout_s}s during {label}")
        return False

    def wait_ready(self, timeout_s: float = 25.0) -> bool:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            st = self.dom_state()
            if st.get("song") == SONG_NAME and st.get("takesCount", 0) >= 1 and not st.get("works"):
                return True
            time.sleep(0.2)
        self.trip("liveness", "Chat page did not finish initial load of qa_song")
        return False

    def check_oracles(self, check_divergence: bool = True) -> None:
        # 1. Hard faults
        if self.zpkt_proc.poll() is not None:
            self.trip("hard_fault", f"zpkt pages process exited with code {self.zpkt_proc.returncode}")
        if self.cdp.exceptions:
            for exc in self.cdp.exceptions:
                self.trip("hard_fault", f"Uncaught JS exception: {exc.get('description') or exc.get('text')}", raw=exc)
            self.cdp.exceptions.clear()
        if self.cdp.http_5xx:
            for err in self.cdp.http_5xx:
                self.trip("hard_fault", f"Server HTTP {err['status']} on {err['url']}", raw=err)
            self.cdp.http_5xx.clear()
        if self.cdp.console_errors:
            for ce in self.cdp.console_errors:
                txt = str(ce.get("text", ""))
                # Ignore expected network errors caused by deliberately injected 503/drop faults
                if self.faults_active and (
                    "503" in txt or "Failed to load resource" in txt or "Failed to fetch" in txt
                ):
                    continue
                self.trip("hard_fault", f"console.error: {txt}", raw=ce)
            self.cdp.console_errors.clear()

        # Memory check on zpkt process
        try:
            status_txt = Path(f"/proc/{self.zpkt_proc.pid}/status").read_text(encoding="utf-8")
            for line in status_txt.splitlines():
                if line.startswith("VmRSS:"):
                    rss_kb = int(line.split()[1])
                    if rss_kb > 450_000:
                        self.trip("hard_fault", f"zpkt RSS exceeded 450 MB ({rss_kb // 1024} MB)")
                    break
        except Exception:
            pass

        if not check_divergence or self.faults_active:
            return

        # 3. Client-server divergence
        try:
            truth = self.ground_truth()
            dom = self.dom_state()
        except Exception as exc:
            self.trip("hard_fault", f"Failed to read ground truth or DOM: {exc}")
            return

        if dom.get("song") and dom["song"] != SONG_NAME:
            self.trip("divergence", f"DOM song={dom['song']!r}, expected {SONG_NAME!r}")

        truth_tempo = truth["whole"].get("tempo")
        if truth_tempo and dom.get("about"):
            expected_about = f"{float(truth_tempo):g} bpm"
            if expected_about not in dom["about"]:
                self.trip("divergence", f"DOM tempo {dom['about']!r} != server {expected_about!r}")

        # Verify project.json on disk agrees with server's /whole track names
        disk_names = {t.get("name") for t in truth["disk"].get("tracks", [])}
        whole_tracks = truth["whole"].get("tracks", [])
        whole_names = {t.get("name") for t in whole_tracks}
        if whole_names != disk_names:
            self.trip(
                "divergence", f"/whole tracks ({sorted(whole_names)}) != project.json tracks ({sorted(disk_names)})"
            )

        if dom.get("tabWhole") and len(whole_tracks) > 0 and not dom.get("tlHasTracks"):
            self.trip("divergence", "Song tab active but #tlrows rendered no tracks")

        if dom.get("versionsOpen"):
            srv_vers = (
                truth["versions"] if isinstance(truth["versions"], list) else truth["versions"].get("versions", [])
            )
            if len(srv_vers) > 0 and dom.get("versionsCount") != len(srv_vers):
                self.trip(
                    "divergence", f"Versions modal shows {dom.get('versionsCount')} rows, server has {len(srv_vers)}"
                )

    def click(self, selector: str, label: str = "") -> bool:
        self.actions += 1
        self.rec.log("click", selector=selector, label=label)
        js = f"""(() => {{
            const el = document.querySelector({json.dumps(selector)});
            if (!el || el.disabled || el.hidden) return false;
            el.click();
            return true;
        }})()"""
        return bool(self.cdp.evaluate(js))

    def send_chat(self, text: str, double_click: bool = False) -> None:
        self.actions += 1
        self.rec.log("send_chat", text=text, double_click=double_click)
        js = f"""(() => {{
            const box = document.getElementById('in');
            if (!box) return 'missing';
            box.focus();
            box.value = {json.dumps(text)};
            box.dispatchEvent(new Event('input', {{ bubbles: true }}));
            const ds = document.querySelector('#to button.to[data-to="deepseek"]')
                || document.querySelector('#to button.to:not([disabled])')
                || document.getElementById('send');
            if (!ds || ds.disabled) return 'disabled';
            ds.click();
            if ({"true" if double_click else "false"}) ds.click();
            return ds.dataset?.to || 'send';
        }})()"""
        res = self.cdp.evaluate(js)
        self.rec.log("send_chat_result", target=res)

    def switch_tab(self, tab: str) -> None:
        sel = "#tab-whole" if tab == "song" else "#tab-chat"
        self.click(sel, label=f"tab:{tab}")

    def save_version(self, name: str) -> None:
        self.click("#shelf", label="open_versions")
        time.sleep(0.4 / self.speed)
        self.check_oracles(check_divergence=True)
        self.actions += 1
        self.rec.log("save_version", name=name)
        js = f"""(() => {{
            const inp = document.getElementById('vname');
            const btn = document.querySelector('#vsave button[type="submit"]');
            if (!inp || !btn || btn.disabled) return false;
            inp.value = {json.dumps(name)};
            btn.click();
            return true;
        }})()"""
        self.cdp.evaluate(js)
        time.sleep(0.6 / self.speed)
        self.check_oracles(check_divergence=True)
        self.click("#vclose", label="close_versions")

    def run_golden(self, deadline: float) -> None:
        steps = [
            (
                "check_song_tab",
                lambda: (
                    self.switch_tab("song"),
                    time.sleep(0.8 / self.speed),
                    self.check_oracles(),
                    self.switch_tab("chat"),
                ),
            ),
            (
                "play_toggle",
                lambda: (
                    self.click(".take:last-of-type .play", "play"),
                    time.sleep(0.4 / self.speed),
                    self.click(".take:last-of-type .play", "stop"),
                ),
            ),
            ("simple_edit", lambda: (self.send_chat("bass down 3 dB"), self.wait_settled(label="bass down 3 dB"))),
            (
                "ab_switch",
                lambda: (
                    self.click('.take:last-of-type .keys button.key[data-key="before"]', "before"),
                    time.sleep(0.3 / self.speed),
                    self.click(".take:last-of-type .keys button.key:last-of-type", "after"),
                ),
            ),
            (
                "multi_reading",
                lambda: (self.send_chat("make it punchier"), self.wait_settled(label="make it punchier")),
            ),
            (
                "pick_keep",
                lambda: (
                    self.click(".take:last-of-type .keep button:not([disabled])", "keep"),
                    self.wait_settled(label="keep"),
                ),
            ),
            ("deterministic_play", lambda: (self.send_chat("play bars 1 to 4"), self.wait_settled(label="play bars"))),
            ("deterministic_solo", lambda: (self.send_chat("solo Bass"), self.wait_settled(label="solo Bass"))),
            ("save_ver", lambda: self.save_version(f"golden-{int(time.time()) % 1000}")),
            ("cut_bars_ab", lambda: (self.send_chat("cut bars 9 to 12"), self.wait_settled(label="cut bars 9 to 12"))),
            (
                "pick_delete_time",
                lambda: (
                    self.click(".take:last-of-type .keep button:not([disabled])", "pick_cut"),
                    self.wait_settled(label="pick_cut"),
                ),
            ),
            (
                "verify_song_tab_after_cut",
                lambda: (
                    self.switch_tab("song"),
                    time.sleep(1.0 / self.speed),
                    self.check_oracles(),
                    self.switch_tab("chat"),
                ),
            ),
            ("undo_cut", lambda: (self.send_chat("undo"), self.wait_settled(label="undo"))),
        ]
        cycle = 0
        while time.monotonic() < deadline and not self.trips:
            cycle += 1
            for name, fn in steps:
                if time.monotonic() >= deadline or self.trips:
                    break
                self.rec.log("step", workload="golden", cycle=cycle, name=name)
                fn()
                self.think(0.4, 1.2)
                self.check_oracles(check_divergence=True)

    def run_perturbed(self, deadline: float) -> None:
        prompts = [
            "bass down 3 dB",
            "make it punchier",
            "mute hats",
            "unmute hats",
            "pan chords left",
            "lead down 4 dB",
            "play bars 1 to 4",
            "solo Kick",
            "cut bars 5 to 8",
            "undo",
        ]
        step_i = 0
        while time.monotonic() < deadline and not self.trips:
            step_i += 1
            prompt = self.rng.choice(prompts)
            fault_mode = self.rng.choice(["clean", "latency", "slow_model", "flaky_503", "drop_once"])

            # Synchronize distributed fault with human mistake!
            if fault_mode == "latency":
                self.faults_active = True
                self.proxy.faults.configure(latency_ms=(250, 900))
                self.rec.log("fault_inject", mode="latency", ms=[250, 900])
            elif fault_mode == "slow_model":
                self.faults_active = False
                self.mock_model.set_behavior(delay_range=(0.8, 1.8), error_rate=0.0)
                self.rec.log("fault_inject", mode="slow_model")
            elif fault_mode == "flaky_503":
                self.faults_active = True
                self.proxy.faults.configure(
                    latency_ms=(100, 400), error_503_rate=0.25, target_prefix="/daw/chat/whole?"
                )
                self.rec.log("fault_inject", mode="flaky_503_whole")
            elif fault_mode == "drop_once":
                self.faults_active = True
                self.proxy.faults.configure(latency_ms=(100, 300), drop_rate=0.15, target_prefix="/daw/chat/news")
                self.rec.log("fault_inject", mode="drop_news")

            mistake = self.rng.choice(["none", "double_send", "tab_flip_midflight", "rapid_play", "reload_midflight"])
            self.rec.log("perturbed_step", step=step_i, prompt=prompt, fault=fault_mode, mistake=mistake)

            self.send_chat(prompt, double_click=(mistake == "double_send"))
            if mistake == "tab_flip_midflight":
                time.sleep(0.15)
                self.switch_tab("song")
                time.sleep(0.25)
                self.switch_tab("chat")
            elif mistake == "rapid_play":
                for _ in range(3):
                    self.click(".take:last-of-type .play", "rapid_play")
                    time.sleep(0.08)
            elif mistake == "reload_midflight":
                time.sleep(0.25)
                self.rec.log("reload", reason="midflight_mistake")
                self.cdp.reload()
                self.wait_ready(timeout_s=25.0)

            # Clear faults and verify recovery & convergence!
            self.proxy.faults.clear()
            self.mock_model.set_behavior(delay_range=(0.05, 0.25), error_rate=0.0)
            self.faults_active = False

            self.wait_settled(timeout_s=30.0, label=f"perturbed:{prompt}:{fault_mode}:{mistake}")
            if self.rng.random() < 0.35:
                self.click(".take:last-of-type .keep button:not([disabled])", "perturbed_keep")
                self.wait_settled(timeout_s=20.0, label="perturbed_keep")
            if self.rng.random() < 0.25:
                self.save_version(f"p-{step_i}")

            self.think(0.5, 1.8)
            self.check_oracles(check_divergence=True)

    def run_markov(self, deadline: float) -> None:
        prompts = [
            "bass down 3 dB",
            "bass up 2 dB",
            "mute hats",
            "unmute hats",
            "pan chords right",
            "make it brighter",
            "play bars 5 to 8",
            "solo Bass",
            "cut bars 9 to 12",
            "fade out chords at the end",
            "undo",
        ]
        while time.monotonic() < deadline and not self.trips:
            dom = self.dom_state()
            choices: list[tuple[str, float]] = []
            if not dom.get("works"):
                choices.append(("send_prompt", 4.0))
            if not dom.get("playDisabled"):
                choices.append(("toggle_play", 2.0))
            if len([k for k in dom.get("keys", []) if not k.get("disabled")]) >= 2:
                choices.append(("switch_key", 2.5))
            if any(not b.get("disabled") for b in dom.get("keepBtns", [])):
                choices.append(("keep_btn", 2.5))
            choices.append(("flip_tab", 1.8))
            choices.append(("save_version", 0.8))
            choices.append(("reload", 0.4))

            total_w = sum(w for _, w in choices)
            r = self.rng.uniform(0, total_w)
            pick = choices[0][0]
            acc = 0.0
            for name, w in choices:
                acc += w
                if r <= acc:
                    pick = name
                    break

            self.rec.log("markov_action", action=pick)
            if pick == "send_prompt":
                p = self.rng.choice(prompts)
                self.send_chat(p)
                self.wait_settled(timeout_s=25.0, label=f"markov:{p}")
            elif pick == "toggle_play":
                self.click(".take:last-of-type .play", "markov_play")
            elif pick == "switch_key":
                enabled = [k["key"] for k in dom.get("keys", []) if not k.get("disabled")]
                if enabled:
                    k = self.rng.choice(enabled)
                    self.click(f'.take:last-of-type .keys button.key[data-key="{k}"]', f"key:{k}")
            elif pick == "keep_btn":
                self.click(".take:last-of-type .keep button:not([disabled])", "markov_keep")
                self.wait_settled(timeout_s=20.0, label="markov_keep")
            elif pick == "flip_tab":
                self.switch_tab("chat" if dom.get("tabWhole") else "song")
            elif pick == "save_version":
                self.save_version(f"m-{self.actions}")
            elif pick == "reload":
                self.cdp.reload()
                self.wait_ready(timeout_s=25.0)

            self.think(0.6, 2.2)
            self.check_oracles(check_divergence=True)


def wait_http(url: str, timeout_s: float = 20.0) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as r:
                if r.status < 500:
                    return
        except Exception:
            pass
        time.sleep(0.15)
    raise RuntimeError(f"Service did not become ready: {url}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--instance-id", required=True)
    ap.add_argument("--workload", default="golden", choices=["golden", "perturbed", "markov"])
    ap.add_argument("--speed", type=float, default=3.0)
    ap.add_argument("--duration", type=int, default=60)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--out-dir", default="/out")
    ap.add_argument("--always-save", action="store_true")
    ap.add_argument("--replay", default="")
    args = ap.parse_args()

    work_dir = Path("/tmp/qa")
    flight_dir = Path("/tmp/flight")
    shutil.rmtree(work_dir, ignore_errors=True)
    shutil.rmtree(flight_dir, ignore_errors=True)
    work_dir.mkdir(parents=True, exist_ok=True)
    flight_dir.mkdir(parents=True, exist_ok=True)

    rec = FlightRecorder(flight_dir)
    rec.log(
        "start",
        instance_id=args.instance_id,
        workload=args.workload,
        speed=args.speed,
        duration=args.duration,
        seed=args.seed,
    )

    env, proj_path = setup_environment(work_dir)
    rec.log("song_ready", project=str(proj_path))

    procs: list[subprocess.Popen[Any]] = []
    server_log = flight_dir / "zpkt_server.log"
    server_fh = server_log.open("w", encoding="utf-8")
    mock_model = MockModelServer(MODEL_PORT, seed=args.seed)
    proxy = FaultProxy(PROXY_PORT, ZPKT_PORT, seed=args.seed)
    cdp: CDPClient | None = None
    harness: Harness | None = None
    fatal_err = ""

    try:
        # 1. Start Xvfb virtual display (iPhone viewport 430x932)
        xvfb = subprocess.Popen(
            ["Xvfb", ":99", "-screen", "0", "430x932x24", "-ac", "-noreset"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        procs.append(xvfb)
        time.sleep(0.5)

        # 2. Start rolling 60s ffmpeg Xvfb ring buffer (4 x 15s MP4 segments)
        ff = subprocess.Popen(
            [
                "ffmpeg",
                "-y",
                "-loglevel",
                "error",
                "-f",
                "x11grab",
                "-video_size",
                "430x932",
                "-framerate",
                "5",
                "-i",
                ":99",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-pix_fmt",
                "yuv420p",
                "-f",
                "segment",
                "-segment_time",
                "15",
                "-segment_wrap",
                "4",
                "-reset_timestamps",
                "1",
                str(flight_dir / "ring_%02d.mp4"),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        procs.append(ff)

        # 3. Start mock model server + real Rust `zpkt pages` + fault proxy
        mock_model.start()
        zpkt_proc = subprocess.Popen(
            ["zpkt", "pages", str(ZPKT_PORT)],
            env=env,
            stdout=server_fh,
            stderr=subprocess.STDOUT,
            text=True,
        )
        procs.append(zpkt_proc)
        wait_http(f"http://127.0.0.1:{ZPKT_PORT}/daw/chat", timeout_s=20.0)

        proxy.start()
        wait_http(f"http://127.0.0.1:{PROXY_PORT}/daw/chat", timeout_s=10.0)

        # 4. Launch real visible Chromium on DISPLAY=:99
        chrome_env = {**os.environ, "DISPLAY": ":99"}
        chrome = subprocess.Popen(
            [
                "chromium",
                "--no-sandbox",
                "--disable-gpu",
                "--disable-dev-shm-usage",
                "--renderer-process-limit=1",
                "--window-size=430,932",
                "--window-position=0,0",
                f"--remote-debugging-port={CDP_PORT}",
                "--remote-allow-origins=*",
                "--autoplay-policy=no-user-gesture-required",
                "--no-first-run",
                "--no-default-browser-check",
                f"--user-data-dir={work_dir / 'chrome-profile'}",
                f"http://127.0.0.1:{PROXY_PORT}/daw/chat",
            ],
            env=chrome_env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        procs.append(chrome)

        cdp = CDPClient(port=CDP_PORT, timeout=25.0)
        harness = Harness(
            cdp=cdp,
            proxy=proxy,
            mock_model=mock_model,
            zpkt_proc=zpkt_proc,
            proj_path=proj_path,
            recorder=rec,
            speed=args.speed,
            seed=args.seed,
        )

        if harness.wait_ready(timeout_s=25.0):
            harness.check_oracles(check_divergence=True)
            deadline = time.monotonic() + args.duration
            if args.workload == "golden":
                harness.run_golden(deadline)
            elif args.workload == "perturbed":
                harness.run_perturbed(deadline)
            elif args.workload == "markov":
                harness.run_markov(deadline)
            harness.check_oracles(check_divergence=True)

    except Exception as exc:
        fatal_err = f"{type(exc).__name__}: {exc}"
        rec.log("fatal_error", error=fatal_err)
    finally:
        # Take final screenshot before tearing down Chromium
        final_png: bytes | None = None
        if cdp is not None:
            with contextlib.suppress(Exception):
                final_png = cdp.screenshot_png()
            cdp.close()

        proxy.stop()
        mock_model.stop()
        for p in reversed(procs):
            with contextlib.suppress(Exception):
                p.terminate()
        for p in reversed(procs):
            try:
                p.wait(timeout=5)
            except Exception:
                with contextlib.suppress(Exception):
                    p.kill()
        server_fh.close()

    trips = list(harness.trips) if harness is not None else []
    if fatal_err:
        trips.append({"oracle": "harness_error", "detail": fatal_err})
    passed = len(trips) == 0

    out_inst = Path(args.out_dir) / args.instance_id
    out_inst.mkdir(parents=True, exist_ok=True)
    report = {
        "instance_id": args.instance_id,
        "workload": args.workload,
        "speed": args.speed,
        "duration_budget_s": args.duration,
        "seed": args.seed,
        "passed": passed,
        "actions": harness.actions if harness else 0,
        "mock_model_calls": len(mock_model.requests),
        "oracle_trips": trips,
    }
    (out_inst / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")

    # Dump full flight recorder ONLY on failure or --always-save
    if not passed or args.always_save:
        shutil.copy2(rec.events_path, out_inst / "events.jsonl")
        shutil.copy2(server_log, out_inst / "zpkt_server.log")
        (out_inst / "proxy_log.json").write_text(json.dumps(list(proxy.faults.history), indent=2), encoding="utf-8")
        (out_inst / "mock_model.json").write_text(json.dumps(mock_model.requests, indent=2), encoding="utf-8")
        if cdp is not None:
            (out_inst / "console.json").write_text(json.dumps(cdp.console_all, indent=2), encoding="utf-8")
        if final_png:
            (out_inst / "final.png").write_bytes(final_png)
        for seg in sorted(flight_dir.glob("ring_*.mp4")):
            shutil.copy2(seg, out_inst / seg.name)
        replay_meta = {
            "instance_id": args.instance_id,
            "workload": args.workload,
            "speed": args.speed,
            "duration": args.duration,
            "seed": args.seed,
            "events_file": "events.jsonl",
        }
        (out_inst / "replay.json").write_text(json.dumps(replay_meta, indent=2), encoding="utf-8")

    print(json.dumps(report), flush=True)
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
