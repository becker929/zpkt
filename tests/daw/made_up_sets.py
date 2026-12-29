"""Live sets made up by chance, for what reads a set in two languages: the same number always gives the same set.

Most of a set is what Live writes. Now and then a value is one that Live would not write, a part is missing or an
envelope moves something odd, so that both readers have to say the same of that too.
"""

from __future__ import annotations

import gzip
import random
import re
from pathlib import Path
from xml.sax.saxutils import quoteattr

from zpkt.daw import importer

DEVICES = (Path(importer.__file__).with_name("static") / "devices.xml").read_text()
ZIP = "504B0304" + "0A0000000000" + "ABCDEF01" * 3 + "504B0102" + "1400" * 4 + "12345678" * 3
NAMES = ["Kick", "Hats 2", "Bäss", "日本", "A&B <x>", 'say "hi"', "a.b", "Kick/bus", "x: cut", "🎹", " tab\tin "]


SATURATOR = "".join(  # the rest of one, always the same
    f'<{name}><Manual Value="{value}"/></{name}>'
    for name, value in {
        "Type": 3,
        "PreDrive": 4.5,
        "PostDrive": -2,
        "Oversampling": "false",
        "ColorOn": "true",
        "PostClip": 1,
    }.items()
)


class Dice(random.Random):
    """`odd` is how often something is as Live would not write it."""

    odd = 0.0

    def yes(self, share: float) -> bool:
        return self.random() < share

    def number(self, *usual: float | str) -> str:
        if self.yes(self.odd):
            return self.choice(["abc", "", " 1.5 ", "1_0", "-0", "1e-7", "007", "true", "0x10", "+3", "1.", ".5", "-3"])
        if self.yes(0.3):
            return repr(self.choice([round(self.uniform(-2, 40), self.randrange(6)), self.uniform(0, 1), 0.1 + 0.2]))
        return str(self.choice(usual or (0, 1, 0.5)))


class Set:
    def __init__(self, seed: int, odd: float = 0.0) -> None:
        self.dice = Dice(seed)
        self.dice.odd = odd
        self.ids: list[tuple[str, str]] = []  # what can move on this track: its id, and "switch", "number" or "plug"
        self.next = 10

    def leaf(self, tag: str, value: object) -> str:
        if self.dice.yes(self.dice.odd / 2):
            return ""
        return f"<{tag} Value={quoteattr(str(value))} />"

    def knob(self, tag: str, value: object, kind: str = "number") -> str:
        self.next += 1
        self.ids.append((str(self.next), kind))
        more = f'<ModulationTarget Id="{self.next + 500000}"><LockEnvelope Value="0" /></ModulationTarget>'
        return (
            f'<{tag}><LomId Value="0" />{self.leaf("Manual", value)}<AutomationTarget Id="{self.next}">'
            f'<LockEnvelope Value="0" /></AutomationTarget>{more if kind == "number" else ""}</{tag}>'
        )

    def switch(self, tag: str, on: float = 0.8) -> str:
        return self.knob(tag, "true" if self.dice.yes(on) else "false", "switch")

    # ---- devices ------------------------------------------------------------------------------------------------------

    def ours(self, tag: str) -> str:
        """An EQ Eight or a Utility as Live saves it, with some of its settings turned and numbers of its own."""
        text = re.search(rf"<{tag} .*?</{tag}>", DEVICES, re.S)
        assert text is not None

        def numbered(hit: re.Match[str]) -> str:
            self.next += 1
            kind = "number" if "ModulationTarget" in text[0][hit.end() : hit.end() + 200].split("</")[1] else "switch"
            self.ids.append((str(self.next), kind))
            return f'<AutomationTarget Id="{self.next}"'

        def turned(hit: re.Match[str]) -> str:
            if not self.dice.yes(0.1):
                return hit[0]
            value = {"true": "false", "false": "true"}.get(hit[1]) or self.dice.number(hit[1])
            return f'<Manual Value="{value}"'

        return re.sub(r'<Manual Value="([^"]*)"', turned, re.sub(r'<AutomationTarget Id="\d+"', numbered, text[0]))

    def compressor(self) -> str:
        d = self.dice
        target = d.choice(["AudioIn/None", "AudioIn/Track.2/PostFxOut", "AudioIn/Track.3/TrackOut", "AudioIn/Track.x"])
        side = (
            f"<SideChain>{self.switch('OnOff', 0.6)}<RoutedInput><Routable>{self.leaf('Target', target)}</Routable>"
            f"{self.knob('Volume', d.number(1, 1, 1, 1, 0.5))}</RoutedInput>{self.knob('DryWet', d.number(1, 1, 1))}</SideChain>"
        )
        return (
            f'<Compressor2 Id="1">{self.switch("On")}{self.leaf("UserName", d.choice(["", "", "Glue & co"]))}'
            f"{self.knob('Threshold', d.number(0.5, 1))}{self.knob('Ratio', d.number(4, 2))}{self.knob('Attack', 1)}"
            f"{self.knob('Release', 30)}{self.knob('AutoReleaseControlOnOff', 'false', 'switch')}"
            f"{self.knob('Gain', d.number(0, 3))}{self.switch('GainCompensation', 0.4)}{self.knob('DryWet', 1)}"
            f"{self.knob('Model', d.choice([0, 1, 1, 2]), 'choice')}{self.knob('Knee', 6)}"
            f"{self.knob('LookAhead', d.choice([0, 0, 1, 2]), 'choice')}{self.knob('LogEnvelope', 'true', 'switch')}"
            f"{side}{self.switch('SideChainEq_On', 0.3)}{self.knob('SideChainEq_Mode', d.choice([5, 5, 5, 1]), 'choice')}"
            f"{self.knob('SideChainEq_Freq', d.number(80))}{self.knob('SideChainEq_Q', d.number(0.7))}</Compressor2>"
        )

    def params(self) -> str:
        """A plug-in's parameters, some with a scale of their own."""
        d, out = self.dice, ""
        for _ in range(d.randrange(4)):
            scale = d.choice(["", '<LastUserRange><First Value="0" /><Last Value="1" /></LastUserRange>',
                              '<LastUserRange><First Value="-1" /><Last Value="1" /></LastUserRange>'])  # fmt: skip
            out += (
                f'<PluginFloatParameter Id="3">{self.leaf("ParameterId", d.choice([0, 1, 2, 3, 48, 99]))}{scale}'
                f"{self.knob('ParameterValue', d.number(0, 1, 0.5), 'plug')}</PluginFloatParameter>"
            )
        return f"<ParameterList>{out}</ParameterList>"

    def plugin(self) -> str:
        d = self.dice
        state = d.choice(["", "\n\t00AABB\n\tCCDD\n", ZIP, "7E" * 40, "ABC" if d.yes(d.odd) else "AB"])
        name = d.choice(["ValhallaSupermassive", "Decapitator", "kHs Transient Shaper", "Sérum 2", "Not There"])
        kind = d.choice(["Vst", "Vst", "Vst3", "Au"])
        if kind == "Vst":
            info = (
                f'<VstPluginInfo Id="0">{self.leaf("Path", d.choice(["/Library/x.vst", "/Library/x.vst", ""]))}'
                f'{self.leaf("PlugName", name)}{self.leaf("Category", d.choice([1, 2]))}<Preset><VstPreset Id="4">'
                f"{self.leaf('Type', d.choice([1178747752, 1182286443, 0]))}{self.leaf('ProgramNumber', d.randrange(9))}"
                f"<Buffer>{state}</Buffer></VstPreset></Preset></VstPluginInfo>"
            )
        elif kind == "Vst3":
            info = (
                f'<Vst3PluginInfo Id="0">{self.leaf("Name", name)}{self.leaf("DeviceType", d.choice([1, 2]))}<Preset>'
                f'<Vst3Preset Id="4"><ProcessorState>{state}</ProcessorState><ControllerState /></Vst3Preset></Preset>'
                "</Vst3PluginInfo>"
            )
        else:
            info = (
                f'<AuPluginInfo Id="0">{self.leaf("Name", name)}{self.leaf("ComponentType", d.choice([1635085685, 5]))}'
                f"<Preset><AuPreset><Buffer>{state}</Buffer></AuPreset></Preset></AuPluginInfo>"
            )
        tag = "AuPluginDevice" if kind == "Au" else "PluginDevice"
        side = f"<SideChain>{self.switch('OnOff')}</SideChain>"
        return f'<{tag} Id="7">{self.switch("On")}<PluginDesc>{info}</PluginDesc>{self.params()}{side}</{tag}>'

    def max_device(self) -> str:
        d = self.dice
        path = d.choice(["/x/zpkt loudness.amxd", "/x/Wobble.amxd", "", "/x/.hidden", "/x/two.dots.amxd"])
        where = f"<OriginalFileRef><FileRef>{self.leaf('Path', path)}</FileRef></OriginalFileRef>"
        tag = d.choice(["MxDeviceAudioEffect", "MxDeviceMidiEffect"])
        return (
            f"<{tag}>{self.switch('On')}{self.leaf('UserName', d.choice(['', 'mine']))}<SourceContext><Value>"
            f"<BranchSourceContext>{where}</BranchSourceContext></Value></SourceContext><PatchSlot><FileRef>"
            f"{self.leaf('Path', '/y/Other.amxd')}</FileRef></PatchSlot></{tag}>"
        )

    def simpler(self) -> str:
        d = self.dice
        number, rare = d.number, d.yes(0.1)
        part = (
            f"<MultiSamplePart>{self.leaf('RootKey', 60)}{self.leaf('Detune', 0)}{self.leaf('TuneScale', 100)}"
            f"{self.leaf('Panorama', 0)}{self.leaf('Volume', 1)}{self.leaf('SampleStart', 0)}{self.leaf('SampleEnd', d.randrange(9999))}"
            f'<SampleWarpProperties><IsWarped Value="false" /></SampleWarpProperties><SampleRef><FileRef>'
            f"{self.leaf('Path', d.choice(['/a/kick.wav', '/a/ä.aif']))}</FileRef></SampleRef></MultiSamplePart>"
        )
        return (
            f"<OriginalSimpler>{self.switch('On', 0.95)}<Player><MultiSampleMap><SampleParts>{part * (2 if rare else 1)}"
            f"</SampleParts></MultiSampleMap>{self.switch('Snap', 0.3)}</Player><Pitch>{self.knob('TransposeKey', number(0, -5))}"
            f"{self.knob('TransposeFine', number(0, 12))}</Pitch><Filter>{self.switch('IsOn', 0.05)}</Filter><VolumeAndPan>"
            f"{self.knob('Volume', number(-12, 0))}{self.knob('VolumeVelScale', number(0.45, 0))}<OneShotEnvelope>"
            f"{self.knob('FadeInTime', 0)}{self.knob('SustainMode', 0, 'choice')}{self.knob('FadeOutTime', number(0, 0.1))}"
            f"</OneShotEnvelope></VolumeAndPan><AuxLfos><AuxLfo.0>{self.switch('IsOn', 0.05)}</AuxLfo.0></AuxLfos><Globals>"
            f"{self.leaf('PlaybackMode', 1)}</Globals></OriginalSimpler>"
        )

    def rack(self, deep: int = 0) -> str:
        d, pads = self.dice, ""
        for k in range(d.randrange(1, 4)):
            chain = (
                self.rack(deep + 1) if deep < 2 and d.yes(0.2) else self.simpler() if d.yes(0.95) else "<Operator />"
            )
            chain += "".join(self.device(deep + 1) for _ in range(d.randrange(3)))
            pads += (
                f'<DrumBranch Id="{k}"><Name>{self.leaf("EffectiveName", d.choice(NAMES))}</Name><DeviceChain>'
                f"<MidiToAudioDeviceChain><Devices>{chain}</Devices></MidiToAudioDeviceChain></DeviceChain><BranchInfo>"
                f"{self.leaf('ReceivingNote', d.choice([0, 92, 90, 80]))}{self.leaf('SendingNote', 60)}"
                f"{self.leaf('ChokeGroup', 1 if d.yes(0.05) else 0)}</BranchInfo><MixerDevice>{self.switch('Speaker', 0.9)}"
                f"{self.knob('Volume', d.number(1, 0.5))}{self.knob('Panorama', 0)}</MixerDevice></DrumBranch>"
            )
        back = "<ReturnBranches><ReturnBranch /></ReturnBranches>" if d.yes(0.05) else "<ReturnBranches />"
        return f'<DrumGroupDevice Id="2">{self.switch("On")}<Branches>{pads}</Branches>{back}</DrumGroupDevice>'

    def device(self, deep: int = 0) -> str:
        d = self.dice
        kinds = ["eq", "utility", "compressor", "plugin", "plugin", "max", "saturator", "other"]
        kind = d.choice([*kinds, "rack"] if deep < 2 else kinds)
        if kind in ("eq", "utility"):
            return self.ours("Eq8" if kind == "eq" else "StereoGain")
        if kind == "compressor":
            return self.compressor()
        if kind == "plugin":
            return self.plugin()
        if kind == "max":
            return self.max_device()
        if kind == "rack":
            return self.rack(deep)
        if kind == "saturator":
            return f"<Saturator>{self.switch('On')}{self.knob('DryWet', d.choice([0, 9e-13, 1]))}{self.switch('PreDcFilter', 0.1)}{SATURATOR}</Saturator>"
        tag = d.choice(["Limiter", "Roar", "GlueCompressor", "Operator", "MidiArpeggiator", "Reverb", "FilterEQ3"])
        return f'<{tag} Id="5">{self.switch("On")}{self.leaf("UserName", d.choice(["", *NAMES]))}{self.knob("Gain", 1)}</{tag}>'

    # ---- clips --------------------------------------------------------------------------------------------------------

    def envelopes(self) -> str:
        if not self.dice.yes(0.15):
            return "<Envelopes><Envelopes /></Envelopes>"
        events = "".join(f'<FloatEvent Id="{k}" Time="{k}" Value="{self.dice.randrange(2)}" />' for k in range(2))
        return (
            "<Envelopes><Envelopes><ClipEnvelope><Automation><Events>"
            f"{events}</Events></Automation></ClipEnvelope></Envelopes></Envelopes>"
        )

    def clip(self, midi: bool, at: float) -> str:
        d = self.dice
        flag = lambda share: "true" if d.yes(share) else "false"  # noqa: E731
        length = d.choice([4, 8, 0.01, 3.3333333333333335])
        both = (
            f'<LomId Value="0" />{self.leaf("CurrentStart", at)}{self.leaf("CurrentEnd", at + length)}<Loop>'
            f"{self.leaf('LoopStart', d.number(0, 1))}{self.leaf('LoopEnd', d.number(4, 8, 2))}"
            f"{self.leaf('StartRelative', d.number(0, 1))}{self.leaf('LoopOn', flag(0.4))}</Loop>"
            f"{self.leaf('Name', d.choice(NAMES))}{self.leaf('Disabled', flag(0.1))}{self.envelopes()}"
        )
        if midi:
            keys = ""
            for pitch in d.sample(range(30, 90), d.randrange(4)):
                notes = "".join(
                    f'<MidiNoteEvent Time="{d.number(0, 1, 2, 3)}" Duration="{d.number(1, 0.25)}" Velocity="{d.number(100, 64)}"'
                    f' OffVelocity="64"{d.choice(["", " IsEnabled=" + quoteattr(flag(0.7))])} />'
                    for _ in range(d.randrange(5))
                )
                keys += f'<KeyTrack Id="0"><Notes>{notes}</Notes>{self.leaf("MidiKey", pitch)}</KeyTrack>'
            return f'<MidiClip Id="3" Time="{at}">{both}<Notes><KeyTracks>{keys}</KeyTracks></Notes></MidiClip>'
        bpm = d.choice([120, 120, 120, 97.3])
        marks = [
            (0.0, 0.0),
            (60.0 / bpm / 32, 1 / 32),
            *([(60.0 / bpm * 4, d.choice([4, 4, 5]))] if d.yes(0.4) else []),
        ]
        warp = "".join(f'<WarpMarker Id="{i}" SecTime="{s!r}" BeatTime="{b!r}" />' for i, (s, b) in enumerate(marks))
        edge = [d.yes(0.7), d.yes(0.7)]
        fades = "".join(
            self.leaf(f"Fade{side}Length", 0 if default else d.choice([0, 0.1, 0.0123, 0.02]))
            + self.leaf(f"IsDefaultFade{side}", str(default).lower())
            for side, default in zip(("In", "Out"), edge, strict=True)
        )
        file = d.choice(["/a/loop.wav", "/a/ünï.wav", "/a/none", "", "/a/x.y/z", "/a/loop.wav"])
        return (
            f'<AudioClip Id="3" Time="{at}">{both}{self.leaf("IsWarped", flag(0.6))}{self.leaf("WarpMode", d.choice([0, 3, 4, 6]))}'
            f"{self.leaf('PitchCoarse', d.choice([0, 0, 0, -2, 12]))}{self.leaf('PitchFine', d.choice([0, 0, 0, 13]))}"
            f"{self.leaf('SampleVolume', d.number(1, 1, 0.5))}{self.leaf('Fade', flag(0.8))}<Fades>{fades}"
            f"{self.leaf('FadeInCurveSkew', d.choice([0, 0, 0, 0.2]))}</Fades><SampleRef><FileRef>{self.leaf('Path', file)}"
            f"</FileRef></SampleRef><WarpMarkers>{warp}</WarpMarkers></AudioClip>"
        )

    # ---- tracks -------------------------------------------------------------------------------------------------------

    def automation(self) -> str:
        d, out = self.dice, ""
        for ident, kind in d.sample(self.ids, min(len(self.ids), d.randrange(5))):
            if kind == "switch":
                tag, values = "BoolEvent", ["true", "false"]
            elif kind == "choice":
                tag, values = "EnumEvent", ["0", "1", "2"]
            else:
                tag, values = "FloatEvent", ["0", "1", "0.5", "0.25", "3", d.number()]
            if d.yes(0.2):
                values = values[:1]  # it never moves
            beats = sorted(d.choice([0, 1, 1, 2, 4.001, 4, 8.5, 16]) for _ in range(d.randrange(5)))
            events = "".join(
                f'<{tag} Id="{k}" Time="{beat}" Value="{d.choice(values)}" />'
                for k, beat in enumerate([-63072000, *beats])
            )
            where = self.leaf("PointeeId", ident)
            out += f'<AutomationEnvelope Id="1"><EnvelopeTarget>{where}</EnvelopeTarget><Automation><Events>{events}</Events></Automation></AutomationEnvelope>'
        return f"<AutomationEnvelopes><Envelopes>{out}</Envelopes></AutomationEnvelopes>"

    def track(self, tag: str, ident: int, returns: int) -> str:
        d = self.dice
        self.ids = []
        sends = "".join(
            f'<TrackSendHolder Id="{k}">{self.knob("Send", d.number(0.0003162277571, 1, 0.5))}</TrackSendHolder>'
            for k in range(returns)
        )
        tempo = f"{self.knob('Tempo', 120)}<TimeSignature>{self.knob('Numerator', 201, 'choice')}</TimeSignature>"
        mixer = (
            f"<Mixer>{self.switch('Speaker', 0.9)}<Sends>{sends}</Sends>{self.knob('Volume', d.number(1, 0.5))}"
            f"{self.knob('Pan', d.choice([0, 0, -0.5]))}{self.knob('SplitStereoPanL', -1) if d.yes(0.1) else ''}"
            f"{tempo if tag == 'MainTrack' else ''}</Mixer>"
        )
        midi, at, clips = tag == "MidiTrack", 0.0, ""
        for _ in range(d.randrange(4) if tag in ("AudioTrack", "MidiTrack") else 0):
            at += d.choice([0, 4, 1.5, 8])
            clips += self.clip(midi, at)
        lane = f"<ArrangerAutomation><Events>{clips}</Events></ArrangerAutomation>"
        lane = f"<ClipTimeable>{lane}</ClipTimeable>" if midi else f"<Sample>{lane}</Sample>"
        devices = "\n\t".join(self.device() for _ in range(d.randrange(4)))
        out = d.choice(
            ["AudioOut/Main", "AudioOut/Main", "AudioOut/GroupTrack", "AudioOut/Track.2/TrackIn", "AudioOut/None"]
        )
        into = d.choice(["AudioIn/External/S0", "AudioIn/Track.1/PostFxOut", "AudioIn/Track.1/TrackIn"])
        chain = (
            f"<DeviceChain>{mixer}<AudioInputRouting>{self.leaf('Target', into)}</AudioInputRouting><AudioOutputRouting>"
            f"{self.leaf('Target', out)}</AudioOutputRouting><MainSequencer>{self.leaf('MonitoringEnum', d.choice([1, 2]))}{lane}"
            f"</MainSequencer><DeviceChain><Devices>\n\t{devices}\n</Devices></DeviceChain></DeviceChain>"
        )
        return (
            f'<{tag} Id="{ident}" SelectedToolPanel="3"><TakeCounter Value="{d.randrange(99)}" /><LastSelectedClip_1 Value="-1" />'
            f"<Name>{self.leaf('EffectiveName', d.choice(NAMES) + str(ident))}</Name>"
            f"{self.leaf('TrackGroupId', d.choice([-1, -1, 3]))}<TrackDelay>{self.leaf('Value', 5 if d.yes(0.05) else 0)}</TrackDelay>"
            f"{self.leaf('Freeze', 'true' if d.yes(0.05) else 'false')}{self.automation()}{chain}</{tag}>\n\t\t"
        )

    def xml(self) -> str:
        d = self.dice
        tags = [d.choice(["AudioTrack", "AudioTrack", "MidiTrack", "GroupTrack"]) for _ in range(d.randrange(1, 6))]
        returns = d.randrange(3)
        tags += ["ReturnTrack"] * returns
        tracks = "".join(self.track(tag, i + 1, returns) for i, tag in enumerate(tags))
        before = "".join(f'<SendPreBool Id="{k}" Value="{d.choice(["true", "false"])}" />' for k in range(returns))
        main = self.track("MainTrack", 0, 0) if d.yes(0.95) else ""
        return (
            '<?xml version="1.0" encoding="UTF-8"?>\n<Ableton MajorVersion="5" Creator="Ableton Live 12.4"><LiveSet>\n\t'
            f'<NextPointeeId Value="{self.next + 1}" /><Tracks>{tracks}</Tracks>{main}<SendsPre>{before}</SendsPre>'
            "</LiveSet></Ableton>"
        )


def write(file: Path, seed: int, odd: float = 0.0) -> Path:
    xml = Set(seed, odd).xml().encode()
    file.write_bytes(gzip.compress(xml, mtime=0) if seed % 2 else xml)
    return file
