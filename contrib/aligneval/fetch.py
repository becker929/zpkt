"""Fetch the labelled test sounds for `contrib/aligneval` from Hugging Face (Anthony, 16 December 2026: "go grab
some labeled data from online. Find a set of data that ranges in difficulty"). All have word times set or checked
by people. A fixed random sample of each, so a run can be repeated:

- GTSinger (English, two singers): the same lines spoken, sung plainly, and sung breathy, with glissando,
  falsetto, mixed voice, pharyngeal and vibrato. Solo voice, TextGrid word and phone times.
- NUS-48E: 12 amateurs singing 20 English songs, solo voice, phone times set by hand (research use only), with
  the lyric words from its mirror's supplement and the CMU pronouncing dictionary to tie words to phones.
- JamendoLyrics (English): 20 whole songs with their bands, hand-set word times.

    python contrib/aligneval/fetch.py DIR
"""

from __future__ import annotations

import random
import sys
import urllib.request
from pathlib import Path

from huggingface_hub import HfApi, hf_hub_download

GT, NUS, JAM = "GTSinger/GTSinger", "guey-khala-mari/NUS-48E", "jamendolyrics/jamendolyrics"
CMU = "https://raw.githubusercontent.com/cmusphinx/cmudict/master/cmudict.dict"
PER_GROUP, SEED = 30, 1216


def get(repo: str, name: str, to: Path) -> None:
    hf_hub_download(repo, name, repo_type="dataset", local_dir=to)


def main(root: Path) -> None:
    api, rng = HfApi(), random.Random(SEED)
    groups: dict[str, list[str]] = {}
    for singer in ("EN-Alto-1", "EN-Alto-2", "EN-Tenor-1"):
        tree = api.list_repo_tree(GT, path_in_repo=f"English/{singer}", repo_type="dataset", recursive=True)
        paths = {f.path for f in tree}
        for path in paths:
            if path.endswith(".wav") and path[:-4] + ".TextGrid" in paths:
                groups.setdefault(path.split("/")[4], []).append(path[:-4])
    for group, stems in sorted(groups.items()):
        for stem in rng.sample(sorted(stems), min(PER_GROUP, len(stems))):
            for ext in (".wav", ".TextGrid"):
                get(GT, stem + ext, root / "gtsinger")
        print(group, len(stems), flush=True)
    for f in api.list_repo_tree(NUS, repo_type="dataset", recursive=True):
        if "/sing/" in f.path and f.path.endswith((".wav", ".txt", ".json")):
            get(NUS, f.path, root / "nus")
    urllib.request.urlretrieve(CMU, root / "nus" / "cmudict.dict")
    print("nus done", flush=True)
    get(JAM, "JamendoLyrics.csv", root / "jamendo")
    rows = (root / "jamendo" / "JamendoLyrics.csv").read_text().splitlines()[1:]
    for row in rows:
        cells = row.split(",")
        if cells[6] == "English":
            stem = cells[1][:-4]
            get(JAM, f"subsets/en/mp3/{stem}.mp3", root / "jamendo")
            get(JAM, f"annotations/words/{stem}.csv", root / "jamendo")
            get(JAM, f"lyrics/{stem}.words.txt", root / "jamendo")
    print("jamendo done", flush=True)


if __name__ == "__main__":
    main(Path(sys.argv[1]))
