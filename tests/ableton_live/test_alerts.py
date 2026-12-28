"""zpkt.ableton_live.alerts: what the phone says for each problem the watchdog finds. Nothing here reaches ntfy or Live.

The problems come from the real rig.check with its parts faked, so a problem whose text changes in rig.py and loses
its own words here fails a test instead of reaching the phone as "a check didn't finish"."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from zpkt.ableton_live import alerts, hold, rig, rigwatch, sysprompts
from zpkt.ableton_live.rigwatch import Problem

README = Path(alerts.__file__).with_name("README.md")
HEALTHY = "x: info: Live App: Begin Init\nx: info: Audio In Out: Output Device: Mac mini Speakers (0 In, 2 Out)\n"
NO_DEVICE = HEALTHY + "x: info: Audio In Out: Output Device: No Device\n"
RESET = alerts.command("reset")


class Lom:
    def __init__(self, answers=True, recording=False, renders=0):
        self.answers, self.recording, self.renders = answers, recording, renders

    def run(self, code):
        if not self.answers:
            raise rig.LiveError("silent")
        if code == "result = 1":
            return 1
        return {"playing": False, "recording": self.recording, "render_tracks": self.renders}


@pytest.fixture
def world(monkeypatch, tmp_path):
    """phone(...): the (title, body) that this rig pushes in `looks` looks two minutes apart, or None."""
    log = tmp_path / "Log.txt"

    def phone(
        *, running=True, audio=True, dialogs=0, device_log=HEALTHY, undone=0, lom=None, prompts=(), probes=(), hits=(),
        busy=None, repair=False, looks=2, **options,
    ):  # fmt: skip
        log.write_text(device_log)
        monkeypatch.setattr(rig, "_log", lambda: log)
        monkeypatch.setattr(rig, "live_running", lambda: running)
        monkeypatch.setattr(rig, "system_audio_ok", lambda timeout=5.0: audio)
        monkeypatch.setattr(rig, "open_dialogs", lambda: dialogs)
        monkeypatch.setattr(rig, "set_window", lambda: "song")
        monkeypatch.setattr(hold, "holder", lambda: busy or {})
        monkeypatch.setattr(hold, "pending", lambda: [{}] * undone)
        sent, clock = [], iter(range(0, 120 * looks, 120))
        deps = rigwatch.Deps(
            check=lambda: rig.check(lom or Lom(), play=False),
            prompts=lambda: list(prompts),
            supervisors=lambda: list(probes),
            audio_log=lambda offset: (list(hits), 10),
            topic=lambda: "topic",
            send=lambda topic, title, body: sent.append((title, body)),
            answer=lambda report: report.step("answered Live's message with return"),
            holder=lambda: busy or {},
            repair_device=lambda report: repair,
            clock=lambda: float(next(clock)),
        )
        folder = tmp_path / f"run-{len(list(tmp_path.iterdir()))}"
        for _ in range(looks):
            rigwatch.run_once(paths=rigwatch.Paths(flag=tmp_path / "none", status_dir=folder), deps=deps, **options)
        assert len(sent) <= 1
        return sent[0] if sent else None

    return phone


SILENT = Lom(answers=False)
TIMEOUT = "2026-11-30T01:00:00.0: info: Internal Error: From 5 to Audio queue timeout"
LOST = "2026-11-30T01:00:00.0: info: Audio In Out: Output Device: No Device"
ASKS = sysprompts.Prompt("SecurityAgent", "Live wants to make changes", "system")
CALENDAR = sysprompts.Prompt("Calendar", "Allow Calendar to use your current location?", "app")
STUCK = [rigwatch.Probe("hammerspoon", False, 10, "no answer in 10 s (hung)")]
HUNG = [rigwatch.Probe("osascript", False, 10, "no answer in 10 s (hung)")]

# what is wrong -> the alert's title, and words its body must hold
CASES = {
    "closed": ({"running": False}, "Live is closed", RESET),
    "closed, and the Mac is silent": ({"running": False, "audio": False}, "Live is closed", RESET),
    "a dialog": ({"dialogs": 1}, "Live is waiting for your answer", "answer it in Live on the Mac's screen"),
    "a dialog that wedges Live": ({"dialogs": 1, "lom": SILENT}, "Live is waiting for your answer", "answer it"),
    "a frozen Live": ({"lom": SILENT}, "Live isn't responding", RESET),
    "no output device": ({"device_log": NO_DEVICE}, "Live has no sound", "Mac mini Speakers"),
    "no output device, seen in the log too": (
        {"device_log": NO_DEVICE, "hits": [LOST]},
        "Live has no sound",
        "zpkt tried to fix it and couldn't",
    ),
    "no output device while a job runs": (
        {"device_log": NO_DEVICE, "busy": {"what": "render"}},
        "Live has no sound",
        "zpkt will fix this itself",
    ),
    "the Mac is silent": ({"audio": False}, "the Mac couldn't play a test sound", "TV that's off"),
    "the sound stalled": ({"hits": [TIMEOUT]}, "Live's sound stalled", alerts.command("check")),
    "the sound came back": ({"hits": [LOST]}, "Live lost its sound, but it's back", "Nothing to fix"),
    "recording": ({"lom": Lom(recording=True)}, "recording is on in Live", RESET),
    "an interrupted render": (
        {"lom": Lom(recording=True, renders=1), "undone": 1},
        "a zpkt job stopped halfway",
        "deletes any track named Render",
    ),
    "a macOS prompt": ({"prompts": [ASKS]}, "your Mac is asking you a question", "Live wants to make changes"),
    "an app's prompt": ({"prompts": [CALENDAR]}, "Calendar is asking you a question", "current location"),
    "Hammerspoon": ({"probes": STUCK}, "Hammerspoon isn't answering", "open -a Hammerspoon"),
    "osascript": ({"probes": HUNG}, "menu clicks are stuck on your Mac", "killall osascript"),
    "an answered dialog": (
        {"dialogs": 1, "answer_safe": True, "device_log": HEALTHY + "x: info: Message Box: All done.\n"},
        "Live asked a question, and zpkt closed it",
        "Nothing to do",
    ),
}


@pytest.mark.parametrize("case", CASES)
def test_each_problem_says_what_happened_and_what_to_do(world, case):
    options, title, words = CASES[case]
    said_title, body = world(**options)
    assert said_title == f"zpkt: {title}"
    assert words in body


@pytest.mark.parametrize("case", CASES)
def test_an_alert_reads_plainly(world, case):
    options, title, _ = CASES[case]
    _, body = world(**options)
    for unknown in ("README", "unbook", "osascript does", "Remote Script", "supervisor", "foreign", "transport", "LOM"):
        assert unknown not in title + body
    prose = [line for line in body.splitlines() if "/zpkt " not in line and not line.startswith(("killall", "It says"))]
    for sentence in re.split(r"(?<=[.?:])\s+", " ".join(prose)):
        assert len(sentence.split()) <= 15, sentence


@pytest.mark.parametrize("case", CASES)
def test_the_readme_has_a_row_for_the_alert(case):
    title = CASES[case][1].replace("Calendar", "your Mac")
    assert f"| {title[0].upper()}{title[1:]} |" in README.read_text()


def test_a_check_that_fails_can_be_ignored_once(monkeypatch):
    for kind, text in (("watch", "the log look failed (OSError: x)"), ("rig", "the check itself failed (OSError: x)")):
        title, body = alerts.message([Problem(kind, text)], alerts.Look(rig.Health(live_running=True)))
        assert title == "zpkt: a check on Live didn't finish" and "ignore this once" in body
        assert "OSError" not in body  # the detail is in watch.json


def test_several_causes_are_numbered_in_the_order_to_fix_them(world):
    title, body = world(running=False, probes=STUCK)
    assert title == "zpkt: Hammerspoon isn't answering (+1 more)"  # a reset needs it
    assert body.index("1. Hammerspoon") < body.index("2. Live is closed") and "in order" in body


@pytest.mark.parametrize("lom", [SILENT, Lom(recording=True, renders=1)])
def test_a_running_zpkt_job_sends_nothing(world, lom):
    assert world(lom=lom, busy={"what": "render"}, looks=3) is None


@pytest.mark.parametrize("wrong", [{"dialogs": 1}, {"dialogs": 1, "lom": SILENT}, {"lom": SILENT}])
def test_what_an_export_also_looks_like_waits_for_a_second_look(world, wrong):
    assert world(**wrong, looks=1) is None
    assert world(**wrong, looks=2) is not None


def test_only_two_looks_in_a_row_count(tmp_path):
    """Found, gone, found again: two exports, not one problem. A pause for making music starts the count again too."""
    sent, now = [], iter(range(0, 9999, 120))
    frozen = rig.Health(live_running=True, problems=["Live does not answer zpkt.ableton_live"])
    looks = iter([frozen, rig.Health(live_running=True, lom=True), frozen, frozen, frozen])
    paths = rigwatch.Paths(flag=tmp_path / "flag", status_dir=tmp_path / "logs")
    deps = rigwatch.Deps(
        check=lambda: next(looks),
        prompts=lambda: [],
        supervisors=lambda: [],
        audio_log=lambda offset: ([], 0),
        topic=lambda: "topic",
        send=lambda topic, title, body: sent.append(title),
        holder=lambda: {},
        clock=lambda: float(next(now)),
    )
    first = rigwatch.run_once(paths=paths, deps=deps)
    assert first["quiet"] == ["rig:Live does not answer zpkt.ableton_live"] and first["ok"] is False
    rigwatch.run_once(paths=paths, deps=deps)
    rigwatch.run_once(paths=paths, deps=deps)
    paths.flag.write_text("")
    rigwatch.run_once(paths=paths, deps=deps)
    paths.flag.unlink()
    rigwatch.run_once(paths=paths, deps=deps)
    assert sent == []
    rigwatch.run_once(paths=paths, deps=deps)
    assert sent == ["zpkt: Live isn't responding"]


def test_a_running_job_does_not_ride_along_with_a_real_problem(world):
    title, body = world(lom=SILENT, busy={"what": "render"}, probes=STUCK)
    assert title == "zpkt: Hammerspoon isn't answering" and "2." not in body


def test_no_alert_sends_him_past_an_open_question_or_a_running_job():
    down = [Problem("rig", "Live does not answer zpkt.ableton_live (its Remote Script is silent)")]
    health = rig.Health(live_running=True)
    assert alerts.message(down, alerts.Look(health, asking=True))[1].startswith("First answer the question")
    assert alerts.message(down, alerts.Look(health, busy=True))[1].startswith("First let zpkt's running job end")


def test_no_sound_waits_for_the_question_that_blocks_the_repair(world):
    title, body = world(device_log=NO_DEVICE, prompts=[ASKS])
    assert title == "zpkt: your Mac is asking you a question (+1 more)"
    assert "zpkt will fix this itself once the question on your Mac is answered" in body


def test_the_command_is_the_full_path_from_home(monkeypatch):
    monkeypatch.setattr(alerts.sys, "prefix", str(Path.home() / "code" / "zpkt" / ".venv"))
    assert alerts.command("reset") == "~/code/zpkt/.venv/bin/zpkt ableton_live rig reset"
    monkeypatch.setattr(alerts.sys, "prefix", "/opt/my zpkt/.venv")
    assert alerts.command("check") == "'/opt/my zpkt/.venv/bin/zpkt' ableton_live rig check"


def test_the_words_do_not_change_when_a_problem_repeats():
    """watch-state.json holds keys made from a problem's own text: rewording an alert must not make it new."""
    p = Problem("rig", "Live does not answer zpkt.ableton_live (its Remote Script is silent)")
    assert p.key == "rig:Live does not answer zpkt.ableton_live (its Remote Script is silent)"
    assert rigwatch.new_problems([p], {p.key: 0.0}, 600.0) == []


def test_a_long_prompt_fits_in_one_notification():
    prompts = [Problem("prompt", f"foreign prompt: App{n}: " + "word " * 200) for n in range(9)]
    assert len(alerts.message(prompts, alerts.Look(asking=True))[1]) <= alerts.MAX_BODY
