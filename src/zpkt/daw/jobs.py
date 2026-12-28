"""What a render is cut into: the stages of a track's chain (zpkt.daw.plan) and the jobs made of them
(zpkt.daw.render).

Both are plain dicts, as a project's tracks are (zpkt.daw.model), and mypy knows their keys. A job's `kind` says which
of the classes below it is.
"""

from __future__ import annotations

from typing import Any, Literal, NotRequired, TypedDict

from zpkt.daw.model import AudioClip, Device, Key

Owner = Literal["ours", "live"]


class Stage(TypedDict):
    """Devices next to each other that the renderer runs, or that Live does."""

    by: Owner
    devices: list[int]  # by their index
    source: bool  # it starts at the track's own clips, which only Live can play
    keys: list[Key]


class Heard(TypedDict):
    """What a sidechain of a stage of Live's listens to: the track, and the job that has its sound (None: silence)."""

    track: int
    fp: str | None


class _JobBase(TypedDict):
    """What every job has."""

    fp: str  # the fingerprint: the job's name, and its file's in the cache
    deps: list[str]  # the jobs whose sound it needs
    track: int
    track_name: str


class ClipsJob(_JobBase):
    """The track's audio clips, placed."""

    kind: Literal["clips"]
    clips: list[AudioClip]
    as_imported: bool  # the set's own clips: Live can play them itself


class MixJob(_JobBase):
    """The sum of its deps."""

    kind: Literal["mix"]
    gains: list[float]  # one a dep


class LateJob(_JobBase):
    """Its dep, some samples later (a return that plays into a track)."""

    kind: Literal["late"]
    samples: int


class SendJob(_JobBase):
    """What a track sends to a return, as the send's envelope moves it."""

    kind: Literal["send"]
    moves: list[list[Any]]  # the envelope: [beat, value]
    to: int  # the return


class FaderJob(_JobBase):
    """Its dep behind the track's fader and balance."""

    kind: Literal["fader"]
    volume: float
    pan: float
    moves: NotRequired[dict[str, list[list[Any]]]]  # the envelopes on them and on the track's switch, if any


class RefaderJob(_JobBase):
    """A stem of Live's with a fader edit made on it: a gain a side."""

    kind: Literal["refader"]
    left: float
    right: float


class OursJob(_JobBase):
    """A stage that the renderer runs."""

    kind: Literal["ours"]
    devices: list[Device]
    notes: list[list[float]]  # what a hosted instrument plays: [pitch, beat, beats, velocity]
    input: str | None  # the job it hears
    keys: dict[str, str | None]  # a keyed device's place in the stage -> the job it listens to
    slot: NotRequired[str]  # the chain itself, whatever it is given: its earlier runs are kept under this


class LiveJob(_JobBase):
    """A stage that Live runs."""

    kind: Literal["live"]
    devices: list[int]  # by their index
    source: bool
    input: str | None
    keys: list[Heard]
    whole: NotRequired[bool]  # the track as one stem, after its fader
    take: NotRequired[int]  # another rendering of the same thing, for a check
    ident: NotRequired[dict[str, Any]]  # what its fingerprint was made of, to ask for another take


Job = ClipsJob | MixJob | LateJob | SendJob | FaderJob | RefaderJob | OursJob | LiveJob
