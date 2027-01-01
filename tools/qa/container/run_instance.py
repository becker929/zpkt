#!/usr/bin/env python3
"""Container entrypoint for v2 multi-context space-time Xvfb chaos QA against `zpkt pages`.

Runs inside Docker (`--network=none`):
  1 Xvfb :99 + optional rolling 60s ffmpeg MP4 ring buffer + 1 Chromium browser
  hosting `--sessions N` isolated BrowserContexts, each paired with its own
  MockModelServer + Rust `zpkt pages` + FaultProxy + 6 continuous oracles +
  4-axis coverage collector (V8 JS coverage, UI State x Action, Endpoint x Chaos).
"""

from __future__ import annotations

import argparse
import concurrent.futures
import contextlib
import http.cookiejar
import json
import math
import os
import random
import shutil
import signal
import struct
import subprocess
import time
import urllib.error
import urllib.request
import wave
from pathlib import Path
from typing import Any

from cdp import BrowserController, CDPClient
from coverage import CoverageTracker, merge_coverage
from mock_model import MockModelServer
from proxy import FaultProxy

CDP_PORT = 9222
SONG_A = "qa_song"
SONG_B = "qa_song_b"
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


def populate_audio_clips(proj_path: Path, samples_dir: Path) -> None:
    proj = json.loads(proj_path.read_text(encoding="utf-8"))
    by_name = {t["name"]: t for t in proj.get("tracks", [])}
    for name, freq, amp, kind in TRACK_SPECS:
        trk = by_name.get(name)
        if not trk:
            continue
        wav_file = samples_dir / f"{name.lower()}.wav"
        if not wav_file.is_file():
            write_wav(wav_file, freq, amp, kind, duration_s=7.5)
        trk["kind"] = "audio"
        trk["clips"] = [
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
            for bar_start in (0, 16)
        ]
    proj_path.write_text(json.dumps(proj, indent=2), encoding="utf-8")


def setup_environment(base: Path, model_port: int, shared_samples: Path) -> tuple[dict[str, str], Path, Path, Path]:
    data_dir = base / "data"
    projects_dir = base / "projects"
    rig_file = base / "rig.toml"
    key_file = base / "key.txt"
    for d in (data_dir, projects_dir):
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
        "ZPKT_CHAT_STAND_IN": str(model_port),
    }

    song_dir = projects_dir / SONG_A
    subprocess.run(
        ["zpkt", "daw", "new", SONG_A, "--tempo", "128", "--bars", "8", "--to", str(song_dir)],
        env=env,
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    add_lines = [f"+track {name} audio" for name, _, _, _ in TRACK_SPECS]
    subprocess.run(
        ["zpkt", "daw", "set", SONG_A, *add_lines],
        env=env,
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    proj_path = song_dir / "project.json"
    if not proj_path.is_file():
        found = list(song_dir.rglob("project.json"))
        if not found:
            raise FileNotFoundError(f"No project.json created under {song_dir}")
        proj_path = found[0]
    populate_audio_clips(proj_path, shared_samples)
    ref_wav = shared_samples / "club_ref.wav"
    return env, projects_dir, proj_path, ref_wav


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
        zpkt_proc: subprocess.Popen[Any],
        zpkt_port: int,
        proxy_port: int,
        zpkt_env: dict[str, str],
        server_log: Path,
        projects_dir: Path,
        proj_path: Path,
        ref_wav: Path,
        recorder: FlightRecorder,
        cov: CoverageTracker,
        speed: float,
        seed: int,
        bias: dict[str, Any],
    ) -> None:
        self.cdp = cdp
        self.proxy = proxy
        self.mock_model = mock_model
        self.zpkt_proc = zpkt_proc
        self.zpkt_port = zpkt_port
        self.proxy_port = proxy_port
        self.zpkt_env = zpkt_env
        self.server_log = server_log
        self.projects_dir = projects_dir
        self.proj_path = proj_path
        self.ref_wav = ref_wav
        self.rec = recorder
        self.cov = cov
        self.speed = max(0.25, speed)
        self.rng = random.Random(seed)
        self.bias = bias
        self.trips: list[dict[str, Any]] = []
        self.actions = 0
        self.faults_active = False
        self.player_wanted_since: float | None = None
        self.peak_heap_mb: float = 0.0
        self.peak_nodes: int = 0
        self._opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self._proxy_opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self._ensure_cookie(self._opener, f"http://127.0.0.1:{self.zpkt_port}")
        self._ensure_cookie(self._proxy_opener, f"http://127.0.0.1:{self.proxy_port}")

    @staticmethod
    def _ensure_cookie(opener: urllib.request.OpenerDirector, base: str) -> None:
        with contextlib.suppress(Exception), opener.open(f"{base}/daw/chat", timeout=5) as r:
            r.read()

    def api_post(
        self,
        path: str,
        body: dict[str, Any],
        *,
        via_proxy: bool = True,
    ) -> tuple[int, dict[str, Any]]:
        port = self.proxy_port if via_proxy else self.zpkt_port
        opener = self._proxy_opener if via_proxy else self._opener
        base = f"http://127.0.0.1:{port}"
        data = json.dumps(body).encode("utf-8")
        req = urllib.request.Request(
            f"{base}{path}",
            data=data,
            method="POST",
            headers={"Content-Type": "application/json", "Origin": base},
        )
        try:
            with opener.open(req, timeout=15) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            try:
                return exc.code, json.loads(raw)
            except ValueError:
                return exc.code, {"error": raw}
        except Exception as exc:
            return 0, {"error": str(exc)}

    def api_get(self, path: str, *, via_proxy: bool = False) -> tuple[int, dict[str, Any]]:
        port = self.proxy_port if via_proxy else self.zpkt_port
        opener = self._proxy_opener if via_proxy else self._opener
        base = f"http://127.0.0.1:{port}"
        try:
            with opener.open(f"{base}{path}", timeout=15) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, {"error": exc.read().decode("utf-8", errors="replace")}
        except Exception as exc:
            return 0, {"error": str(exc)}

    def bootstrap_second_song_and_ref(self, shared_samples: Path) -> None:
        """Exercise /daw/chat/new, /daw/chat/reference, and 4xx validation paths through FaultProxy."""
        code, res = self.api_post(
            "/daw/chat/new",
            {"name": SONG_B, "tempo": 124.0, "bars": 8, "starter": "electronic"},
            via_proxy=True,
        )
        if code == 200:
            p2 = self.projects_dir / "daw" / SONG_B / "project.json"
            if not p2.is_file():
                found = list(self.projects_dir.rglob(f"*{SONG_B}*/project.json"))
                if found:
                    p2 = found[0]
            if p2.is_file():
                populate_audio_clips(p2, shared_samples)
        self.api_post("/daw/chat/reference", {"song": SONG_A, "path": str(self.ref_wav)}, via_proxy=True)
        # Deliberate client_4xx probes (safe validation paths)
        self.api_post("/daw/chat/new", {"name": "", "tempo": 128}, via_proxy=True)
        self.api_post("/daw/chat/reference", {"song": SONG_A, "path": "/nonexistent/missing.wav"}, via_proxy=True)
        self.api_post("/daw/chat/send", {"song": "no_such_song_xyz", "to": "deepseek", "text": "hi"}, via_proxy=True)
        self.api_get(f"/daw/chat/reference?song={SONG_A}", via_proxy=True)
        self.rec.log("bootstrap_song_b_and_ref", new_code=code, res_ok=isinstance(res, dict) and "song" in res)

    def think(self, lo: float = 0.25, hi: float = 1.1) -> None:
        dur = self.rng.uniform(lo, hi) / self.speed
        time.sleep(max(0.02, min(dur, 3.0)))

    def trip(self, oracle: str, detail: str, extra: dict[str, Any] | None = None) -> None:
        entry = {"t": round(time.time(), 3), "oracle": oracle, "detail": detail, **(extra or {})}
        self.trips.append(entry)
        self.rec.log("oracle_trip", **entry)

    def dom_state(self) -> dict[str, Any]:
        return self.cdp.evaluate(
            """(() => {
              const $ = id => document.getElementById(id);
              const songSel = $("song");
              const takes = [...document.querySelectorAll(".take")];
              const last = takes.at(-1);
              const keys = last ? [...last.querySelectorAll(".keys button.key")].map(b => ({
                key: b.dataset.key || "",
                text: b.textContent.trim(),
                on: b.getAttribute("aria-pressed") === "true",
                disabled: b.disabled,
              })) : [];
              const keepBtns = last ? [...last.querySelectorAll(".keep button")].map(b => ({
                text: b.textContent.trim(),
                disabled: b.disabled,
              })) : [];
              const stopBtns = [...document.querySelectorAll(".answers .ans.thinks .who button")].map(b => b.getAttribute("aria-label") || "Stop");
              const whyVisible = !!(last && last.querySelector(".why input") && !last.querySelector(".why").hidden);
              const pills = [...document.querySelectorAll("#to button")].map(b => ({
                text: b.textContent.trim(),
                on: b.getAttribute("aria-pressed") === "true",
                disabled: b.disabled,
              }));
              const sayErr = [...document.querySelectorAll(".say.bad, .ans.bad")].length;
              const playBtn = last ? last.querySelector(".play") : null;
              const clipDlg = $("tlclip");
              const verDlg = $("versions");
              const player = typeof Player !== "undefined" ? {
                playing: !!Player.playing,
                wanted: !!Player.wanted,
                asks: !!Player.asks,
                pos: Number(Player.position ? Player.position() : 0),
                on: Player.on || "",
              } : null;
              return {
                ready: !!(songSel && songSel.value && document.body),
                song: songSel ? songSel.value : "",
                songs: songSel ? [...songSel.options].map(o => o.value) : [],
                about: $("about") ? $("about").textContent.trim() : "",
                works: !!(document.body && document.body.classList.contains("works")),
                thinkingCount: document.querySelectorAll(".ans.thinks").length,
                stopBtns,
                whyVisible,
                pills,
                sayErr,
                takes: takes.length,
                keys,
                keepBtns,
                playDisabled: playBtn ? playBtn.disabled : true,
                tabWhole: $("tab-whole")?.getAttribute("aria-selected") === "true",
                clipOpen: !!(clipDlg && !clipDlg.hidden),
                versionsOpen: !!(verDlg && verDlg.open),
                tlClipCount: document.querySelectorAll("#tlrows .clip").length,
                earlierVisible: !!document.getElementById("earlier"),
                liveNodes: document.querySelectorAll("*").length,
                player,
              };
            })()"""
        )

    def detect_state(self, dom: dict[str, Any] | None = None) -> str:
        d = dom or self.dom_state()
        if d.get("clipOpen"):
            return "clip_dialog"
        if d.get("versionsOpen"):
            return "versions_modal"
        if d.get("tabWhole"):
            return "song_tab"
        if d.get("works") or d.get("thinkingCount", 0) > 0:
            return "thinking"
        if d.get("sayErr", 0) > 0:
            return "error_shown"
        pl = d.get("player") or {}
        if pl.get("playing"):
            return "playing"
        if any(not b.get("disabled") for b in (d.get("keepBtns") or [])):
            return "multi_take"
        if d.get("song") == SONG_B:
            return "multi_song"
        return "idle"

    def active_proj_path(self, song_name: str) -> Path:
        if song_name == SONG_A:
            return self.proj_path
        p = self.projects_dir / "daw" / song_name / "project.json"
        if p.is_file():
            return p
        found = list(self.projects_dir.rglob(f"*{song_name}*/project.json"))
        return found[0] if found else self.proj_path

    def server_ground_truth(self, song_name: str) -> dict[str, Any]:
        code, whole = self.api_get(f"/daw/chat/whole?song={song_name}&had=", via_proxy=False)
        if code != 200:
            raise RuntimeError(f"ground truth /whole returned {code}: {whole}")
        proj = json.loads(self.active_proj_path(song_name).read_text(encoding="utf-8"))
        return {
            "whole_bars": int(whole.get("bars", 0)),
            "whole_tracks": [t["name"] for t in whole.get("tracks", [])],
            "proj_bars": int(proj.get("bars", 0)),
            "proj_tracks": [t["name"] for t in proj.get("tracks", [])],
        }

    def check_oracles(self, check_divergence: bool = False, check_memory: bool = False) -> None:
        # 1. Hard faults
        self.cov.record_oracle("hard_faults")
        if self.zpkt_proc.poll() is not None:
            self.trip("hard_faults", f"zpkt pages crashed with exit code {self.zpkt_proc.returncode}")
        if self.cdp.exceptions:
            for exc in self.cdp.exceptions:
                self.trip("hard_faults", f"JS exception: {exc.get('description') or exc.get('text')}", exc)
            self.cdp.exceptions.clear()
        if self.cdp.http_5xx:
            for err in self.cdp.http_5xx:
                self.trip("hard_faults", f"Server {err['status']} on {err['url']}", err)
            self.cdp.http_5xx.clear()
        if self.cdp.console_errors:
            if not self.faults_active:
                for ce in self.cdp.console_errors:
                    self.trip("hard_faults", f"console.error: {ce.get('text', '')}", ce)
            self.cdp.console_errors.clear()

        # 2 & 3 & 4: Audio/Player + Client-server divergence
        dom = self.dom_state()
        pl = dom.get("player")
        if isinstance(pl, dict):
            self.cov.record_oracle("audio_player")
            pos = pl.get("pos")
            if pos is not None and (not isinstance(pos, (int, float)) or math.isnan(pos) or math.isinf(pos)):
                self.trip("audio_player", f"Non-finite Player.position(): {pos}")
            if pl.get("wanted") and not pl.get("playing") and not self.faults_active:
                if self.player_wanted_since is None:
                    self.player_wanted_since = time.monotonic()
                elif time.monotonic() - self.player_wanted_since > 18.0:
                    self.trip("audio_player", "Player stuck in wanted=true, playing=false for >18s")
                    self.player_wanted_since = None
            else:
                self.player_wanted_since = None

        if check_divergence and not self.faults_active and not dom.get("works") and dom.get("song"):
            self.cov.record_oracle("divergence")
            try:
                gt = self.server_ground_truth(dom["song"])
                if gt["whole_bars"] < 1:
                    self.trip("divergence", f"/whole bars invalid ({gt['whole_bars']})")
                if set(gt["whole_tracks"]) != set(gt["proj_tracks"]):
                    self.trip(
                        "divergence",
                        f"/whole tracks {gt['whole_tracks']} != project.json {gt['proj_tracks']}",
                    )
            except Exception as exc:
                self.trip("divergence", f"Ground-truth query failed: {exc}")

        # 6. Memory / DOM leak oracle
        if check_memory:
            self.cov.record_oracle("memory_dom")
            m = self.cdp.get_metrics()
            heap_mb = m.get("JSHeapUsedSize", 0.0) / (1024 * 1024)
            live_nodes = int(dom.get("liveNodes", 0))
            total_nodes = int(m.get("Nodes", 0))
            self.peak_heap_mb = max(self.peak_heap_mb, round(heap_mb, 1))
            self.peak_nodes = max(self.peak_nodes, live_nodes)
            if heap_mb > 300.0:
                self.trip("memory_dom", f"JSHeapUsedSize exceeded 300 MB ({heap_mb:.1f} MB)")
            if live_nodes > 12000:
                self.trip("memory_dom", f"Live DOM Nodes exceeded 12,000 (live={live_nodes}, gc_pending={total_nodes})")

    def wait_ready(self, timeout_s: float = 20.0) -> None:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            with contextlib.suppress(Exception):
                st = self.dom_state()
                if st.get("ready"):
                    return
            time.sleep(0.15)
        self.trip("liveness", f"UI never became ready within {timeout_s}s")

    def wait_settled(self, timeout_s: float = 25.0, label: str = "action") -> dict[str, Any]:
        self.cov.record_oracle("liveness")
        deadline = time.monotonic() + timeout_s
        last: dict[str, Any] = {}
        while time.monotonic() < deadline:
            last = self.dom_state()
            if not last.get("works") and last.get("thinkingCount", 0) == 0:
                return last
            time.sleep(0.12)
        self.trip("liveness", f"UI did not settle within {timeout_s}s after {label}", {"dom": last})
        return last

    def safe_reload(self, reason: str) -> None:
        with contextlib.suppress(Exception):
            self.cov.record_state_action(self.detect_state(), "reload_and_recover")
        self.cov.ingest_v8(self.cdp.take_coverage())
        self.rec.log("reload", reason=reason)
        self.cdp.reload()
        self.wait_ready(timeout_s=25.0)
        self.cdp.start_coverage()
        self.actions += 1

    def send_chat(self, text: str, *, double_click: bool = False, action_tag: str = "send_simple") -> None:
        st = self.detect_state()
        self.cov.record_state_action(st, action_tag)
        self.actions += 1
        self.rec.log("send_chat", text=text[:120], double_click=double_click, tag=action_tag)
        js_text = json.dumps(text)
        self.cdp.evaluate(
            f"""(() => {{
              const box = document.getElementById("in");
              const btn = document.getElementById("send");
              if (!box || !btn) return false;
              box.focus();
              box.value = {js_text};
              box.dispatchEvent(new Event("input", {{ bubbles: true }}));
              btn.click();
              {"btn.click();" if double_click else ""}
              return true;
            }})()"""
        )

    def click(self, selector: str, label: str = "", action_tag: str = "") -> bool:
        st = self.detect_state()
        if action_tag:
            self.cov.record_state_action(st, action_tag)
        self.actions += 1
        ok = bool(
            self.cdp.evaluate(
                f"""(() => {{
                  const el = document.querySelector({json.dumps(selector)});
                  if (!el || el.disabled) return false;
                  el.click();
                  return true;
                }})()"""
            )
        )
        self.rec.log("click", selector=selector, label=label, ok=ok)
        return ok

    def switch_tab(self, tab: str) -> None:
        sel = "#tab-whole" if tab == "song" else "#tab-chat"
        self.click(sel, f"tab:{tab}", action_tag="tab_and_clip")

    def explore_song_tab_and_clip(self) -> None:
        self.switch_tab("song")
        time.sleep(max(0.15, 0.5 / self.speed))
        # Click a clip to open #tlclip dialog, then play/stop via #hear, then close via Escape
        clicked_clip = self.click("#tlrows .clip", "open_clip", action_tag="tab_and_clip")
        if clicked_clip:
            time.sleep(max(0.15, 0.35 / self.speed))
            self.press_key("Escape")
        self.click("#hear", "song_tab_hear", action_tag="play_toggle")
        time.sleep(max(0.1, 0.3 / self.speed))
        self.click("#hear", "song_tab_stop", action_tag="play_toggle")
        self.switch_tab("chat")

    def press_key(self, key: str) -> None:
        st = self.detect_state()
        self.cov.record_state_action(st, "keyboard_nav")
        self.actions += 1
        # Blur textarea so Space / Arrow shortcuts trigger chat.js window keydown handler
        with contextlib.suppress(Exception):
            self.cdp.evaluate(
                'document.activeElement && document.activeElement.id === "in" && document.activeElement.blur()'
            )
            self.cdp.dispatch_key(key)
        self.rec.log("key", key=key)

    def save_and_maybe_put_back(self, name: str, *, do_put_back: bool = False) -> None:
        self.click("#shelf", "open_versions", action_tag="save_and_put_back")
        time.sleep(max(0.1, 0.3 / self.speed))
        self.cdp.evaluate(
            f"""(() => {{
              const inp = document.getElementById("vname");
              if (!inp) return false;
              inp.value = {json.dumps(name)};
              document.getElementById("vsave")?.requestSubmit();
              return true;
            }})()"""
        )
        time.sleep(max(0.2, 0.5 / self.speed))
        if do_put_back:
            restored = self.click("#vlist li button:not([disabled])", "put_back", action_tag="save_and_put_back")
            if restored:
                time.sleep(max(0.2, 0.6 / self.speed))
                self.wait_ready(timeout_s=20.0)
                return
        if self.rng.random() < 0.35:
            self.press_key("Escape")
        else:
            self.click("#vclose", "close_versions")

    def switch_song(self, target_song: str = "") -> None:
        dom = self.dom_state()
        songs = dom.get("songs") or []
        if len(songs) < 2:
            return
        cur = dom.get("song") or ""
        nxt = target_song if (target_song and target_song in songs) else next((s for s in songs if s != cur), songs[0])
        self.cov.record_state_action(self.detect_state(dom), "switch_song")
        self.actions += 1
        self.rec.log("switch_song", from_song=cur, to_song=nxt)
        self.cdp.evaluate(
            f"""(() => {{
              const sel = document.getElementById("song");
              if (!sel) return false;
              sel.value = {json.dumps(nxt)};
              sel.dispatchEvent(new Event("change", {{ bubbles: true }}));
              return true;
            }})()"""
        )
        time.sleep(max(0.15, 0.4 / self.speed))

    def try_submit_why(self, note: str = "punchier low end") -> bool:
        dom = self.dom_state()
        if not dom.get("whyVisible"):
            return False
        self.cov.record_state_action(self.detect_state(dom), "submit_why")
        self.actions += 1
        ok = bool(
            self.cdp.evaluate(
                f"""(() => {{
                  const last = [...document.querySelectorAll(".take")].at(-1);
                  const inp = last && last.querySelector(".why input");
                  const btn = last && last.querySelector(".why button");
                  if (!inp || !btn) return false;
                  inp.value = {json.dumps(note)};
                  btn.click();
                  return true;
                }})()"""
            )
        )
        self.rec.log("submit_why", ok=ok)
        return ok

    def try_race_second_model(self) -> bool:
        dom = self.dom_state()
        pills = dom.get("pills") or []
        if len(pills) < 2:
            return False
        self.cov.record_state_action(self.detect_state(dom), "race_second_model")
        self.actions += 1
        ok = bool(
            self.cdp.evaluate(
                """(() => {
                  const btns = [...document.querySelectorAll("#to button")].filter(b => !b.disabled);
                  const other = btns.find(b => b.getAttribute("aria-pressed") !== "true") || btns[0];
                  if (!other) return false;
                  other.click();
                  return true;
                })()"""
            )
        )
        self.rec.log("race_second_model", ok=ok)
        return ok

    def try_stop_midflight(self) -> bool:
        self.mock_model.set_behavior(delay_range=(1.6, 2.4), forced_mode="slow_stream")
        self.send_chat("make it brighter and punchier", action_tag="send_multi_reading")
        deadline = time.monotonic() + 4.0
        stopped = False
        while time.monotonic() < deadline:
            dom = self.dom_state()
            if dom.get("stopBtns"):
                stopped = self.click(".answers .ans.thinks .who button", "stop_model", action_tag="stop_midflight")
                break
            time.sleep(0.08)
        self.mock_model.set_behavior(delay_range=(0.04, 0.2), forced_mode="")
        self.wait_settled(timeout_s=25.0, label="after_stop")
        return stopped

    def sigkill_and_restart(self, kind: str) -> None:
        """Deliberately SIGKILL zpkt pages, restart it, and run the Crash-durability oracle."""
        self.cov.record_process_fault(kind)
        self.cov.record_oracle("crash_durability")
        self.cdp.allow_expected_502_for(10.0)
        self.cdp.allow_expected_drop_for(10.0)
        self.faults_active = True
        self.rec.log("sigkill", phase=kind, pid=self.zpkt_proc.pid)

        with contextlib.suppress(ProcessLookupError):
            os.kill(self.zpkt_proc.pid, signal.SIGKILL)
        with contextlib.suppress(Exception):
            self.zpkt_proc.wait(timeout=5)

        # Exercise proxy upstream_502 path on /open while server is dead
        self.api_post("/daw/chat/open", {"song": SONG_A}, via_proxy=True)
        time.sleep(0.2)
        # Restart zpkt pages on the exact same port + data_dir
        fh = self.server_log.open("a", encoding="utf-8")
        self.zpkt_proc = subprocess.Popen(
            ["zpkt", "pages", str(self.zpkt_port)],
            env=self.zpkt_env,
            stdout=fh,
            stderr=subprocess.STDOUT,
        )
        wait_http(f"http://127.0.0.1:{self.zpkt_port}/daw/chat", timeout_s=20.0)
        self._ensure_cookie(self._opener, f"http://127.0.0.1:{self.zpkt_port}")
        self._ensure_cookie(self._proxy_opener, f"http://127.0.0.1:{self.proxy_port}")

        # Crash-durability oracle checks:
        # 1. project.json must be valid JSON (atomic writes)
        for song in (SONG_A, SONG_B):
            p = self.active_proj_path(song)
            if p.is_file():
                try:
                    data = json.loads(p.read_text(encoding="utf-8"))
                    if not isinstance(data, dict) or "tracks" not in data:
                        self.trip("crash_durability", f"Corrupt project.json structure for {song} after {kind}")
                except Exception as exc:
                    self.trip("crash_durability", f"Corrupt JSON in {p} after {kind}: {exc}")

        # 2. /daw/chat/open must recover cleanly with zero stuck thinking replies
        code, opened = self.api_post("/daw/chat/open", {"song": SONG_A}, via_proxy=False)
        if code != 200 or "song" not in opened:
            self.trip("crash_durability", f"/daw/chat/open failed after {kind}: status={code}")
        else:
            for take in opened.get("takes") or []:
                for rep in take.get("replies") or []:
                    if rep.get("state") == "thinking":
                        self.trip("crash_durability", f"Turn {take.get('id')} stuck in thinking after {kind} restart")

        self.faults_active = False
        self.safe_reload(f"post_{kind}")
        self.wait_settled(timeout_s=20.0, label=f"post_{kind}")

    def exercise_new_song_and_ref_ui(self) -> None:
        """Drive the phone-native +New song and Reference track dialogs end-to-end."""
        # Open +New modal, create a band starter song, verify it opens cleanly, then switch back
        if self.click("#new-btn", "open_new_song"):
            time.sleep(max(0.08, 0.25 / self.speed))
            new_name = f"ui_song_{self.actions}"
            self.cdp.evaluate(
                f"""(() => {{
                  const n = document.getElementById("nname");
                  if (!n) return false;
                  n.value = {json.dumps(new_name)};
                  document.getElementById("nstarter").value = "band";
                  document.getElementById("nform").requestSubmit();
                  return true;
                }})()"""
            )
            time.sleep(max(0.25, 0.6 / self.speed))
            self.wait_ready(timeout_s=15.0)
            self.switch_song(SONG_A)
            time.sleep(max(0.15, 0.4 / self.speed))
        # Open Reference modal, attach WAV via form, click Compare in chat
        if self.click("#ref-btn", "open_ref"):
            time.sleep(max(0.1, 0.25 / self.speed))
            self.cdp.evaluate(
                f"""(() => {{
                  const p = document.getElementById("rpath");
                  if (!p) return false;
                  p.value = {json.dumps(str(self.ref_wav))};
                  document.getElementById("rform").requestSubmit();
                  return true;
                }})()"""
            )
            time.sleep(max(0.25, 0.6 / self.speed))
            self.click("#rcompare", "ref_compare_chat", action_tag="send_deterministic")
            self.wait_settled(label="ref_compare_ui")

    def run_golden(self, deadline: float) -> None:
        steps: list[tuple[str, Any]] = [
            (
                "simple_mix",
                lambda: (self.send_chat("bass down 3 dB", action_tag="send_simple"), self.wait_settled(label="bass")),
            ),
            (
                "play_and_keys",
                lambda: (
                    self.click(".take:last-of-type .play", "play", action_tag="play_toggle"),
                    time.sleep(max(0.1, 0.35 / self.speed)),
                    self.click(
                        '.take:last-of-type .keys button.key[data-key="before"]', "before", action_tag="switch_key"
                    ),
                    self.press_key("ArrowRight"),
                    self.press_key(" "),
                ),
            ),
            (
                "multi_reading_and_why",
                lambda: (
                    self.send_chat("make it punchier", action_tag="send_multi_reading"),
                    self.wait_settled(label="punchier"),
                    self.click(".take:last-of-type .keys button.key:last-of-type", "hear_b", action_tag="switch_key"),
                    self.click(".take:last-of-type .keep button:not([disabled])", "keep", action_tag="keep_pick"),
                    self.wait_settled(label="keep"),
                    self.try_submit_why("cleaner kick"),
                ),
            ),
            ("stop_midflight", self.try_stop_midflight),
            ("ref_compare", self.exercise_new_song_and_ref_ui),
            (
                "det_play_solo",
                lambda: (
                    self.send_chat("play bars 1 to 4", action_tag="send_deterministic"),
                    self.wait_settled(label="play"),
                    self.send_chat("solo Bass", action_tag="send_deterministic"),
                    self.wait_settled(label="solo"),
                ),
            ),
            (
                "save_and_put_back",
                lambda: (
                    self.save_and_maybe_put_back(f"g-{self.actions}", do_put_back=False),
                    self.send_chat("mute hats", action_tag="send_simple"),
                    self.wait_settled(label="mute"),
                    self.save_and_maybe_put_back(f"g2-{self.actions}", do_put_back=True),
                ),
            ),
            ("song_tab_clip", self.explore_song_tab_and_clip),
            (
                "switch_song_roundtrip",
                lambda: (
                    self.switch_song(SONG_B),
                    self.send_chat("bass up 2 dB", action_tag="send_simple"),
                    self.wait_settled(label="song_b"),
                    self.switch_song(SONG_A),
                ),
            ),
            ("race_second_model", self.try_race_second_model),
            (
                "adversarial_prompt",
                lambda: (
                    self.send_chat("🔥 " + "bass " * 400 + "down 2 dB", action_tag="send_adversarial"),
                    self.wait_settled(label="adv"),
                ),
            ),
            (
                "cut_and_undo",
                lambda: (
                    self.send_chat("cut bars 5 to 8", action_tag="send_deterministic"),
                    self.wait_settled(label="cut"),
                    self.click(".take:last-of-type .keep button:not([disabled])", "pick_cut", action_tag="keep_pick"),
                    self.wait_settled(label="pick_cut"),
                    self.send_chat("undo", action_tag="send_deterministic"),
                    self.wait_settled(label="undo"),
                ),
            ),
        ]
        cycle = 0
        while time.monotonic() < deadline and not self.trips:
            cycle += 1
            for name, fn in steps:
                if time.monotonic() >= deadline or self.trips:
                    break
                self.rec.log("step", workload="golden", cycle=cycle, name=name)
                fn()
                self.think(0.25, 0.8)
                self.check_oracles(check_divergence=True, check_memory=(cycle % 2 == 0))

    def run_perturbed(self, deadline: float) -> None:
        prompts = [
            ("bass down 3 dB", "send_simple"),
            ("make it punchier", "send_multi_reading"),
            ("mute hats", "send_simple"),
            ("unmute hats", "send_simple"),
            ("pan chords left", "send_simple"),
            ("lead down 4 dB", "send_simple"),
            ("compare to reference", "send_deterministic"),
            ("play bars 1 to 4", "send_deterministic"),
            ("solo Kick", "send_deterministic"),
            ("cut bars 5 to 8", "send_deterministic"),
            ("undo", "send_deterministic"),
            ("🎛️ " + "make it louder " * 120, "send_adversarial"),
        ]
        hostile_modes = [
            "",
            "slow_stream",
            "malformed_jsonl",
            "empty_reply",
            "http_429",
            "http_500",
            "midstream_drop",
            "unknown_track_edit",
        ]
        model_w = self.bias.get("model_weights") or {}
        hostile_weights = [float(model_w.get(m, 1.5 if m else 2.5)) for m in hostile_modes]

        fault_modes = [
            "clean",
            "latency",
            "503_whole",
            "503_sound_flac",
            "503_sound_json",
            "503_outline",
            "503_versions",
            "503_send",
            "503_keep",
            "drop_news",
        ]
        step_i = 0
        while time.monotonic() < deadline and not self.trips:
            step_i += 1
            prompt, ptag = self.rng.choice(prompts)
            fault_mode = self.rng.choice(fault_modes)
            ai_mode = self.rng.choices(hostile_modes, weights=hostile_weights, k=1)[0]
            mistake = self.rng.choice(
                [
                    "none",
                    "double_send",
                    "stop_midflight",
                    "song_switch_midflight",
                    "tab_flip_midflight",
                    "rapid_play",
                    "reload_midflight",
                    "keyboard_mash",
                ]
            )

            # Configure network + hostile AI fault
            if fault_mode == "latency":
                self.faults_active = True
                self.proxy.faults.configure(latency_ms=(200, 750))
            elif fault_mode == "503_whole":
                self.faults_active = True
                self.proxy.faults.configure(latency_ms=(80, 250), error_503_rate=0.45, target_prefix="/daw/chat/whole")
            elif fault_mode == "503_sound_flac":
                self.faults_active = True
                self.proxy.faults.configure(latency_ms=(80, 250), error_503_rate=0.45, target_prefix="/daw/chat/sound/")
            elif fault_mode == "503_sound_json":
                self.faults_active = True
                self.proxy.faults.configure(error_503_rate=0.5, target_prefix="/daw/chat/sound/")
            elif fault_mode == "503_outline":
                self.faults_active = True
                self.proxy.faults.configure(error_503_rate=0.5, target_prefix="/daw/chat/outline/")
            elif fault_mode == "503_versions":
                self.faults_active = True
                self.proxy.faults.configure(error_503_rate=0.6, target_prefix="/daw/chat/versions")
            elif fault_mode == "503_send":
                self.faults_active = True
                self.proxy.faults.configure(error_503_rate=0.35, target_prefix="/daw/chat/send")
            elif fault_mode == "503_keep":
                self.faults_active = True
                self.proxy.faults.configure(error_503_rate=0.45, target_prefix="/daw/chat/keep")
            elif fault_mode == "drop_news":
                self.faults_active = True
                self.cdp.allow_expected_drop_for(5.0)
                self.proxy.faults.configure(latency_ms=(50, 200), drop_rate=0.25, target_prefix="/daw/chat/news")

            if ai_mode:
                self.mock_model.set_behavior(
                    delay_range=(0.9, 1.8) if ai_mode == "slow_stream" else (0.04, 0.2),
                    forced_mode=ai_mode,
                )

            self.rec.log(
                "chaos_step", step=step_i, prompt=prompt[:60], fault=fault_mode, ai_mode=ai_mode, mistake=mistake
            )
            self.send_chat(prompt, double_click=(mistake == "double_send"), action_tag=ptag)

            if mistake == "stop_midflight":
                time.sleep(0.15)
                self.click(".answers .ans.thinks .who button", "chaos_stop", action_tag="stop_midflight")
            elif mistake == "song_switch_midflight":
                time.sleep(0.12)
                self.switch_song()
            elif mistake == "tab_flip_midflight":
                time.sleep(0.12)
                self.explore_song_tab_and_clip()
            elif mistake == "rapid_play":
                for _ in range(3):
                    self.click(".take:last-of-type .play", "rapid_play", action_tag="play_toggle")
                    time.sleep(0.06)
            elif mistake == "keyboard_mash":
                for k in (" ", "ArrowLeft", "ArrowRight", " "):
                    self.press_key(k)
                    time.sleep(0.05)
            elif mistake == "reload_midflight":
                time.sleep(0.18)
                self.safe_reload("chaos_midflight")

            if fault_mode == "503_versions":
                self.save_and_maybe_put_back(f"v503-{step_i}", do_put_back=False)
            elif fault_mode == "latency":
                self.save_and_maybe_put_back(f"lat-{step_i}", do_put_back=True)

            # Clear non-keep faults before waiting for turn settlement
            if fault_mode != "503_keep":
                self.proxy.faults.clear()
                self.faults_active = False
            self.mock_model.set_behavior(delay_range=(0.04, 0.2), forced_mode="")

            self.wait_settled(timeout_s=28.0, label=f"chaos:{fault_mode}:{ai_mode}:{mistake}")
            if (fault_mode == "503_keep" or self.rng.random() < 0.4) and self.click(
                ".take:last-of-type .keep button:not([disabled])", "chaos_keep", action_tag="keep_pick"
            ):
                if fault_mode == "503_keep":
                    time.sleep(0.15)
                    self.proxy.faults.clear()
                    self.faults_active = False
                self.wait_settled(timeout_s=20.0, label="chaos_keep")
                self.try_submit_why("chaos pick")
            self.proxy.faults.clear()
            self.faults_active = False
            if self.rng.random() < 0.25:
                self.save_and_maybe_put_back(f"c-{step_i}", do_put_back=(self.rng.random() < 0.5))
            if self.rng.random() < 0.2:
                self.try_race_second_model()
            if self.dom_state().get("earlierVisible"):
                self.click("#earlier", "show_earlier_turns")

            self.think(0.25, 0.9)
            self.check_oracles(check_divergence=True, check_memory=(step_i % 5 == 0))

    def run_markov(self, deadline: float) -> None:
        prompts = [
            ("bass down 3 dB", "send_simple"),
            ("bass up 2 dB", "send_simple"),
            ("mute hats", "send_simple"),
            ("unmute hats", "send_simple"),
            ("pan chords right", "send_simple"),
            ("make it brighter", "send_multi_reading"),
            ("make it punchier", "send_multi_reading"),
            ("compare to reference", "send_deterministic"),
            ("play bars 5 to 8", "send_deterministic"),
            ("solo Bass", "send_deterministic"),
            ("cut bars 5 to 8", "send_deterministic"),
            ("fade out chords at the end", "send_simple"),
            ("undo", "send_deterministic"),
        ]
        aw = self.bias.get("action_weights") or {}
        step_i = 0
        while time.monotonic() < deadline and not self.trips:
            step_i += 1
            dom = self.dom_state()
            choices: list[tuple[str, float]] = []
            if not dom.get("works"):
                choices.append(("send_prompt", 3.0 * float(aw.get("send_simple", 1.0))))
                choices.append(("stop_flow", 1.2 * float(aw.get("stop_midflight", 1.0))))
            if not dom.get("playDisabled"):
                choices.append(("toggle_play", 1.8 * float(aw.get("play_toggle", 1.0))))
            if len([k for k in dom.get("keys", []) if not k.get("disabled")]) >= 2:
                choices.append(("switch_key", 2.0 * float(aw.get("switch_key", 1.0))))
            if any(not b.get("disabled") for b in dom.get("keepBtns", [])):
                choices.append(("keep_btn", 2.2 * float(aw.get("keep_pick", 1.0))))
            if dom.get("whyVisible"):
                choices.append(("why_note", 4.0 * float(aw.get("submit_why", 1.0))))
            if len(dom.get("songs") or []) >= 2:
                choices.append(("switch_song", 1.4 * float(aw.get("switch_song", 1.0))))
            if len(dom.get("pills") or []) >= 2:
                choices.append(("race_model", 1.2 * float(aw.get("race_second_model", 1.0))))
            choices.append(("song_tab_clip", 1.6 * float(aw.get("tab_and_clip", 1.0))))
            choices.append(("keyboard_nav", 1.5 * float(aw.get("keyboard_nav", 1.0))))
            choices.append(("versions_put_back", 1.3 * float(aw.get("save_and_put_back", 1.0))))
            choices.append(("reload", 0.6 * float(aw.get("reload_and_recover", 1.0))))

            names = [c[0] for c in choices]
            weights = [max(0.1, c[1]) for c in choices]
            pick = self.rng.choices(names, weights=weights, k=1)[0]
            self.rec.log("markov_action", action=pick)

            if pick == "send_prompt":
                p, tag = self.rng.choice(prompts)
                self.send_chat(p, action_tag=tag)
                self.wait_settled(timeout_s=25.0, label=f"markov:{p}")
            elif pick == "stop_flow":
                self.try_stop_midflight()
            elif pick == "toggle_play":
                self.click(".take:last-of-type .play", "markov_play", action_tag="play_toggle")
            elif pick == "switch_key":
                enabled = [k["key"] for k in dom.get("keys", []) if not k.get("disabled")]
                if enabled:
                    k = self.rng.choice(enabled)
                    self.click(
                        f'.take:last-of-type .keys button.key[data-key="{k}"]', f"key:{k}", action_tag="switch_key"
                    )
            elif pick == "keep_btn":
                self.click(".take:last-of-type .keep button:not([disabled])", "markov_keep", action_tag="keep_pick")
                self.wait_settled(timeout_s=20.0, label="markov_keep")
            elif pick == "why_note":
                self.try_submit_why("markov note")
            elif pick == "switch_song":
                self.switch_song()
            elif pick == "race_model":
                self.try_race_second_model()
            elif pick == "song_tab_clip":
                self.explore_song_tab_and_clip()
            elif pick == "keyboard_nav":
                self.press_key(self.rng.choice([" ", "ArrowLeft", "ArrowRight", "Escape"]))
            elif pick == "versions_put_back":
                self.save_and_maybe_put_back(f"m-{self.actions}", do_put_back=(self.rng.random() < 0.6))
            elif pick == "reload":
                self.safe_reload("markov_reload")

            self.think(0.25, 0.9)
            self.check_oracles(check_divergence=True, check_memory=(step_i % 6 == 0))

    def run_sigkill(self, deadline: float) -> None:
        cycle = 0
        while time.monotonic() < deadline and not self.trips:
            cycle += 1
            # 1. Idle SIGKILL
            self.send_chat("bass down 3 dB", action_tag="send_simple")
            self.wait_settled(label="pre_sigkill_idle")
            self.sigkill_and_restart("sigkill_idle")
            time.sleep(0.5)
            if time.monotonic() >= deadline or self.trips:
                break

            # 2. Mid-turn SIGKILL during slow stream
            self.mock_model.set_behavior(delay_range=(2.0, 3.0), forced_mode="slow_stream")
            self.send_chat("make it punchier", action_tag="send_multi_reading")
            time.sleep(0.3)
            self.mock_model.set_behavior(delay_range=(0.04, 0.2), forced_mode="")
            self.sigkill_and_restart("sigkill_mid_turn")
            time.sleep(0.5)
            if time.monotonic() >= deadline or self.trips:
                break

            # 3. Mid-keep SIGKILL
            self.send_chat("make it brighter", action_tag="send_multi_reading")
            self.wait_settled(label="pre_sigkill_keep")
            self.click(".take:last-of-type .keep button:not([disabled])", "keep_before_kill", action_tag="keep_pick")
            time.sleep(0.08)
            self.sigkill_and_restart("sigkill_mid_keep")

            self.check_oracles(check_divergence=True, check_memory=True)
            time.sleep(1.0)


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


def run_one_session(
    *,
    session_idx: int,
    instance_id: str,
    workload: str,
    speed: float,
    duration: int,
    seed: int,
    bias: dict[str, Any],
    browser: BrowserController,
    shared_samples: Path,
    work_root: Path,
    flight_root: Path,
    out_dir: Path,
    always_save: bool,
) -> dict[str, Any]:
    s_id = f"{instance_id}-s{session_idx}"
    work_dir = work_root / f"s{session_idx}"
    flight_dir = flight_root / f"s{session_idx}"
    work_dir.mkdir(parents=True, exist_ok=True)
    flight_dir.mkdir(parents=True, exist_ok=True)

    zpkt_port = 8950 + session_idx * 3
    proxy_port = 8951 + session_idx * 3
    model_port = 8952 + session_idx * 3

    rec = FlightRecorder(flight_dir)
    cov = CoverageTracker()
    rec.log("start", session_id=s_id, workload=workload, speed=speed, duration=duration, seed=seed)

    env, projects_dir, proj_path, ref_wav = setup_environment(work_dir, model_port, shared_samples)
    server_log = flight_dir / "zpkt_server.log"
    server_fh = server_log.open("w", encoding="utf-8")
    mock_model = MockModelServer(model_port, seed=seed)
    proxy = FaultProxy(proxy_port, zpkt_port, seed=seed)
    zpkt_proc: subprocess.Popen[Any] | None = None
    ctx_id = ""
    target_id = ""
    cdp: CDPClient | None = None
    harness: Harness | None = None
    fatal_err = ""
    t_start = time.monotonic()

    try:
        mock_model.start()
        zpkt_proc = subprocess.Popen(
            ["zpkt", "pages", str(zpkt_port)], env=env, stdout=server_fh, stderr=subprocess.STDOUT
        )
        wait_http(f"http://127.0.0.1:{zpkt_port}/daw/chat", timeout_s=20.0)
        proxy.start()
        wait_http(f"http://127.0.0.1:{proxy_port}/daw/chat", timeout_s=10.0)

        ctx_id, target_id, page_ws = browser.create_isolated_page("about:blank")
        cdp = CDPClient(ws_url=page_ws, timeout=25.0)

        harness = Harness(
            cdp=cdp,
            proxy=proxy,
            mock_model=mock_model,
            zpkt_proc=zpkt_proc,
            zpkt_port=zpkt_port,
            proxy_port=proxy_port,
            zpkt_env=env,
            server_log=server_log,
            projects_dir=projects_dir,
            proj_path=proj_path,
            ref_wav=ref_wav,
            recorder=rec,
            cov=cov,
            speed=speed,
            seed=seed,
            bias=bias,
        )
        harness.bootstrap_second_song_and_ref(shared_samples)
        cdp.navigate(f"http://127.0.0.1:{proxy_port}/daw/chat")
        harness.wait_ready(timeout_s=25.0)
        harness.check_oracles(check_divergence=True, check_memory=True)

        deadline = time.monotonic() + duration
        if workload == "golden":
            harness.run_golden(deadline)
        elif workload == "perturbed":
            harness.run_perturbed(deadline)
        elif workload == "sigkill":
            harness.run_sigkill(deadline)
        else:
            harness.run_markov(deadline)

        harness.check_oracles(check_divergence=True, check_memory=True)
    except Exception as exc:
        fatal_err = f"{type(exc).__name__}: {exc}"
        rec.log("fatal", error=fatal_err)
    finally:
        # Capture final V8 coverage + proxy/model counters
        if cdp is not None:
            cov.ingest_v8(cdp.take_coverage())
        for k, v in proxy.faults.snapshot_route_outcomes().items():
            r, o = k.split("|", 1)
            cov.record_route_outcome(r, o, v)
        for m, v in mock_model.snapshot_mode_counts().items():
            cov.record_model_mode(m, v)

        passed = not fatal_err and (harness is not None and not harness.trips)
        if not passed or always_save:
            bundle = out_dir / s_id
            bundle.mkdir(parents=True, exist_ok=True)
            if cdp is not None:
                with contextlib.suppress(Exception):
                    (bundle / "final_screenshot.png").write_bytes(cdp.screenshot_png())
                (bundle / "console.json").write_text(json.dumps(cdp.console_all, indent=2), encoding="utf-8")
            (bundle / "proxy_history.json").write_text(
                json.dumps(list(proxy.faults.history), indent=2), encoding="utf-8"
            )
            (bundle / "model_requests.json").write_text(json.dumps(mock_model.requests, indent=2), encoding="utf-8")
            (bundle / "replay.json").write_text(
                json.dumps(
                    {
                        "session_id": s_id,
                        "workload": workload,
                        "speed": speed,
                        "duration": duration,
                        "seed": seed,
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            with contextlib.suppress(OSError):
                shutil.copy2(rec.events_path, bundle / "events.jsonl")
                shutil.copy2(server_log, bundle / "zpkt_server.log")

        if cdp is not None:
            cdp.close()
        if ctx_id and target_id:
            browser.close_isolated_page(ctx_id, target_id)
        proxy.stop()
        mock_model.stop()
        active_proc = harness.zpkt_proc if harness is not None else zpkt_proc
        if active_proc is not None:
            with contextlib.suppress(Exception):
                active_proc.terminate()
                active_proc.wait(timeout=3)
            with contextlib.suppress(Exception):
                active_proc.kill()
        server_fh.close()

    return {
        "session_id": s_id,
        "workload": workload,
        "speed": speed,
        "seed": seed,
        "passed": passed,
        "fatal_error": fatal_err,
        "actions": harness.actions if harness else 0,
        "elapsed_s": round(time.monotonic() - t_start, 2),
        "mock_model_calls": len(mock_model.requests),
        "peak_heap_mb": harness.peak_heap_mb if harness else 0.0,
        "peak_nodes": harness.peak_nodes if harness else 0,
        "oracle_trips": harness.trips if harness else [],
        "coverage": cov.to_dict(),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--instance-id", required=True)
    ap.add_argument("--workload", default="golden", help="Single workload or comma-separated list for multi-session")
    ap.add_argument("--speed", type=float, default=3.0)
    ap.add_argument("--duration", type=int, default=60)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument(
        "--sessions", type=int, default=1, help="Parallel isolated BrowserContext sessions in this container"
    )
    ap.add_argument("--no-video", action="store_true", help="Skip ffmpeg Xvfb MP4 ring buffer (saves RAM/CPU)")
    ap.add_argument("--bias-file", default="", help="Optional JSON path with coverage-guided action/fault weights")
    ap.add_argument("--out-dir", default="/out")
    ap.add_argument("--always-save", action="store_true")
    args = ap.parse_args()

    work_root = Path("/tmp/qa")
    flight_root = Path("/tmp/flight")
    shared_samples = work_root / "shared_samples"
    # Clean contents without unlinking mountpoints (e.g. when /tmp/qa is bind-mounted)
    if work_root.is_dir():
        for child in work_root.iterdir():
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink(missing_ok=True)
    shutil.rmtree(flight_root, ignore_errors=True)
    shared_samples.mkdir(parents=True, exist_ok=True)
    flight_root.mkdir(parents=True, exist_ok=True)

    # Pre-generate shared audio clips + club reference WAV once per container (fast!)
    for name, freq, amp, kind in TRACK_SPECS:
        write_wav(shared_samples / f"{name.lower()}.wav", freq, amp, kind, duration_s=7.5)
    write_wav(shared_samples / "club_ref.wav", 7200.0, 0.28, "noise", duration_s=4.0)

    bias: dict[str, Any] = {}
    if args.bias_file and Path(args.bias_file).is_file():
        with contextlib.suppress(Exception):
            bias = json.loads(Path(args.bias_file).read_text(encoding="utf-8"))

    workloads = [w.strip() for w in args.workload.split(",") if w.strip()] or ["golden"]
    sessions = max(1, args.sessions)
    out_dir = Path(args.out_dir) / args.instance_id
    out_dir.mkdir(parents=True, exist_ok=True)

    procs: list[subprocess.Popen[Any]] = []
    browser: BrowserController | None = None
    t_start = time.monotonic()
    session_results: list[dict[str, Any]] = []
    fatal_err = ""

    try:
        xvfb = subprocess.Popen(
            ["Xvfb", ":99", "-screen", "0", "430x932x24", "-ac", "-noreset"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        procs.append(xvfb)
        time.sleep(0.4)

        if not args.no_video:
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
                    "4",
                    "-i",
                    ":99.0",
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
                    str(flight_root / "ring_%02d.mp4"),
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            procs.append(ff)

        chromium_env = {**os.environ, "DISPLAY": ":99"}
        chromium_cmd = [
            "chromium",
            "--no-sandbox",
            "--disable-gpu",
            "--disable-dev-shm-usage",
            f"--renderer-process-limit={min(sessions, 3)}",
            "--window-size=430,932",
            "--window-position=0,0",
            f"--remote-debugging-port={CDP_PORT}",
            "--no-first-run",
            "--no-default-browser-check",
            "--autoplay-policy=no-user-gesture-required",
            "--disable-background-timer-throttling",
            "--disable-backgrounding-occluded-windows",
            "--disable-renderer-backgrounding",
            "about:blank",
        ]
        chromium = subprocess.Popen(
            chromium_cmd, env=chromium_env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        procs.append(chromium)

        browser = BrowserController(port=CDP_PORT, timeout=25.0)
        with concurrent.futures.ThreadPoolExecutor(max_workers=sessions) as ex:
            futs = [
                ex.submit(
                    run_one_session,
                    session_idx=i,
                    instance_id=args.instance_id,
                    workload=workloads[i % len(workloads)],
                    speed=args.speed,
                    duration=args.duration,
                    seed=args.seed * 100 + i,
                    bias=bias,
                    browser=browser,
                    shared_samples=shared_samples,
                    work_root=work_root,
                    flight_root=flight_root,
                    out_dir=out_dir,
                    always_save=args.always_save,
                )
                for i in range(sessions)
            ]
            for fut in concurrent.futures.as_completed(futs):
                session_results.append(fut.result())
        session_results.sort(key=lambda r: str(r["session_id"]))
    except Exception as exc:
        fatal_err = f"{type(exc).__name__}: {exc}"
    finally:
        if browser is not None:
            browser.close()
        for proc in reversed(procs):
            with contextlib.suppress(Exception):
                proc.terminate()
                proc.wait(timeout=3)
            with contextlib.suppress(Exception):
                proc.kill()

    all_trips = [t for s in session_results for t in (s.get("oracle_trips") or [])]
    session_fatals = [f"{s['session_id']}: {s['fatal_error']}" for s in session_results if s.get("fatal_error")]
    if session_fatals and not fatal_err:
        fatal_err = "; ".join(session_fatals)
    all_passed = not fatal_err and bool(session_results) and all(s.get("passed") for s in session_results)
    if (not all_passed or args.always_save) and not args.no_video:
        for mp4 in sorted(flight_root.glob("ring_*.mp4")):
            with contextlib.suppress(OSError):
                shutil.copy2(mp4, out_dir / mp4.name)

    total_actions = sum(int(s.get("actions", 0)) for s in session_results)
    wall_s = round(time.monotonic() - t_start, 2)
    cov_payloads = [s["coverage"] for s in session_results if isinstance(s.get("coverage"), dict)]
    merged_cov = merge_coverage(cov_payloads, total_actions=total_actions, wall_s=wall_s)

    # Write compact raw coverage for pool-level merging
    (out_dir / "coverage_raw.json").write_text(
        json.dumps(
            {
                "v8": merged_cov["v8_merged"],
                "state_actions": merged_cov["raw_counts"]["state_actions"],
                "route_outcomes": merged_cov["raw_counts"]["route_outcomes"],
                "model_modes": merged_cov["raw_counts"]["model_modes"],
                "process_faults": merged_cov["raw_counts"]["process_faults"],
                "oracles_checked": merged_cov["raw_counts"]["oracles_checked"],
            }
        ),
        encoding="utf-8",
    )

    result = {
        "instance_id": args.instance_id,
        "workload": args.workload,
        "sessions": sessions,
        "speed": args.speed,
        "duration_s": args.duration,
        "seed": args.seed,
        "passed": all_passed,
        "fatal_error": fatal_err,
        "actions": total_actions,
        "elapsed_s": wall_s,
        "mock_model_calls": sum(int(s.get("mock_model_calls", 0)) for s in session_results),
        "peak_heap_mb": max((float(s.get("peak_heap_mb", 0.0)) for s in session_results), default=0.0),
        "peak_nodes": max((int(s.get("peak_nodes", 0)) for s in session_results), default=0),
        "oracle_trips": all_trips,
        "session_summaries": [{k: v for k, v in s.items() if k != "coverage"} for s in session_results],
        "coverage_summary": {
            "score": merged_cov["score"],
            "v8_js_pct": merged_cov["v8_js_pct"],
            "state_action_pct": merged_cov["state_action_pct"],
            "endpoint_fault_pct": merged_cov["endpoint_fault_pct"],
            "oracle_pct": merged_cov["oracle_pct"],
        },
    }
    (out_dir / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result), flush=True)
    return 0 if all_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
