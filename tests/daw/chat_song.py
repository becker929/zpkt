"""A song that zpkt.daw renders whole on any machine, and a stand-in for OpenRouter that asks no model."""

from __future__ import annotations

import http.server
import json
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import soundfile as sf

from zpkt.daw import edits, openrouter, runs
from zpkt.daw.model import MAIN_ID, VERSION, Project

RATE, TEMPO, BARS = 44100, 240.0, 24
KEY = "sk-or-v1-not-a-real-key-0123456789"
TRACKS = {  # what each plays: a tone, its level in dB, and its bars
    "Kick": (55.0, -4.0, [(1, 24)]), "Hats": (6000.0, -12.0, [(1, 8), (13, 24)]), "Clap": (1500.0, -9.0, [(9, 24)]),
    "Pad": (330.0, -15.0, [(1, 24)]),
}  # fmt: skip


def a_song(folder: Path, name: str = "Secret name") -> Project:
    """Four audio tracks, a group with two of them in it, a return and the master."""
    sounds = folder / "private folder"
    sounds.mkdir(parents=True)
    project = Project.new(folder / "project", name, TEMPO)
    common = {"pan": 0.0, "on": True, "xml": "", "flags": [], "devices": [], "clips": []}
    tracks = list[dict[str, Any]]()
    for n, (track, (hz, db, _bars)) in enumerate(TRACKS.items(), 1):
        beats = np.arange(round(4 * 60 / TEMPO * RATE)) / RATE
        sf.write(sounds / f"{track}.wav", 0.4 * np.sin(2 * np.pi * hz * beats) * np.exp(-6 * (beats % 0.5)), RATE)
        drum = track in ("Hats", "Clap")
        tracks.append({**common, "id": n, "name": track, "kind": "audio", "group": 9 if drum else -1, "clips": [],
                       "out": "group" if drum else "main", "volume": 10 ** (db / 20), "sends": [0.1 if track == "Pad" else 0.0]})  # fmt: skip
    tracks += [
        {**common, "id": 9, "name": "Tops", "kind": "group", "group": -1, "out": "main", "volume": 1.0, "sends": [0.0]},
        {**common, "id": 10, "name": "Reverb", "kind": "return", "group": -1, "out": "main", "volume": 1.0, "sends": [0.0]},
        {**common, "id": MAIN_ID, "name": "Main", "kind": "main", "group": -1, "out": "none", "volume": 1.0, "sends": []},
    ]  # fmt: skip
    project.data["tracks"], project.data["version"] = tracks, VERSION
    for track, (_hz, _db, spans) in TRACKS.items():
        for first, last in spans:
            for bar in range(first, last + 1):
                edits.change(project, f"{track}: audio {4 * (bar - 1)} {sounds / f'{track}.wav'}")
    project.save()
    runs.register(project)
    return project


Says = Callable[[dict[str, Any]], str]  # the request's body: the words of the answer, or "!" and what goes wrong


class OpenRouter:
    """Answers as OpenRouter does, a few letters at a time. An answer of "!429" is that status. "!cut" ends in the middle,
    "!length" says that it ran out of words, "!error" breaks off with an error, and "!slow" never begins."""

    def __init__(self, says: Says) -> None:
        self.asked, self.keys = list[dict[str, Any]](), list[str]()
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args: object) -> None:
                pass

            def part(self, value: Any) -> None:
                held = (value if isinstance(value, str) else f"data: {json.dumps(value)}").encode() + b"\n\n"
                self.wfile.write(f"{len(held):x}\r\n".encode() + held + b"\r\n")
                self.wfile.flush()

            def do_POST(self) -> None:
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.asked.append(body)
                outer.keys.append(self.headers["Authorization"])
                text = says(body)
                if text[:1] == "!" and text[1:].isdigit():
                    told = json.dumps({"error": {"message": f"no: {self.headers['Authorization']}"}}).encode()
                    self.send_response(int(text[1:]))
                    self.send_header("Content-Length", str(len(told)))
                    self.end_headers()
                    self.wfile.write(told)
                    return
                self.send_response(200)
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                self.part(": OPENROUTER PROCESSING")
                fault = text[1:] if text[:1] == "!" else ""
                if fault == "slow":
                    for _ in range(40):
                        time.sleep(0.05)
                        self.part(": OPENROUTER PROCESSING")
                words = '{"do":"level","track":"Kick","by":-1}\n{"do":"mute","tr' if fault else text
                for at in range(0, len(words), 9):
                    self.part({"choices": [{"delta": {"content": words[at : at + 9]}}]})
                if fault == "cut":
                    self.close_connection = True
                    return
                if fault == "error":
                    self.part({"error": {"message": "the host went away"}})
                self.part({"choices": [{"delta": {}, "finish_reason": fault or "stop"}],
                           "usage": {"prompt_tokens": 900, "completion_tokens": 40, "cost": 0.001}})  # fmt: skip
                self.part("data: [DONE]")
                self.wfile.write(b"0\r\n\r\n")

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def door(self, key_file: Path) -> openrouter.Door:
        return openrouter.Door(key_file, "127.0.0.1", self.server.server_address[1], plain=True)

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
