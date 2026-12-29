"""Invented messages with a plan for each, to try the page of plans (zpkt.daw.plans). Nobody ever sent these.

`agent`: the edits that an invented agent made for the message, as zpkt.daw.orders has them.
"""

from __future__ import annotations

from typing import Any

DROP, END = [33, 64], [81, 96]
_TRACKS = (  # name, dB, part, the bars where it plays
    ("Kick", -4.0, "kick", [[9, 64], [73, 88]]), ("Hats", -7.0, "hats", [[17, 64], [73, 96]]), ("Clap", -9.0, "clap", [[33, 96]]),
    ("Ride", -12.0, "cymbal", [[49, 64], [73, 96]]), ("Bass", -6.0, "bass", [[17, 64], [73, 96]]), ("Pad", -11.0, "pad", [[1, 96]]),
    ("Vocal", -10.0, "vocal", [[25, 64]]),
)  # fmt: skip
SONG: dict[str, Any] = {
    "tempo": 132.0,
    "bars": 96,
    "tracks": [
        *({"name": name, "kind": "audio", "db": db, "pan": 0.0, "sends": [-20.0, -24.0], "role": role, "plays": plays}
          for name, db, role, plays in _TRACKS),
        {"name": "Reverb", "kind": "return", "db": 0.0, "pan": 0.0, "sends": []},
        {"name": "Delay", "kind": "return", "db": 0.0, "pan": 0.0, "sends": []},
        {"name": "Main", "kind": "main", "db": 0.0, "pan": 0.0, "sends": []},
    ],
}  # fmt: skip
PLANS: list[dict[str, Any]] = [
    {
        "message": "The drop doesn't hit. The kick gets lost and the hats are all over it",
        "steps": ["Lower the Hats by 2 dB in bars 33 to 64", "Lower the Pad by 3 dB in bars 33 to 64", "Raise the Kick by 1.5 dB"],
        "agent": [{"do": "level", "track": "Hats", "by": -2, "bars": DROP}, {"do": "level", "track": "Kick", "by": 1}],
    },
    {
        "message": "Vocal is buried and kinda muddy, can you sort that out",
        "steps": ["Raise the Vocal by 2 dB", "High-pass the Vocal at 120 Hz", "Cut 3 dB at 300 Hz on the Vocal"],
    },
    {
        "message": "I want people to hold their breath right before the drop",
        "steps": ["Fade the Pad out in bars 25 to 32", "Mute the Kick in bars 31 to 32", "Add a riser in bars 29 to 32"],
        "agent": [{"do": "mute", "track": "Kick", "bars": [29, 32]}, {"do": "track", "track": "Riser"},
                  {"do": "notes", "track": "Riser", "bars": [25, 32]}],
    },
    {
        "message": "Wider up top please, but keep the low end dead center. And the ride is a bit much",
        "steps": ["Pan the Hats 20% left", "Pan the Ride 20% right", "Pan the Bass to the middle", "Turn the Ride down a little"],
    },
    {
        "message": "Turn it down, my neighbors are asleep",
        "steps": ["Lower the whole song by 6 dB"],
    },
    {
        "message": "The ending just stops. Let it breathe",
        "steps": ["Fade the Hats out in bars 81 to 96", "6 dB more Reverb on the Clap in bars 81 to 96", "Mute the Bass in bars 89 to 96"],
        "agent": [{"do": "fade_out", "track": "Ride", "bars": END}, {"do": "fade_out", "track": "Hats", "bars": END}],
    },
    {
        "message": "Can you send me the version from last night?",
        "steps": [],
    },
]  # fmt: skip
