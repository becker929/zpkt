"""Check a listening round before and after it is sent.

    check_round.py ROUND_FOLDER               every version is rendered, sounds, and differs from the others
    check_round.py ROUND_FOLDER --page URL    the same, and the rounds page loads and plays each version (WebKit)

Exits 1 and says what is wrong if a check fails."""

from __future__ import annotations

import argparse
import json
import sys
from itertools import combinations
from pathlib import Path

import numpy as np
import soundfile as sf

SILENT_DB = -60.0  # a mix whose peak is below this is a silent render
SAME_DB = -45.0  # the difference of two versions below this (RMS) is not heard


def db(x: float) -> float:
    return float(20 * np.log10(max(x, 1e-9)))


def check_audio(folder: Path) -> list[str]:
    r = json.loads((folder / "round.json").read_text())
    wrong: list[str] = []
    mixes: dict[str, np.ndarray] = {}
    for key, v in r["versions"].items():
        f = folder / key / "mix.wav"
        if not f.is_file():
            wrong.append(f"{key}: no mix.wav (round.take)")
            continue
        y, rate = sf.read(str(f), always_2d=True)
        peak = db(float(np.abs(y).max())) if len(y) else -180.0
        print(f"{key}  {len(y) / rate:6.2f} s  peak {peak:6.1f} dBFS  {v['reveal']}")
        if peak < SILENT_DB:
            wrong.append(f"{key}: silent")
        elif peak >= 0:
            wrong.append(f"{key}: clips")
        mixes[key] = y
    for a, b in combinations(mixes, 2):
        n = min(len(mixes[a]), len(mixes[b]))
        if mixes[a].shape[1] != mixes[b].shape[1] or n == 0:
            continue
        apart = db(float(np.sqrt(np.mean((mixes[a][:n] - mixes[b][:n]) ** 2))))
        if apart < SAME_DB:
            wrong.append(f"{a} and {b} sound the same (difference {apart:.0f} dB)")
    return wrong


def check_page(url: str, folder: Path) -> list[str]:
    from playwright.sync_api import sync_playwright

    keys = list(json.loads((folder / "round.json").read_text())["versions"])
    wrong: list[str] = []
    got: set[str] = set()
    with sync_playwright() as p:
        browser = p.webkit.launch()
        page = browser.new_context(viewport={"width": 440, "height": 956}).new_page()
        page.on("pageerror", lambda e: wrong.append(f"page error: {e}"))

        def seen(resp) -> None:
            if resp.status >= 400:
                wrong.append(f"{resp.status} {resp.url}")
            elif f"/rounds/audio/{folder.name}/" in resp.url:
                got.add(resp.url.split(f"/rounds/audio/{folder.name}/")[1].split("/")[0])

        page.on("response", seen)
        page.goto(url)
        page.wait_for_timeout(9000)
        for key in keys:
            if key not in got:
                wrong.append(f"{key}: the page did not load its audio")
            button = page.get_by_role("button", name=key, exact=True).first
            if not button.is_visible():
                wrong.append(f"{key}: no key on the page")
                continue
            button.click()
            page.wait_for_timeout(500)
        head = "document.getElementById('head')?.style.transform"
        before = page.evaluate(head)
        page.wait_for_timeout(1000)
        if page.evaluate(head) == before:
            wrong.append("the play head does not move")
        browser.close()
    print(f"page: audio loaded for {', '.join(sorted(got)) or 'none'}")
    return wrong


def main() -> int:
    ap = argparse.ArgumentParser(description="Check a listening round.")
    ap.add_argument("folder", type=Path)
    ap.add_argument("--page", help="the rounds page's URL, once the round is ready")
    a = ap.parse_args()
    wrong = check_audio(a.folder)
    if a.page:
        wrong += check_page(a.page, a.folder)
    for w in wrong:
        print("WRONG:", w)
    print("ok" if not wrong else f"{len(wrong)} wrong")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
