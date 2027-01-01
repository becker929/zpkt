#!/usr/bin/env python3
"""Containerized virtual-sink and WebAudio-tap audio capture for zpkt QA.

Pure Python stdlib (no pytest, no numpy, no third-party dependencies).

Two capture paths:
  1. PulseAudio null sink inside headless Linux containers:
     `pulseaudio --start` + `pactl load-module module-null-sink sink_name=qa_sink`
     + `PULSE_SINK=qa_sink` for Chromium + `ffmpeg -f pulse -i qa_sink.monitor`
     recording stereo 44.1 kHz 16-bit WAV (per-action clips or rolling segments).
  2. Read-only in-browser WebAudio tap fallback via CDP
     `Page.addScriptToEvaluateOnNewDocument`: passively observes audio routed to
     `AudioContext.destination` into a bounded PCM ring buffer so QA can capture
     clips even when PulseAudio is unavailable. Strictly observational: it never
     synthesizes, filters, or modifies any sound (respecting contrib/docs/sound.md).
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import wave
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

DEFAULT_SINK_NAME = "qa_sink"
DEFAULT_SAMPLE_RATE = 44100
DEFAULT_CHANNELS = 2
SUPPORTED_EXTRA_FORMATS = ("mp3", "flac")


class AudioCaptureError(RuntimeError):
    """Raised when audio capture setup, recording, or transcoding fails."""


class CDPPageLike(Protocol):
    """Minimal subset of tools/qa/container/cdp.py CDPClient used by WebAudioTap."""

    def send(self, method: str, params: dict[str, Any] | None = None, timeout: float = 15.0) -> dict[str, Any]: ...

    def evaluate(self, expression: str, await_promise: bool = True, timeout: float = 15.0) -> Any: ...


# Passive, read-only QA observation tap injected via Page.addScriptToEvaluateOnNewDocument.
# Respects contrib/docs/sound.md: never synthesizes or modifies sound; leaves every
# original `node.connect(ctx.destination)` intact and only copies input PCM frames into
# a bounded in-memory ring buffer for QA inspection.
WEBAUDIO_TAP_JS = r"""(() => {
  if (window.__qaAudioTap && window.__qaAudioTap.installed) return;

  const MAX_SECONDS = 30;
  const BUFFER_SIZE = 2048;
  const state = {
    installed: true,
    recording: true,
    sampleRate: 44100,
    channels: 2,
    capacity: 44100 * MAX_SECONDS,
    left: new Float32Array(44100 * MAX_SECONDS),
    right: new Float32Array(44100 * MAX_SECONDS),
    writePos: 0,
    bufferedFrames: 0,
    droppedFrames: 0,
    contextsTapped: 0,
  };

  function resetRing(sampleRate) {
    const sr = Math.max(8000, Math.round(sampleRate || 44100));
    state.sampleRate = sr;
    state.capacity = sr * MAX_SECONDS;
    state.left = new Float32Array(state.capacity);
    state.right = new Float32Array(state.capacity);
    state.writePos = 0;
    state.bufferedFrames = 0;
    state.droppedFrames = 0;
  }

  function pushBlock(inL, inR) {
    if (!state.recording || !inL || !inL.length) return;
    const n = inL.length;
    const cap = state.capacity;
    let wp = state.writePos;
    const lBuf = state.left;
    const rBuf = state.right;
    const rSrc = inR || inL;
    for (let i = 0; i < n; i++) {
      lBuf[wp] = inL[i];
      rBuf[wp] = rSrc[i];
      wp += 1;
      if (wp >= cap) wp = 0;
    }
    state.writePos = wp;
    if (state.bufferedFrames + n > cap) {
      state.droppedFrames += (state.bufferedFrames + n) - cap;
      state.bufferedFrames = cap;
    } else {
      state.bufferedFrames += n;
    }
  }

  const tappedContexts = new WeakMap();
  const origConnect = AudioNode.prototype.connect;

  function ensureContextTap(ctx) {
    let tap = tappedContexts.get(ctx);
    if (tap) return tap;
    if (ctx.sampleRate && ctx.sampleRate !== state.sampleRate && state.bufferedFrames === 0) {
      resetRing(ctx.sampleRate);
    }
    // Unity-gain observation bus -> passive ScriptProcessor -> muted sink (0.0) so
    // onaudioprocess runs without adding or altering any signal at ctx.destination.
    const bus = ctx.createGain();
    bus.gain.value = 1.0;
    const muteSink = ctx.createGain();
    muteSink.gain.value = 0.0;

    let streamDest = null;
    try {
      if (typeof ctx.createMediaStreamDestination === "function") {
        streamDest = ctx.createMediaStreamDestination();
        origConnect.call(bus, streamDest);
      }
    } catch (_) {
      streamDest = null;
    }

    let proc = null;
    if (typeof ctx.createScriptProcessor === "function") {
      proc = ctx.createScriptProcessor(BUFFER_SIZE, 2, 2);
      proc.onaudioprocess = ev => {
        const ib = ev.inputBuffer;
        const inL = ib.getChannelData(0);
        const inR = ib.numberOfChannels > 1 ? ib.getChannelData(1) : inL;
        pushBlock(inL, inR);
        const ob = ev.outputBuffer;
        for (let ch = 0; ch < ob.numberOfChannels; ch++) {
          ob.getChannelData(ch).fill(0);
        }
      };
      origConnect.call(bus, proc);
      origConnect.call(proc, muteSink);
      origConnect.call(muteSink, ctx.destination);
    }

    tap = { bus, proc, muteSink, streamDest, nodes: new WeakSet() };
    tappedContexts.set(ctx, tap);
    state.contextsTapped += 1;
    return tap;
  }

  AudioNode.prototype.connect = function qaObservedConnect(dest, outputIndex, inputIndex) {
    const res = origConnect.apply(this, arguments);
    try {
      const ctx = this.context;
      const isOffline = typeof OfflineAudioContext !== "undefined" && ctx instanceof OfflineAudioContext;
      if (ctx && !isOffline && dest === ctx.destination) {
        const tap = ensureContextTap(ctx);
        if (this !== tap.bus && this !== tap.proc && this !== tap.muteSink && !tap.nodes.has(this)) {
          tap.nodes.add(this);
          if (typeof outputIndex === "number") {
            origConnect.call(this, tap.bus, outputIndex, 0);
          } else {
            origConnect.call(this, tap.bus);
          }
        }
      }
    } catch (_) {
      // Never interfere with application audio routing.
    }
    return res;
  };

  function encodeWavBase64(maxSeconds) {
    const sr = state.sampleRate;
    const total = state.bufferedFrames;
    const limit = maxSeconds && maxSeconds > 0 ? Math.min(total, Math.round(maxSeconds * sr)) : total;
    const dataBytes = limit * 4; // stereo 16-bit PCM
    const buf = new ArrayBuffer(44 + dataBytes);
    const view = new DataView(buf);
    const writeAscii = (off, str) => {
      for (let i = 0; i < str.length; i++) view.setUint8(off + i, str.charCodeAt(i));
    };
    writeAscii(0, "RIFF");
    view.setUint32(4, 36 + dataBytes, true);
    writeAscii(8, "WAVE");
    writeAscii(12, "fmt ");
    view.setUint32(16, 16, true);
    view.setUint16(20, 1, true); // PCM
    view.setUint16(22, 2, true); // stereo
    view.setUint32(24, sr, true);
    view.setUint32(28, sr * 4, true);
    view.setUint16(32, 4, true);
    view.setUint16(34, 16, true);
    writeAscii(36, "data");
    view.setUint32(40, dataBytes, true);

    const cap = state.capacity;
    let rp = (state.writePos - limit) % cap;
    if (rp < 0) rp += cap;
    const lBuf = state.left;
    const rBuf = state.right;
    let offset = 44;
    for (let i = 0; i < limit; i++) {
      const l = Math.max(-1, Math.min(1, lBuf[rp]));
      const r = Math.max(-1, Math.min(1, rBuf[rp]));
      view.setInt16(offset, Math.round(l * 32767), true);
      view.setInt16(offset + 2, Math.round(r * 32767), true);
      offset += 4;
      rp += 1;
      if (rp >= cap) rp = 0;
    }

    const bytes = new Uint8Array(buf);
    let bin = "";
    const CHUNK = 0x8000;
    for (let i = 0; i < bytes.length; i += CHUNK) {
      bin += String.fromCharCode.apply(null, bytes.subarray(i, i + CHUNK));
    }
    return btoa(bin);
  }

  window.__qaAudioTap = {
    installed: true,
    start() {
      state.recording = true;
      return true;
    },
    stop() {
      state.recording = false;
      return true;
    },
    clear() {
      state.writePos = 0;
      state.bufferedFrames = 0;
      state.droppedFrames = 0;
      return true;
    },
    status() {
      return {
        installed: state.installed,
        recording: state.recording,
        sampleRate: state.sampleRate,
        channels: state.channels,
        bufferedFrames: state.bufferedFrames,
        bufferedSeconds: Number((state.bufferedFrames / state.sampleRate).toFixed(4)),
        droppedFrames: state.droppedFrames,
        contextsTapped: state.contextsTapped,
      };
    },
    drainWavBase64(maxSeconds) {
      const b64 = encodeWavBase64(maxSeconds);
      state.writePos = 0;
      state.bufferedFrames = 0;
      return b64;
    },
  };
})();
"""


@dataclass
class CaptureResult:
    """Metadata and file paths produced by an audio capture window."""

    wav_path: Path
    backend: str
    duration_s: float
    sample_rate: int
    channels: int
    bytes_written: int
    extra_paths: dict[str, Path] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "wav_path": str(self.wav_path),
            "extra_paths": {k: str(v) for k, v in self.extra_paths.items()},
            "backend": self.backend,
            "duration_s": round(self.duration_s, 4),
            "sample_rate": self.sample_rate,
            "channels": self.channels,
            "bytes_written": self.bytes_written,
        }


def is_pulseaudio_available() -> bool:
    """Return True when Linux PulseAudio tools and ffmpeg are installed."""
    return (
        sys.platform.startswith("linux")
        and shutil.which("pulseaudio") is not None
        and shutil.which("pactl") is not None
        and shutil.which("ffmpeg") is not None
    )


def _read_wav_header(path: Path) -> tuple[int, int, float]:
    with wave.open(str(path), "rb") as w:
        rate = w.getframerate()
        channels = w.getnchannels()
        frames = w.getnframes()
    duration_s = (frames / rate) if rate > 0 else 0.0
    return rate, channels, duration_s


def transcode_audio(wav_path: Path, out_path: Path, *, ffmpeg_bin: str = "ffmpeg") -> Path:
    """Transcode a captured WAV file into MP3 or FLAC for multimodal listening."""
    wav_path = Path(wav_path)
    out_path = Path(out_path)
    if not wav_path.is_file():
        raise AudioCaptureError(f"Input WAV not found: {wav_path}")
    ext = out_path.suffix.lower().lstrip(".")
    if ext not in SUPPORTED_EXTRA_FORMATS:
        raise AudioCaptureError(f"Unsupported transcode format '.{ext}' (expected one of {SUPPORTED_EXTRA_FORMATS})")
    if shutil.which(ffmpeg_bin) is None:
        raise AudioCaptureError(f"ffmpeg binary not found: {ffmpeg_bin}")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    codec_args = ["-c:a", "libmp3lame", "-q:a", "2"] if ext == "mp3" else ["-c:a", "flac"]
    cmd = [ffmpeg_bin, "-y", "-loglevel", "error", "-i", str(wav_path), *codec_args, str(out_path)]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0 or not out_path.is_file():
        raise AudioCaptureError(f"ffmpeg transcode failed ({proc.returncode}): {proc.stderr.strip()}")
    return out_path


def _produce_extra_formats(
    wav_path: Path,
    extra_formats: Sequence[str],
    *,
    ffmpeg_bin: str = "ffmpeg",
) -> dict[str, Path]:
    extras: dict[str, Path] = {}
    for fmt in extra_formats:
        clean = fmt.lower().lstrip(".")
        if not clean or clean == "wav":
            continue
        target = wav_path.with_suffix(f".{clean}")
        extras[clean] = transcode_audio(wav_path, target, ffmpeg_bin=ffmpeg_bin)
    return extras


class PulseVirtualSink:
    """Manages a headless PulseAudio daemon + null sink inside a Linux container."""

    def __init__(
        self,
        sink_name: str = DEFAULT_SINK_NAME,
        *,
        runtime_dir: Path | None = None,
        rate: int = DEFAULT_SAMPLE_RATE,
        channels: int = DEFAULT_CHANNELS,
        env: dict[str, str] | None = None,
    ) -> None:
        self.sink_name = sink_name
        self.rate = rate
        self.channels = channels
        self._runtime_dir = runtime_dir
        self._base_env = dict(os.environ if env is None else env)
        self._module_id: str | None = None
        self._started = False

    @property
    def monitor_source(self) -> str:
        return f"{self.sink_name}.monitor"

    @property
    def module_id(self) -> str | None:
        return self._module_id

    def pulse_env(self) -> dict[str, str]:
        env = dict(self._base_env)
        if self._runtime_dir is not None:
            env["XDG_RUNTIME_DIR"] = str(self._runtime_dir)
        elif not env.get("XDG_RUNTIME_DIR"):
            fallback = Path(tempfile.gettempdir()) / f"pulse-runtime-{os.getuid()}"
            fallback.mkdir(parents=True, exist_ok=True)
            with contextlib.suppress(OSError):
                os.chmod(fallback, 0o700)
            env["XDG_RUNTIME_DIR"] = str(fallback)
        env["PULSE_SINK"] = self.sink_name
        return env

    def chromium_env(self, base_env: dict[str, str] | None = None) -> dict[str, str]:
        """Return environment variables pointing Chromium audio at this null sink."""
        merged = dict(self.pulse_env())
        if base_env is not None:
            merged.update(base_env)
        merged["PULSE_SINK"] = self.sink_name
        return merged

    def start(self, *, timeout_s: float = 5.0) -> str:
        """Start PulseAudio if needed and load the null sink. Returns monitor source name."""
        env = self.pulse_env()
        check = subprocess.run(["pulseaudio", "--check"], env=env, capture_output=True, text=True, check=False)
        if check.returncode != 0:
            pa_cmd = [
                "pulseaudio",
                "--start",
                "--daemonize=yes",
                "--exit-idle-time=-1",
                "--disallow-exit",
                "--log-target=stderr",
            ]
            res = subprocess.run(pa_cmd, env=env, capture_output=True, text=True, check=False)
            if res.returncode != 0:
                raise AudioCaptureError(f"pulseaudio --start failed ({res.returncode}): {res.stderr.strip()}")
            self._wait_pulse_ready(env, timeout_s=timeout_s)

        # Reuse existing sink if already loaded.
        existing = subprocess.run(
            ["pactl", "list", "short", "sinks"],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        sink_exists = existing.returncode == 0 and any(
            self.sink_name in line.split() for line in existing.stdout.splitlines()
        )
        if not sink_exists:
            load = subprocess.run(
                [
                    "pactl",
                    "load-module",
                    "module-null-sink",
                    f"sink_name={self.sink_name}",
                    f"rate={self.rate}",
                    f"channels={self.channels}",
                    f"sink_properties=device.description={self.sink_name}",
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            if load.returncode != 0:
                raise AudioCaptureError(f"pactl load-module failed ({load.returncode}): {load.stderr.strip()}")
            self._module_id = load.stdout.strip() or None

        subprocess.run(
            ["pactl", "set-default-sink", self.sink_name],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self._started = True
        return self.monitor_source

    @staticmethod
    def _wait_pulse_ready(env: dict[str, str], *, timeout_s: float = 5.0) -> None:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            probe = subprocess.run(["pactl", "info"], env=env, capture_output=True, text=True, check=False)
            if probe.returncode == 0:
                return
            time.sleep(0.1)
        raise AudioCaptureError(f"PulseAudio did not become ready within {timeout_s:.1f}s")

    def stop(self) -> None:
        """Unload the null sink module if this controller created it."""
        if self._module_id is not None:
            env = self.pulse_env()
            with contextlib.suppress(Exception):
                subprocess.run(
                    ["pactl", "unload-module", self._module_id],
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                )
            self._module_id = None
        self._started = False

    def __enter__(self) -> PulseVirtualSink:
        self.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.stop()


class PulseAudioRecorder:
    """Records fixed-duration stereo PCM WAV clips from a PulseAudio monitor source."""

    def __init__(
        self,
        sink_name: str = DEFAULT_SINK_NAME,
        *,
        rate: int = DEFAULT_SAMPLE_RATE,
        channels: int = DEFAULT_CHANNELS,
        ffmpeg_bin: str = "ffmpeg",
        env: dict[str, str] | None = None,
    ) -> None:
        self.sink_name = sink_name
        self.rate = rate
        self.channels = channels
        self.ffmpeg_bin = ffmpeg_bin
        self.env = env

    @property
    def monitor_source(self) -> str:
        return f"{self.sink_name}.monitor"

    def build_command(self, seconds: float, out_wav: Path) -> list[str]:
        return [
            self.ffmpeg_bin,
            "-y",
            "-loglevel",
            "error",
            "-f",
            "pulse",
            "-i",
            self.monitor_source,
            "-t",
            f"{seconds:.3f}",
            "-ac",
            str(self.channels),
            "-ar",
            str(self.rate),
            "-acodec",
            "pcm_s16le",
            str(out_wav),
        ]

    def record_window(
        self,
        seconds: float,
        out_wav: Path | str,
        *,
        extra_formats: Sequence[str] = (),
    ) -> CaptureResult:
        if seconds <= 0:
            raise AudioCaptureError(f"Recording window must be > 0 seconds, got {seconds}")
        out_path = Path(out_wav)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        cmd = self.build_command(seconds, out_path)
        proc = subprocess.run(cmd, env=self.env, capture_output=True, text=True, check=False)
        if proc.returncode != 0 or not out_path.is_file():
            raise AudioCaptureError(f"ffmpeg pulse capture failed ({proc.returncode}): {proc.stderr.strip()}")
        rate, channels, dur = _read_wav_header(out_path)
        extras = _produce_extra_formats(out_path, extra_formats, ffmpeg_bin=self.ffmpeg_bin)
        return CaptureResult(
            wav_path=out_path,
            extra_paths=extras,
            backend="pulseaudio",
            duration_s=dur,
            sample_rate=rate,
            channels=channels,
            bytes_written=out_path.stat().st_size,
        )


class RollingAudioRecorder:
    """Continuous segmented WAV ring buffer from PulseAudio (flight-recorder style)."""

    def __init__(
        self,
        ring_dir: Path | str,
        *,
        sink_name: str = DEFAULT_SINK_NAME,
        segment_s: float = 10.0,
        segment_wrap: int = 6,
        rate: int = DEFAULT_SAMPLE_RATE,
        channels: int = DEFAULT_CHANNELS,
        ffmpeg_bin: str = "ffmpeg",
        env: dict[str, str] | None = None,
    ) -> None:
        self.ring_dir = Path(ring_dir)
        self.sink_name = sink_name
        self.segment_s = segment_s
        self.segment_wrap = segment_wrap
        self.rate = rate
        self.channels = channels
        self.ffmpeg_bin = ffmpeg_bin
        self.env = env
        self._proc: subprocess.Popen[Any] | None = None

    def build_command(self) -> list[str]:
        pattern = str(self.ring_dir / "audio_ring_%02d.wav")
        return [
            self.ffmpeg_bin,
            "-y",
            "-loglevel",
            "error",
            "-f",
            "pulse",
            "-i",
            f"{self.sink_name}.monitor",
            "-ac",
            str(self.channels),
            "-ar",
            str(self.rate),
            "-acodec",
            "pcm_s16le",
            "-f",
            "segment",
            "-segment_time",
            f"{self.segment_s:.3f}",
            "-segment_wrap",
            str(self.segment_wrap),
            "-reset_timestamps",
            "1",
            pattern,
        ]

    def start(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            return
        self.ring_dir.mkdir(parents=True, exist_ok=True)
        self._proc = subprocess.Popen(
            self.build_command(),
            env=self.env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

    def stop(self) -> None:
        if self._proc is None:
            return
        with contextlib.suppress(Exception):
            self._proc.terminate()
            self._proc.wait(timeout=3.0)
        with contextlib.suppress(Exception):
            self._proc.kill()
        self._proc = None

    def snapshot(self, out_wav: Path | str, *, extra_formats: Sequence[str] = ()) -> CaptureResult:
        """Stitch available rolling WAV segments (oldest -> newest) into one WAV."""
        segments = sorted(
            (p for p in self.ring_dir.glob("audio_ring_*.wav") if p.is_file() and p.stat().st_size > 44),
            key=lambda p: p.stat().st_mtime,
        )
        if not segments:
            raise AudioCaptureError(f"No rolling WAV segments found in {self.ring_dir}")

        out_path = Path(out_wav)
        out_path.parent.mkdir(parents=True, exist_ok=True)

        params: tuple[int, int, int] | None = None
        chunks: list[bytes] = []
        for seg in segments:
            with contextlib.suppress(wave.Error, OSError), wave.open(str(seg), "rb") as r:
                seg_params = (r.getnchannels(), r.getsampwidth(), r.getframerate())
                if params is None:
                    params = seg_params
                elif seg_params != params:
                    continue
                chunks.append(r.readframes(r.getnframes()))

        if params is None or not chunks:
            raise AudioCaptureError(f"Rolling segments in {self.ring_dir} contained no readable PCM frames")

        nch, sampwidth, rate = params
        with wave.open(str(out_path), "wb") as w:
            w.setnchannels(nch)
            w.setsampwidth(sampwidth)
            w.setframerate(rate)
            for chunk in chunks:
                w.writeframes(chunk)

        rate, channels, dur = _read_wav_header(out_path)
        extras = _produce_extra_formats(out_path, extra_formats, ffmpeg_bin=self.ffmpeg_bin)
        return CaptureResult(
            wav_path=out_path,
            extra_paths=extras,
            backend="pulseaudio",
            duration_s=dur,
            sample_rate=rate,
            channels=channels,
            bytes_written=out_path.stat().st_size,
        )

    def __enter__(self) -> RollingAudioRecorder:
        self.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.stop()


class WebAudioTap:
    """Read-only in-browser WebAudio capture fallback driven over CDP.

    Injects WEBAUDIO_TAP_JS via `Page.addScriptToEvaluateOnNewDocument` and pulls
    captured stereo 16-bit PCM WAV buffers over `Runtime.evaluate`.
    """

    def __init__(self, cdp: CDPPageLike, *, ffmpeg_bin: str = "ffmpeg") -> None:
        self.cdp = cdp
        self.ffmpeg_bin = ffmpeg_bin
        self._script_id: str | None = None

    def install(self, *, inject_current_document: bool = True) -> str | None:
        res = self.cdp.send("Page.addScriptToEvaluateOnNewDocument", {"source": WEBAUDIO_TAP_JS})
        self._script_id = str(res.get("identifier", "")) or None
        if inject_current_document:
            with contextlib.suppress(Exception):
                self.cdp.evaluate(WEBAUDIO_TAP_JS, await_promise=False)
        return self._script_id

    def start(self) -> None:
        self.cdp.evaluate("window.__qaAudioTap && window.__qaAudioTap.start()", await_promise=False)

    def stop(self) -> None:
        self.cdp.evaluate("window.__qaAudioTap && window.__qaAudioTap.stop()", await_promise=False)

    def clear(self) -> None:
        self.cdp.evaluate("window.__qaAudioTap && window.__qaAudioTap.clear()", await_promise=False)

    def status(self) -> dict[str, Any]:
        res = self.cdp.evaluate("window.__qaAudioTap ? window.__qaAudioTap.status() : null", await_promise=False)
        return dict(res) if isinstance(res, dict) else {"installed": False}

    def drain_to_wav(
        self,
        out_wav: Path | str,
        *,
        max_seconds: float | None = None,
        extra_formats: Sequence[str] = (),
    ) -> CaptureResult:
        arg = f"{float(max_seconds):.3f}" if max_seconds is not None else "0"
        b64 = self.cdp.evaluate(
            f"window.__qaAudioTap ? window.__qaAudioTap.drainWavBase64({arg}) : null",
            await_promise=False,
        )
        if not isinstance(b64, str) or not b64:
            raise AudioCaptureError("WebAudio tap is not installed or returned no WAV payload")
        raw = base64.b64decode(b64)
        out_path = Path(out_wav)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_bytes(raw)
        rate, channels, dur = _read_wav_header(out_path)
        extras = _produce_extra_formats(out_path, extra_formats, ffmpeg_bin=self.ffmpeg_bin)
        return CaptureResult(
            wav_path=out_path,
            extra_paths=extras,
            backend="webaudio_tap",
            duration_s=dur,
            sample_rate=rate,
            channels=channels,
            bytes_written=len(raw),
        )

    def record_window(
        self,
        seconds: float,
        out_wav: Path | str,
        *,
        extra_formats: Sequence[str] = (),
        sleep_fn: Any = time.sleep,
    ) -> CaptureResult:
        if seconds <= 0:
            raise AudioCaptureError(f"Recording window must be > 0 seconds, got {seconds}")
        self.clear()
        self.start()
        sleep_fn(seconds)
        self.stop()
        return self.drain_to_wav(out_wav, max_seconds=seconds + 0.25, extra_formats=extra_formats)


class AudioCaptureSession:
    """High-level capture controller supporting PulseAudio with WebAudioTap fallback."""

    def __init__(
        self,
        *,
        backend: str = "auto",
        sink_name: str = DEFAULT_SINK_NAME,
        cdp: CDPPageLike | None = None,
        rate: int = DEFAULT_SAMPLE_RATE,
        channels: int = DEFAULT_CHANNELS,
        ffmpeg_bin: str = "ffmpeg",
    ) -> None:
        self.requested_backend = backend
        self.sink_name = sink_name
        self.cdp = cdp
        self.rate = rate
        self.channels = channels
        self.ffmpeg_bin = ffmpeg_bin
        self.sink: PulseVirtualSink | None = None
        self.tap: WebAudioTap | None = None
        self.active_backend: str | None = None

    def start(self) -> str:
        if self.requested_backend == "pulseaudio" or (self.requested_backend == "auto" and is_pulseaudio_available()):
            self.sink = PulseVirtualSink(self.sink_name, rate=self.rate, channels=self.channels)
            self.sink.start()
            self.active_backend = "pulseaudio"
            return self.active_backend
        if self.requested_backend in ("webaudio_tap", "auto"):
            if self.cdp is None:
                raise AudioCaptureError(
                    "PulseAudio is unavailable and no CDP client was supplied for the WebAudio tap fallback"
                )
            self.tap = WebAudioTap(self.cdp, ffmpeg_bin=self.ffmpeg_bin)
            self.tap.install()
            self.active_backend = "webaudio_tap"
            return self.active_backend
        raise AudioCaptureError(f"Unknown audio capture backend: {self.requested_backend!r}")

    def chromium_env(self, base_env: dict[str, str] | None = None) -> dict[str, str]:
        if self.sink is not None:
            return self.sink.chromium_env(base_env)
        return dict(os.environ if base_env is None else base_env)

    def record_window(
        self,
        seconds: float,
        out_wav: Path | str,
        *,
        extra_formats: Sequence[str] = (),
    ) -> CaptureResult:
        if self.active_backend is None:
            self.start()
        if self.active_backend == "pulseaudio":
            env = self.sink.pulse_env() if self.sink is not None else None
            rec = PulseAudioRecorder(
                self.sink_name,
                rate=self.rate,
                channels=self.channels,
                ffmpeg_bin=self.ffmpeg_bin,
                env=env,
            )
            return rec.record_window(seconds, out_wav, extra_formats=extra_formats)
        assert self.tap is not None
        return self.tap.record_window(seconds, out_wav, extra_formats=extra_formats)

    def stop(self) -> None:
        if self.sink is not None:
            self.sink.stop()
            self.sink = None
        if self.tap is not None:
            with contextlib.suppress(Exception):
                self.tap.stop()
            self.tap = None
        self.active_backend = None

    def __enter__(self) -> AudioCaptureSession:
        self.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self.stop()


def record_window(
    seconds: float,
    out_wav: Path | str,
    *,
    backend: str = "auto",
    sink_name: str = DEFAULT_SINK_NAME,
    cdp: CDPPageLike | None = None,
    rate: int = DEFAULT_SAMPLE_RATE,
    channels: int = DEFAULT_CHANNELS,
    extra_formats: Sequence[str] = (),
    ffmpeg_bin: str = "ffmpeg",
) -> CaptureResult:
    """Capture `seconds` of live QA audio to `out_wav` (+ optional mp3/flac)."""
    if backend == "pulseaudio" or (backend == "auto" and is_pulseaudio_available()):
        rec = PulseAudioRecorder(sink_name, rate=rate, channels=channels, ffmpeg_bin=ffmpeg_bin)
        return rec.record_window(seconds, out_wav, extra_formats=extra_formats)
    if backend in ("webaudio_tap", "auto"):
        if cdp is None:
            raise AudioCaptureError(
                "PulseAudio is unavailable and no CDP client was supplied for the WebAudio tap fallback"
            )
        tap = WebAudioTap(cdp, ffmpeg_bin=ffmpeg_bin)
        tap.install()
        return tap.record_window(seconds, out_wav, extra_formats=extra_formats)
    raise AudioCaptureError(f"Unknown audio capture backend: {backend!r}")


def _cli(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Containerized virtual-sink & WebAudio-tap capture for zpkt QA.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_sink = sub.add_parser("setup-sink", help="Start PulseAudio and create the virtual null sink.")
    p_sink.add_argument("--sink-name", default=DEFAULT_SINK_NAME)
    p_sink.add_argument("--rate", type=int, default=DEFAULT_SAMPLE_RATE)
    p_sink.add_argument("--channels", type=int, default=DEFAULT_CHANNELS)

    p_rec = sub.add_parser("record", help="Record a fixed window to WAV (+ optional mp3/flac).")
    p_rec.add_argument("--seconds", type=float, required=True)
    p_rec.add_argument("--out", required=True, help="Output WAV path.")
    p_rec.add_argument("--backend", choices=("auto", "pulseaudio", "webaudio_tap"), default="auto")
    p_rec.add_argument("--sink-name", default=DEFAULT_SINK_NAME)
    p_rec.add_argument("--rate", type=int, default=DEFAULT_SAMPLE_RATE)
    p_rec.add_argument("--channels", type=int, default=DEFAULT_CHANNELS)
    p_rec.add_argument("--format", dest="formats", action="append", default=[], choices=SUPPORTED_EXTRA_FORMATS)
    p_rec.add_argument("--cdp-port", type=int, default=9222, help="Chromium CDP port for webaudio_tap fallback.")

    p_tr = sub.add_parser("transcode", help="Transcode an existing WAV clip to MP3 or FLAC.")
    p_tr.add_argument("--in", dest="src", required=True)
    p_tr.add_argument("--out", dest="dst", required=True)

    sub.add_parser("dump-tap-js", help="Print the read-only WebAudio tap JavaScript snippet.")

    args = ap.parse_args(list(argv) if argv is not None else None)
    if args.cmd == "dump-tap-js":
        print(WEBAUDIO_TAP_JS)
        return 0
    if args.cmd == "setup-sink":
        sink = PulseVirtualSink(args.sink_name, rate=args.rate, channels=args.channels)
        monitor = sink.start()
        print(json.dumps({"sink_name": sink.sink_name, "monitor_source": monitor, "module_id": sink.module_id}))
        return 0
    if args.cmd == "transcode":
        out = transcode_audio(Path(args.src), Path(args.dst))
        print(json.dumps({"out_path": str(out), "bytes": out.stat().st_size}))
        return 0
    if args.cmd == "record":
        cdp_client: CDPPageLike | None = None
        if args.backend == "webaudio_tap" or (args.backend == "auto" and not is_pulseaudio_available()):
            container_dir = Path(__file__).resolve().parent.parent / "container"
            if str(container_dir) not in sys.path:
                sys.path.insert(0, str(container_dir))
            from cdp import CDPClient  # type: ignore[import-not-found]

            cdp_client = CDPClient(port=args.cdp_port)
        try:
            res = record_window(
                args.seconds,
                Path(args.out),
                backend=args.backend,
                sink_name=args.sink_name,
                cdp=cdp_client,
                rate=args.rate,
                channels=args.channels,
                extra_formats=args.formats,
            )
            print(json.dumps(res.to_dict(), indent=2))
            return 0
        finally:
            if cdp_client is not None and hasattr(cdp_client, "close"):
                cdp_client.close()
    return 1


if __name__ == "__main__":
    raise SystemExit(_cli())
