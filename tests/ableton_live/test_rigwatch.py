"""zpkt.ableton_live.sysprompts and zpkt.ableton_live.rigwatch against fakes: no osascript, hs, Keychain, ntfy or Live runs here."""

from __future__ import annotations

import json
import subprocess

import pytest

from zpkt.ableton_live import rig, rig_cli, rigwatch, session, sysprompts, ui
from zpkt.ableton_live.session import Guard
from zpkt.ableton_live.transport import MockTransport

# ---------------------------------------------------------------- the detector


@pytest.mark.parametrize("owner", sysprompts.PROMPT_AGENTS)
def test_each_prompt_agent_is_a_system_prompt(monkeypatch, owner):
    monkeypatch.setattr(sysprompts, "_read", lambda: f"front={owner}\nsystem|{owner}|Allow it? Don't Allow")
    front, prompts = sysprompts.scan()
    assert front == owner
    assert prompts == [sysprompts.Prompt(owner, "Allow it? Don't Allow", "system")]


def test_an_app_alert_in_front_of_live_and_wrapped_text(monkeypatch):
    listing = (
        "front=Calendar\n"
        "system|UserNotificationCenter|“Live” would like to find devices\non your local network.\n"
        "app|Calendar|Allow “Calendar” to use your current location?"
    )
    monkeypatch.setattr(sysprompts, "_read", lambda: listing)
    front, prompts = sysprompts.scan()
    assert front == "Calendar"
    assert [p.kind for p in prompts] == ["system", "app"]
    assert prompts[0].text == "“Live” would like to find devices on your local network."
    assert "Calendar: Allow" in str(prompts[1])


def test_a_clean_screen_and_the_script_names_every_agent(monkeypatch):
    assert sysprompts.open_prompts() == []  # tests/conftest.py: an empty screen
    script = sysprompts._script()
    assert all(f'"{a}"' in script for a in sysprompts.PROMPT_AGENTS)
    assert "click" not in script and "keystroke" not in script and "perform" not in script  # read-only


def test_an_unreadable_screen_is_no_prompt_for_open_prompts(monkeypatch):
    def hung():
        raise ui.UiError("osascript did not finish in 20 s")

    monkeypatch.setattr(sysprompts, "_read", hung)
    assert sysprompts.open_prompts() == []
    with pytest.raises(ui.UiError):
        sysprompts.scan()


def test_session_check_stops_on_a_prompt(monkeypatch):
    monkeypatch.setattr(ui, "dialogs", lambda: 0)
    monkeypatch.setattr(ui, "front_title", lambda: "test_set")
    monkeypatch.setattr(
        sysprompts, "_read", lambda: "front=SecurityAgent\nsystem|SecurityAgent|Live wants to make changes"
    )
    with pytest.raises(Guard, match="render:start: 1 foreign prompt.*SecurityAgent: Live wants to make changes"):
        session.check(MockTransport(), "render:start")


def test_rig_check_says_a_prompt_needs_a_person(monkeypatch):
    monkeypatch.setattr(rig, "_check", lambda client, play: rig.Health(live_running=True, lom=True))
    monkeypatch.setattr(
        sysprompts, "_read", lambda: "front=Live\nsystem|CoreServicesUIAgent|downloaded from the Internet"
    )
    h = rig.check(play=False)
    assert h.needs == "you" and "CoreServicesUIAgent" in h.problems[0]


# ---------------------------------------------------------------- the supervisor probes


class FakeRun:
    def __init__(self, answers):
        self.answers, self.calls = answers, []

    def __call__(self, argv, **kw):
        self.calls.append((argv, kw))
        answer = self.answers[argv[0]]
        if isinstance(answer, BaseException):
            raise answer
        return subprocess.CompletedProcess(argv, answer[0], answer[1], answer[2] if len(answer) > 2 else "")


def test_probes_answer(monkeypatch):
    monkeypatch.setattr(rigwatch.shutil, "which", lambda name: "/opt/hs")
    run = FakeRun({"hs": (0, "-- Loading extension: x\n42\n"), "osascript": (0, "42\n")})
    probes = rigwatch.probe_supervisors(timeout=3, run=run)
    assert [(p.name, p.ok) for p in probes] == [("hammerspoon", True), ("osascript", True)]
    assert all(kw["timeout"] == 3 for _, kw in run.calls)  # every probe has a hard timeout


def test_probes_report_hangs_and_errors_without_killing(monkeypatch):
    monkeypatch.setattr(rigwatch.shutil, "which", lambda name: "/opt/hs")
    run = FakeRun(
        {
            "hs": (69, "", "error: ipc port is no longer valid"),
            "osascript": subprocess.TimeoutExpired(["osascript"], 3),
        }
    )
    hs, osa = rigwatch.probe_supervisors(timeout=3, run=run)
    assert hs.ok is False and "ipc port is no longer valid" in hs.detail
    assert osa.ok is False and "hung" in osa.detail
    assert [argv[0] for argv, _ in run.calls] == ["hs", "osascript"]  # nothing else ran (no kill)


def test_no_hammerspoon_is_not_a_problem(monkeypatch):
    monkeypatch.setattr(rigwatch.shutil, "which", lambda name: None)
    probes = rigwatch.probe_supervisors(run=FakeRun({"osascript": (0, "42")}))
    assert probes[0].ok is None and probes[1].ok is True


# ---------------------------------------------------------------- Live's log


def test_audio_log_since_the_last_run(tmp_path, monkeypatch):
    log = tmp_path / "Log.txt"
    log.write_text("2026-11-30T01:00:00.0: info: Live App: Begin Init\n")
    monkeypatch.setattr(rig, "_log", lambda: log)
    hits, offset = rigwatch.audio_log(None)
    assert hits == []
    with log.open("a") as f:
        f.write("2026-11-30T01:01:00.0: info: Internal Error: From 5 to Audio queue timeout\n")
    hits, offset2 = rigwatch.audio_log(offset)
    assert len(hits) == 1 and "Audio queue timeout" in hits[0] and offset2 > offset
    assert rigwatch.audio_log(offset2)[0] == []
    log.write_text("2026-11-30T02:00:00.0: info: Message Box: Audio is disabled. Please choose\n")  # a new log
    assert len(rigwatch.audio_log(offset2)[0]) == 1


# ---------------------------------------------------------------- one run

TOPIC = "secret-topic-abc123"


class World:
    """Fakes for everything a run touches."""

    def __init__(self, tmp_path, *, health=None, prompts=(), probes=None, hits=(), topic=TOPIC):
        self.sent, self.answered, self.now = [], [], 1_000_000.0
        self.paths = rigwatch.Paths(flag=tmp_path / "working-on-music", status_dir=tmp_path / "logs")
        self.health = health or rig.Health(live_running=True, lom=True)
        self.prompts, self.hits = list(prompts), list(hits)
        self.deps = rigwatch.Deps(
            check=lambda: self.health,
            prompts=lambda: self.prompts,
            supervisors=lambda: probes or [rigwatch.Probe("osascript", True)],
            audio_log=lambda offset: (self.hits, 10),
            topic=lambda: topic,
            send=lambda t, title, body: self.sent.append((t, title, body)),
            answer=lambda report: self.answered.append(report),
            holder=lambda: {},
            clock=lambda: self.now,
            repair_device=self.repair,
        )
        self.repairs = 0
        self.repair_works = True

    def repair(self, report):
        self.repairs += 1
        if self.repair_works:
            report.step("set Live's audio output to Mac mini Speakers")
            self.health = rig.Health(live_running=True, lom=True, device="Mac mini Speakers")
        return self.repair_works

    def run(self, **kw):
        return rigwatch.run_once(paths=self.paths, deps=self.deps, **kw)


def test_a_healthy_rig_pages_nothing(tmp_path):
    w = World(tmp_path)
    status = w.run()
    assert status["ok"] is True and w.sent == [] and status["page_note"] == "nothing new to page"
    assert json.loads(w.paths.status.read_text())["ok"] is True
    assert len(w.paths.history.read_text().splitlines()) == 1


def test_a_new_problem_pages_once_an_hour(tmp_path):
    w = World(tmp_path, health=rig.Health(live_running=False, problems=["Live is not running"], needs="restart"))
    assert w.run()["paged"] is True and len(w.sent) == 1
    w.now += 600
    assert w.run()["paged"] is False and len(w.sent) == 1  # the same problem, within the hour
    w.prompts = [sysprompts.Prompt("UserNotificationCenter", "Allow?", "system")]
    status = w.run()
    assert len(w.sent) == 2 and status["new"] == ["prompt:foreign prompt: UserNotificationCenter: Allow?"]
    assert "Live is closed" in w.sent[0][1] and "Live is closed" not in w.sent[1][1] + w.sent[1][2]  # only the new one
    w.now += 3600
    w.run()
    assert len(w.sent) == 3  # still there an hour later: paged again


def test_counts_do_not_make_a_problem_new(tmp_path):
    w = World(tmp_path, hits=["2026-11-30T01:00:00.0: Audio queue timeout"])
    w.run()
    w.hits = ["2026-11-30T01:00:00.0: Audio queue timeout"] * 3 + ["2026-11-30T01:02:07.5: Audio queue timeout"]
    w.now += 120
    w.run()
    assert len(w.sent) == 1


def test_the_music_flag_skips_everything(tmp_path):
    w = World(tmp_path, health=rig.Health(problems=["Live is not running"], needs="restart"))
    w.paths.flag.write_text("")
    w.deps.check = lambda: pytest.fail("checked while Anthony works on music")
    status = w.run()
    assert "working on music" in status["skipped"] and w.sent == []
    assert "working on music" in json.loads(w.paths.status.read_text())["skipped"]


def test_the_topic_never_reaches_the_status_files(tmp_path):
    w = World(tmp_path, health=rig.Health(problems=["Live is not running"], needs="restart"))

    def failing(topic, title, body):
        raise OSError(f"cannot reach https://ntfy.sh/{topic}")

    w.deps.send = failing
    status = w.run()
    assert status["paged"] is False and "***" in status["page_note"]
    w.deps.send = lambda t, title, body: w.sent.append(t)
    w.run()
    assert w.sent == [TOPIC]  # paged on the next run, since the failed page was not recorded as sent
    for path in w.paths.status_dir.iterdir():
        assert TOPIC not in path.read_text(), path


def test_no_topic_says_so(tmp_path):
    w = World(tmp_path, health=rig.Health(problems=["Live is not running"]), topic=None)
    assert "no ntfy topic" in w.run()["page_note"] and w.sent == []


def test_a_failing_look_is_a_problem_not_a_crash(tmp_path):
    w = World(tmp_path)

    def broken():
        raise RuntimeError("boom")

    w.deps.supervisors = broken
    status = w.run()
    assert status["problems"][0]["kind"] == "watch" and "boom" in status["problems"][0]["text"]


def test_hung_supervisors_are_problems(tmp_path):
    w = World(tmp_path, probes=[rigwatch.Probe("hammerspoon", False, 10.0, "no answer in 10 s (hung)")])
    status = w.run()
    assert status["problems"][0]["kind"] == "supervisor" and len(w.sent) == 1


# ---------------------------------------------------------------- the opt-in answer

DIALOG = rig.Health(live_running=True, lom=False, dialogs=1, problems=["Live shows 1 dialog(s)"], needs="soft")


@pytest.mark.parametrize(
    "message, answer_safe, prompts, answered",
    [
        ("Audio is disabled. Please choose an audio output device in the Audio Settings.", True, [], True),
        ("Do you want to replace the file?", True, [], True),
        ("Audio is disabled. Please choose an audio output device.", False, [], False),  # off by default
        ("Would you like to recover your work?", True, [], False),  # never the recover offer
        (None, True, [], False),  # a box nobody read
        ("Audio is disabled.", True, [sysprompts.Prompt("SecurityAgent", "x", "system")], False),
    ],
)
def test_answers_only_plain_boxes_when_asked(tmp_path, message, answer_safe, prompts, answered):
    health = rig.Health(**{**DIALOG.as_dict(), "last_message": message})
    w = World(tmp_path, health=health, prompts=prompts)
    status = w.run(answer_safe=answer_safe)
    assert bool(w.answered) is answered
    assert status["answer"]["asked"] is answer_safe


def test_cli_watch_runs_once(monkeypatch, capsys):
    monkeypatch.setenv("ZPKT_UI_TIMEOUT", "30")  # the command sets a default; keep it out of the other tests
    seen = {}

    def run_once(answer_safe, repair=True):
        seen["answer_safe"] = answer_safe
        return {"skipped": "working on music"}

    monkeypatch.setattr(rigwatch, "run_once", run_once)
    from typer.testing import CliRunner

    result = CliRunner().invoke(rig_cli.app, ["watch"])
    assert result.exit_code == 0 and "skipped" in result.output and seen == {"answer_safe": False}


SILENT = "Live has no audio output device (it is silent): `zpkt ableton_live rig output NAME`"
DISABLED = "2026-11-30T16:04:16.7: info: Message Box: Audio is disabled. Please choose an audio output device"


def _silent():
    return rig.Health(live_running=True, lom=True, device=rig.NO_DEVICE, problems=[SILENT], needs="soft")


def test_no_audio_device_is_repaired_and_not_paged(tmp_path):
    w = World(tmp_path, health=_silent(), hits=[DISABLED])
    status = w.run()
    assert w.repairs == 1 and status["repair"]["ok"] is True and "Mac mini Speakers" in status["repair"]["steps"][0]
    assert status["ok"] is True and w.sent == []


def test_a_repair_that_fails_is_paged_as_zpkts(tmp_path):
    w = World(tmp_path, health=_silent(), hits=[DISABLED])
    w.repair_works = False
    status = w.run()
    assert status["repair"]["ok"] is False and len(w.sent) == 1
    assert w.sent[0][1] == "zpkt: Live has no sound" and "couldn't" in w.sent[0][2]  # Mossy shares the topic


def test_no_repair_while_a_prompt_is_up_or_live_is_held_or_asked_not_to(tmp_path):
    w = World(tmp_path, health=_silent(), prompts=[sysprompts.Prompt("SecurityAgent", "Allow?", "system")])
    assert "prompt" in w.run()["repair"]["skipped"] and w.repairs == 0
    w = World(tmp_path / "b", health=_silent())
    w.deps.holder = lambda: {"what": "render"}
    assert "held" in w.run()["repair"]["skipped"] and w.repairs == 0
    w = World(tmp_path / "c", health=_silent())
    w.run(repair=False)
    assert w.repairs == 0 and len(w.sent) == 1
