"""The collage's moves: one stock Live device each, set by one amount (0 to 100) and at most one character choice.

This file is the one place that says which device a move is and which of its parameters the amount and the
character set. Live cannot automate a parameter per arrangement clip (measured, 3 December 2026), so a move sits on
a lane: the device is on the lane's track, and a clip that needs an effect of its own goes to a lane of its own.

The device and parameter names below were read from Live 12's own devices (3 December 2026). Nothing is looked up
before it is needed: a move resolves its parameters by name when it runs, and a name Live's device does not have
fails with a sentence that names it and lists the names the device does have. To correct a move, change its line
here.

A setter is one parameter and where it goes:

    {"param": "Dry/Wet", "lo": 0.0, "hi": 0.6}     the amount, 0 to 100, runs from `lo` to `hi`
    {"param": "LFO Phase", "at": 0.0}              always this value
    {"param": "Type", "item": "Soft Sine"}         a list parameter's item, by the text Live shows (any case)

`lo`, `hi` and `at` are fractions of the parameter's own range (0 is its minimum, 1 its maximum), so no raw unit has
to be known; with `"unit": "raw"` they are raw values instead (as `desk.state` gives them), held to the range.

A move has `amount` setters, `set` (setters that always hold) and `characters`; a character has `set`, and may
have `amount` setters of its own that take the move's place (EQ: the band it turns). `off` is the amount at which
the device is switched off (`Device On` false; it stays on the lane): 0, or 50 for a move that goes both ways
(`bipolar`: 50 is no change, under it less, over it more).

Devices sit on a lane in ORDER: the table's order, with Reverb and Delay last.
"""

from __future__ import annotations

from typing import Any

Setter = dict[str, Any]
Move = dict[str, Any]

EIGHTH, QUARTER = -3.0, -2.0  # Echo's "L Synced" / "R Synced", raw: -4 is 1/16, -3 is 1/8, -2 is 1/4, 0 is one bar
PUMP_QUARTER, PUMP_EIGHTH = 12.0, 15.0  # Auto Pan-Tremolo's "LFO Synced", raw: 6 is one bar, 12 is 1/4, 15 is 1/8


def _echo(time: float, mode: str) -> list[Setter]:
    """Echo's both sides at one synced time."""
    return [
        {"param": "L Sync Mode", "item": mode},
        {"param": "R Sync Mode", "item": mode},
        {"param": "L Synced", "at": time, "unit": "raw"},
        {"param": "R Synced", "at": time, "unit": "raw"},
    ]


MOVES: list[Move] = [
    {
        "id": "reverb",
        "name": "Reverb",
        "device": "Reverb",
        "amount": [{"param": "Dry/Wet", "lo": 0.0, "hi": 0.7}],
        "characters": [
            {
                "id": "small",
                "name": "Small",
                "set": [{"param": "Decay Time", "at": 0.25}, {"param": "Room Size", "at": 0.05}],
            },
            {
                "id": "big",
                "name": "Big",
                "set": [{"param": "Decay Time", "at": 0.6}, {"param": "Room Size", "at": 0.4}],
            },
        ],
    },
    {
        "id": "delay",
        "name": "Delay",
        "device": "Echo",
        "amount": [{"param": "Dry Wet", "lo": 0.0, "hi": 0.6}, {"param": "Feedback", "lo": 0.1, "hi": 0.45}],
        "set": [{"param": "L Sync", "item": "On"}, {"param": "R Sync", "item": "On"}],
        "characters": [
            {"id": "8", "name": "1/8", "set": _echo(EIGHTH, "Synced")},
            {"id": "8d", "name": "1/8.", "set": _echo(EIGHTH, "Dotted")},
            {"id": "4", "name": "1/4", "set": _echo(QUARTER, "Synced")},
        ],
    },
    {
        "id": "filter",
        "name": "Filter",
        "device": "Auto Filter",
        "characters": [
            {
                "id": "lp",
                "name": "Low",  # low-pass: it closes as the amount rises
                "set": [{"param": "Filter Type", "item": "Low-pass"}],
                "amount": [{"param": "Frequency", "lo": 1.0, "hi": 0.3}],
            },
            {
                "id": "hp",
                "name": "High",  # high-pass: it opens as the amount rises
                "set": [{"param": "Filter Type", "item": "High-pass"}],
                "amount": [{"param": "Frequency", "lo": 0.0, "hi": 0.7}],
            },
        ],
    },
    {
        "id": "eq",
        "name": "EQ",
        "device": "Channel EQ",
        "bipolar": True,
        "characters": [
            {
                "id": "low",
                "name": "Low",
                "set": [{"param": "Mid Gain", "at": 0.5}, {"param": "High Gain", "at": 0.5}],
                "amount": [{"param": "Low Gain", "lo": 0.0, "hi": 1.0}],
            },
            {
                "id": "mid",
                "name": "Mid",
                "set": [{"param": "Low Gain", "at": 0.5}, {"param": "High Gain", "at": 0.5}],
                "amount": [{"param": "Mid Gain", "lo": 0.0, "hi": 1.0}],
            },
            {
                "id": "high",
                "name": "High",
                "set": [{"param": "Low Gain", "at": 0.5}, {"param": "Mid Gain", "at": 0.5}],
                "amount": [{"param": "High Gain", "lo": 0.0, "hi": 1.0}],
            },
        ],
    },
    {
        # a duck on the beat. A collage has no drums yet, so there is no sidechain source: Auto Pan-Tremolo as a
        # tremolo, synced, ducks in time
        "id": "pump",
        "name": "Pump",
        "device": "Auto Pan-Tremolo",
        "amount": [{"param": "LFO Amount", "lo": 0.0, "hi": 1.0}],
        "set": [
            {"param": "Mode", "item": "Tremolo"},
            {"param": "LFO Mode", "item": "Synced"},
            {"param": "LFO Phase", "at": 0.0},
        ],
        "characters": [
            {"id": "4", "name": "1/4", "set": [{"param": "LFO Synced", "at": PUMP_QUARTER, "unit": "raw"}]},
            {"id": "8", "name": "1/8", "set": [{"param": "LFO Synced", "at": PUMP_EIGHTH, "unit": "raw"}]},
        ],
    },
    {
        "id": "drive",
        "name": "Drive",
        "device": "Saturator",
        "amount": [{"param": "Drive", "lo": 0.5, "hi": 1.0}],
        "characters": [
            {"id": "soft", "name": "Soft", "set": [{"param": "Type", "item": "Soft Sine"}]},
            {"id": "hard", "name": "Hard", "set": [{"param": "Type", "item": "Hard Curve"}]},
        ],
    },
    {
        "id": "transients",
        "name": "Transients",
        "device": "Drum Buss",
        "bipolar": True,
        "amount": [{"param": "Transients", "lo": 0.0, "hi": 1.0}],
        "set": [
            {"param": "Drive", "at": 0.0},
            {"param": "Crunch", "at": 0.0},
            {"param": "Boom Amt", "at": 0.0},
        ],
        "characters": [],
    },
]

BY_ID: dict[str, Move] = {m["id"]: m for m in MOVES}
LAST = ("reverb", "delay")  # on a lane's chain these come after the others
ORDER: list[str] = [m["id"] for m in MOVES if m["id"] not in LAST] + list(LAST)
SWITCH = "Device On"
NEAR = 0.02  # of a parameter's range: a value this close to a character's is that character's


class Missing(ValueError):
    """Live's device has not what the table names: a parameter, or an item of a list. The words say which."""


def off_at(move: Move) -> float:
    """The amount at which the move's device is switched off: 50 for a move that goes both ways, else 0."""
    return 50.0 if move.get("bipolar") else 0.0


def character(move: Move, cid: str | None) -> dict[str, Any] | None:
    """The move's character `cid`; its first when `cid` is None; None for a move that has none."""
    chars: list[dict[str, Any]] = move.get("characters") or []
    if not chars:
        return None
    if cid is None:
        return chars[0]
    return next((c for c in chars if c["id"] == cid), None)


def setters(move: Move, char: dict[str, Any] | None) -> tuple[list[Setter], list[Setter]]:
    """(the amount's setters, the setters that hold) of the move with that character."""
    amount = (char or {}).get("amount") or move.get("amount") or []
    fixed = [*(move.get("set") or []), *((char or {}).get("set") or [])]
    return list(amount), fixed


def spec() -> dict[str, list[str]]:
    """{device: [parameter names]}: everything the table names, for one read of the lanes."""
    out: dict[str, list[str]] = {}
    for m in MOVES:
        names = out.setdefault(m["device"], [])
        for char in [None, *(m.get("characters") or [])]:
            for s in (*setters(m, char)[0], *setters(m, char)[1]):
                if s["param"] not in names:
                    names.append(s["param"])
    return out


def public() -> list[dict[str, Any]]:
    """The table as the page draws it: [{"id", "name", "device", "bipolar", "off", "characters": [{"id", "name"}]}]."""
    return [
        {
            "id": m["id"],
            "name": m["name"],
            "device": m["device"],
            "bipolar": bool(m.get("bipolar")),
            "off": off_at(m),
            "characters": [{"id": c["id"], "name": c["name"]} for c in m.get("characters") or []],
        }
        for m in MOVES
    ]


def _item(move: Move, s: Setter, info: dict[str, Any]) -> float:
    items = [str(i) for i in info.get("items") or []]
    want = str(s["item"]).strip().lower()
    for k, item in enumerate(items):
        if item.strip().lower() == want:
            return float(info["min"]) + k
    have = ", ".join(items) if items else "no list (it is a number)"
    raise Missing(
        f'{move["name"]}: Live\'s {move["device"]} has no "{s["item"]}" in "{s["param"]}"; it has: {have}. '
        "Correct the name in collage_moves.py"
    )


def value(move: Move, s: Setter, amount: float, info: dict[str, Any]) -> float:
    """The raw value the setter gives the parameter `info` describes ({"min", "max", "items"}) at `amount`."""
    lo, hi = float(info["min"]), float(info["max"])
    if "item" in s:
        return _item(move, s, info)
    f = float(s["at"]) if "at" in s else float(s["lo"]) + (float(s["hi"]) - float(s["lo"])) * amount / 100.0
    raw = f if s.get("unit") == "raw" else lo + f * (hi - lo)
    raw = max(lo, min(hi, raw))
    return float(round(raw)) if info.get("items") else raw


def plan(move: Move, amount: float, char: dict[str, Any] | None, params: dict[str, Any]) -> list[tuple[str, float]]:
    """[(parameter, raw value)] that make the device (`params`: its parameters by name) the move at `amount` with
    that character, the device's switch last. Missing when the device lacks a parameter or an item the table
    names."""
    by_amount, fixed = setters(move, char)
    out: list[tuple[str, float]] = []
    for s in (*fixed, *by_amount):
        info = params.get(s["param"])
        if info is None:
            have = ", ".join(sorted(params)) or "none"
            raise Missing(
                f'{move["name"]}: Live\'s {move["device"]} has no parameter "{s["param"]}"; it has: {have}. '
                "Correct the name in collage_moves.py"
            )
        out.append((s["param"], value(move, s, amount, info)))
    if SWITCH not in params:
        raise Missing(f'{move["name"]}: Live\'s {move["device"]} has no "{SWITCH}"')
    out.append((SWITCH, 0.0 if abs(amount - off_at(move)) < 1e-9 else 1.0))
    return out


def _holds(move: Move, s: Setter, params: dict[str, Any]) -> bool:
    info = params.get(s["param"])
    if info is None:
        return False
    try:
        want = value(move, s, 0.0, info)
    except Missing:
        return False
    span = float(info["max"]) - float(info["min"]) or 1.0
    return abs(float(info["value"]) - want) <= (0.5 if info.get("items") else NEAR * abs(span))


def state(move: Move, device: dict[str, Any] | None) -> dict[str, Any] | None:
    """What a lane's device says of the move: {"amount", "character", "on"}; None when the lane has no such
    device. The character is the first whose own setters all hold (None when none does); the amount is read back
    from the first amount parameter."""
    if device is None:
        return None
    params = device.get("params") or {}
    chars = move.get("characters") or []
    char = next((c for c in chars if all(_holds(move, s, params) for s in c.get("set") or [])), None)
    by_amount, _ = setters(move, char or (chars[0] if chars else None))
    amount = off_at(move)
    if by_amount:
        s, info = by_amount[0], params.get(by_amount[0]["param"])
        if info is not None and "lo" in s:
            lo, hi = float(info["min"]), float(info["max"])
            raw = float(info["value"])
            f = raw if s.get("unit") == "raw" else ((raw - lo) / (hi - lo) if hi > lo else 0.0)
            a, b = float(s["lo"]), float(s["hi"])
            amount = max(0.0, min(100.0, (f - a) / (b - a) * 100.0)) if a != b else off_at(move)
    return {"amount": round(amount, 1), "character": char["id"] if char else None, "on": bool(device.get("on"))}


def place(chain: list[str], move: Move) -> int:
    """Where the move's device goes on a chain that lacks it: before the first device of a move that comes later in
    ORDER, else last. Devices that are no move's stay where they are."""
    device_of = {BY_ID[i]["device"]: k for k, i in enumerate(ORDER)}
    mine = ORDER.index(move["id"])
    for k, name in enumerate(chain):
        if device_of.get(name, -1) > mine:
            return k
    return len(chain)


def words(move: Move, amount: float, char: dict[str, Any] | None, lane: str) -> str:
    """The History row: "Reverb 40% on Fills 2", "EQ high +30% on Fills 2", "Drive off on Fills 2"."""
    name = move["name"] + (f" {char['name'].lower()}" if char and move.get("bipolar") else "")
    if abs(amount - off_at(move)) < 1e-9:
        return f"{name} off on {lane}"
    shown = f"{(amount - 50.0) * 2:+.0f}%" if move.get("bipolar") else f"{amount:.0f}%"
    return f"{name} {shown} on {lane}"
