"""State keys: one value of the mix, by name, as zpkt.ableton_live.state, the MiniLab link and its history spell it.

    "Kick bus/volume"   "Kick bus/pan"   "Kick bus/mute"   "Kick bus/solo"   "Kick bus/send Space"
    "Kick bus/desk EQ/1 Gain A"   "Kick bus/EQ Eight#2/1 Gain A"   "Main/desk Glue/Threshold"

Track: the track's name, a return's without Live's letter ("Space", not "A-Space"), or "Main". Device: its name, with
"#2", "#3" for the second and third device of that name on the track, so moving unlike devices changes no key.
Param: the LOM parameter's name. This is not a knob id (zpkt.ableton_live.knobs), which names a device by its .als tag and
index and a parameter by its path in the .als.

A send is spelled three ways, for three places: by return name under a state's "sends" ({"Space": [...]}), as
"send Space" in a key, and as "send:Space" in a desk control's or a match plan's "param". `send_key`, `send_param`
and `send_return` move between them.

`StateKey` is a key taken apart, and the one place that does it: code that wants a key's track, device or parameter
asks it, and never splits the text by hand (a parameter may hold a slash: "Dry/Wet"). Files, the API and Live hold the
text, which is `str(key)`. zpkt.ableton_live.inlive.find reads a key by itself, since it is sent to Live alone;
tests/ableton_live/test_state_key.py holds the two together.

Stdlib only, Python 3.11: this file also runs inside Live (zpkt.ableton_live.inlive).
"""

from typing import NamedTuple

MIXER = ("volume", "pan", "mute", "solo")
SEND_IN_KEY = "send "
SEND_IN_PARAM = "send:"


def device_label(name: str, nth: int) -> str:
    """A device's name in a key: the name, then "#2", "#3" for the second and third of that name on a track."""
    return name if nth == 1 else f"{name}#{nth}"


def device_key(track: str, device: str, param: str) -> str:
    """The key of a device parameter; `device` as device_label gives it."""
    return f"{track}/{device}/{param}"


def mixer_key(track: str, what: str) -> str:
    """The key of a mixer value: volume, pan, mute or solo."""
    if what not in MIXER:
        raise ValueError(f"{what!r} is not a mixer value; they are {', '.join(MIXER)}")
    return f"{track}/{what}"


def send_key(track: str, ret: str) -> str:
    """The key of a send, by the return's short name ("Kick bus/send Space")."""
    return f"{track}/{SEND_IN_KEY}{ret}"


def send_param(ret: str) -> str:
    """A send as a desk control's or a match plan's param ("send:Space")."""
    return SEND_IN_PARAM + ret


def send_return(text: str) -> str | None:
    """The return a send names, from "send:Space" or "send Space"; None if `text` is not a send."""
    for prefix in (SEND_IN_PARAM, SEND_IN_KEY):
        if text.startswith(prefix):
            return text[len(prefix) :]
    return None


def split_label(label: str) -> tuple[str, int]:
    """A device label's name and which device of that name it is: ("Saturator", 2) of "Saturator#2". The other way of
    device_label. A device that is really called "Saturator#2" reads the same, so look for the whole label first."""
    name, hash_, nth = label.rpartition("#")
    return (name, int(nth)) if hash_ and nth.isdecimal() and int(nth) >= 1 else (label, 1)


class StateKey(NamedTuple):
    """One value of the mix: a mixer value or a send of a track (no device), or a parameter of a device on it."""

    track: str
    device: str | None  # as device_label gives it ("EQ Eight#2"); None: a mixer value or a send
    param: str  # "volume", "pan", "mute", "solo", "send Space", or the device parameter's name, slashes and all

    @classmethod
    def parse(cls, text: str) -> "StateKey":
        """The key a text spells; ValueError when it has no track or no value. Whether the set has it, Live says."""
        track, _, rest = text.partition("/")
        if not track or not rest:
            raise ValueError(f'"{text}" is not a state key: it is TRACK/VALUE, such as "Kick bus/volume"')
        device, slash, param = rest.partition("/")
        if not slash or rest in MIXER or rest.startswith(SEND_IN_KEY):
            return cls(track, None, rest)
        return cls(track, device, param)

    @property
    def send(self) -> str | None:
        """The return this send goes to, by its short name ("Space"); None when it is no send."""
        return send_return(self.param) if self.device is None else None

    def __str__(self) -> str:
        return f"{self.track}/{self.param}" if self.device is None else device_key(self.track, self.device, self.param)
