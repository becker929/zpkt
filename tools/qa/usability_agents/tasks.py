"""End-to-end musical user tasks (plain human language) with objective server/DOM verifiers.

Every task prompt is written strictly as a real musician would phrase it — zero CSS selectors,
zero DOM IDs, zero internal route names, and zero UI navigation hints. Objective verifiers
check ground-truth server endpoints (`/daw/chat/*`) and live DOM state independently of what
the agent claims in `done(...)`.
"""

from __future__ import annotations

import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

ApiGetFn = Callable[[str], tuple[int, dict[str, Any]]]
ApiPostFn = Callable[[str, dict[str, Any]], tuple[int, dict[str, Any]]]
DomProbeFn = Callable[[], dict[str, Any]]


@dataclass
class VerificationResult:
    """Objective pass/fail judgment from a task verifier."""

    passed: bool
    reason: str
    checks: dict[str, bool] = field(default_factory=dict)
    details: dict[str, Any] = field(default_factory=dict)


@dataclass
class VerifyContext:
    """Inputs supplied to a task verifier (supports both live server/CDP and mocked tests)."""

    api_get: ApiGetFn
    api_post: ApiPostFn
    dom_probe: DomProbeFn
    baseline: dict[str, Any] = field(default_factory=dict)
    history: list[dict[str, Any]] = field(default_factory=list)
    params: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class UsabilityTask:
    """One end-to-end musical task in the weaker-model usability suite."""

    id: str
    title: str
    category: str
    goal_template: str
    optimal_steps: int
    verifier: Callable[[VerifyContext], VerificationResult]
    setup_note: str = ""

    def render_goal(self, params: dict[str, str] | None = None) -> str:
        merged = {
            "ref_path": "/tmp/reference.wav",
            "song_a": "qa_song",
            "song_b": "qa_song_b",
        }
        if params:
            merged.update(params)
        return self.goal_template.format(**merged)


# Objective live DOM probe used ONLY by verifiers (never shown to the agent)
_DOM_PROBE_JS = r"""(() => {
  const songEl = document.getElementById('song');
  const activeSong = songEl ? String(songEl.value || '') : '';
  const tabWhole = document.getElementById('tab-whole');
  const activeTab = tabWhole && tabWhole.getAttribute('aria-selected') === 'true' ? 'whole' : 'chat';
  const tlclip = document.getElementById('tlclip');
  const clipOpen = Boolean(tlclip && !tlclip.hidden && (tlclip.innerText || '').trim().length > 0);
  const clipTitle = clipOpen ? String((tlclip.querySelector('.cn b') || tlclip).innerText || '').trim() : '';
  const openTake = document.querySelector('#list section.take');
  const cardKeys = openTake
    ? [...openTake.querySelectorAll('.keys button.key')].map(b => ({
        key: b.dataset.key || '',
        label: (b.innerText || '').trim(),
        pressed: b.getAttribute('aria-pressed') === 'true',
        disabled: Boolean(b.disabled),
      }))
    : [];
  const saidMessages = [...document.querySelectorAll('#list .said')].map(e => (e.innerText || '').trim());
  const replyMessages = [...document.querySelectorAll('#list .reply')].map(e => (e.innerText || '').trim());
  const openDialogs = [...document.querySelectorAll('dialog[open]')].map(d => d.id || 'dialog');
  const refBtn = document.getElementById('ref-btn');
  const refAttachedBadge = Boolean(refBtn && refBtn.classList.contains('on'));
  return {
    active_song: activeSong,
    active_tab: activeTab,
    clip_open: clipOpen,
    clip_title: clipTitle,
    card_keys: cardKeys,
    said_messages: saidMessages,
    reply_messages: replyMessages,
    open_dialogs: openDialogs,
    ref_attached_badge: refAttachedBadge,
    list_children: document.getElementById('list') ? document.getElementById('list').children.length : 0,
  };
})()"""


def probe_live_dom(cdp: Any) -> dict[str, Any]:
    """Read objective DOM state for verifiers (never fed to the agent)."""
    res = cdp.evaluate(_DOM_PROBE_JS, await_promise=False, timeout=10.0)
    return res if isinstance(res, dict) else {}


def capture_baseline(api_get: ApiGetFn, api_post: ApiPostFn, dom_probe: DomProbeFn) -> dict[str, Any]:
    """Capture ground-truth pre-task state for before/after comparisons."""
    dom = dom_probe()
    active_song = str(dom.get("active_song") or "")
    _, songs_res = api_get("/daw/chat/songs.json")
    songs = list(songs_res.get("songs") or [])
    if not active_song and songs:
        active_song = str(songs[0])

    takes: list[dict[str, Any]] = []
    if active_song:
        _, open_res = api_post("/daw/chat/open", {"song": active_song})
        takes = list(open_res.get("takes") or [])

    last_take = takes[-1] if takes else {}
    whole_rev = ""
    versions: list[dict[str, Any]] = []
    if active_song:
        q = urllib.parse.quote(active_song)
        _, whole_res = api_get(f"/daw/chat/whole?song={q}&had=")
        whole_rev = str(whole_res.get("rev") or "")
        _, ver_res = api_get(f"/daw/chat/versions?song={q}")
        versions = list(ver_res.get("versions") or [])

    return {
        "active_song": active_song,
        "songs": songs,
        "takes_count": len(takes),
        "last_take_id": int(last_take.get("id") or 0),
        "last_take_used": str(last_take.get("used") or ""),
        "last_take_picked": bool(last_take.get("picked", False)),
        "whole_rev": whole_rev,
        "versions_count": len(versions),
        "said_count": len(dom.get("said_messages") or []),
    }


def _active_song(ctx: VerifyContext) -> str:
    dom = ctx.dom_probe()
    return str(dom.get("active_song") or ctx.baseline.get("active_song") or ctx.params.get("song_a") or "")


def _new_takes_since_baseline(open_res: dict[str, Any], baseline: dict[str, Any]) -> list[dict[str, Any]]:
    takes = list(open_res.get("takes") or [])
    base_id = int(baseline.get("last_take_id") or 0)
    base_count = int(baseline.get("takes_count") or 0)
    newer = [t for t in takes if int(t.get("id") or 0) > base_id]
    if newer:
        return newer
    if len(takes) > base_count:
        return takes[base_count:]
    return []


def _history_texts(history: list[dict[str, Any]]) -> list[str]:
    texts: list[str] = []
    for step in history:
        act = step.get("action") or {}
        if act.get("kind") == "type" and act.get("text"):
            texts.append(str(act["text"]).lower())
        lbl = step.get("target_label")
        if lbl:
            texts.append(str(lbl).lower())
    return texts


# ---- 8 objective task verifiers ------------------------------------------------------------------


def _verify_create_song(ctx: VerifyContext) -> VerificationResult:
    target = ctx.params.get("new_song_name", "Midnight")
    target_lo = target.lower()
    code, songs_res = ctx.api_get("/daw/chat/songs.json")
    songs = [str(s) for s in (songs_res.get("songs") or [])]
    matched = next((s for s in songs if s.lower() == target_lo), None)
    checks: dict[str, bool] = {"song_created": code == 200 and matched is not None}
    details: dict[str, Any] = {"songs": songs, "matched": matched}

    if not matched:
        return VerificationResult(
            passed=False,
            reason=f"Song {target!r} was not found on server (songs={songs})",
            checks=checks,
            details=details,
        )

    ocode, open_res = ctx.api_post("/daw/chat/open", {"song": matched})
    tempo = float((open_res.get("song") or {}).get("tempo") or 0.0)
    tempo_ok = ocode == 200 and abs(tempo - 126.0) <= 0.5
    checks["tempo_126"] = tempo_ok
    details["tempo"] = tempo

    q = urllib.parse.quote(matched)
    wcode, whole_res = ctx.api_get(f"/daw/chat/whole?song={q}&had=")
    track_names = {str(t.get("name", "")).lower() for t in (whole_res.get("tracks") or [])}
    electronic_hits = track_names & {"kick", "hats", "bass", "chords", "lead"}
    starter_ok = (wcode != 200) or (len(electronic_hits) >= 2)
    checks["electronic_starter"] = starter_ok
    details["tracks"] = sorted(track_names)

    passed = all(checks.values())
    if passed:
        return VerificationResult(
            passed=True,
            reason=f"Created {matched!r} at {tempo:.1f} BPM with electronic tracks",
            checks=checks,
            details=details,
        )
    failed = [k for k, v in checks.items() if not v]
    return VerificationResult(
        passed=False,
        reason=f"Song creation incomplete (failed: {', '.join(failed)}; tempo={tempo})",
        checks=checks,
        details=details,
    )


def _verify_quiet_bass_before_after(ctx: VerifyContext) -> VerificationResult:
    song = _active_song(ctx)
    ocode, open_res = ctx.api_post("/daw/chat/open", {"song": song})
    newer = _new_takes_since_baseline(open_res, ctx.baseline)

    bass_turn = None
    for t in reversed(newer):
        blob = " ".join(
            [
                str(t.get("message") or ""),
                " ".join(str(x) for x in (t.get("what") or [])),
                str(t.get("said") or ""),
            ]
        ).lower()
        if "bass" in blob:
            bass_turn = t
            break

    clicked_before = False
    clicked_after = False
    arrow_switches = 0
    for step in ctx.history:
        if not step.get("ok", True):
            continue
        act = step.get("action") or {}
        lbl = str(step.get("target_label") or "").lower()
        if act.get("kind") == "click":
            if "before" in lbl or lbl == "now":
                clicked_before = True
            if "after" in lbl:
                clicked_after = True
        elif act.get("kind") == "press_key" and str(act.get("key") or "").lower() in (
            "arrowleft",
            "arrowright",
            "left",
            "right",
        ):
            arrow_switches += 1

    compared_ab = (clicked_before and clicked_after) or (clicked_before and arrow_switches >= 1) or arrow_switches >= 2
    checks = {
        "server_ok": ocode == 200,
        "bass_edit_turn": bass_turn is not None,
        "compared_before_after": compared_ab,
    }
    passed = all(checks.values())
    reason = (
        "Bass volume edit made and Before vs After compared"
        if passed
        else f"Incomplete bass A/B flow (checks={checks})"
    )
    return VerificationResult(
        passed=passed,
        reason=reason,
        checks=checks,
        details={"song": song, "new_turns": len(newer), "arrow_switches": arrow_switches},
    )


def _verify_punchier_mix_compare_keep(ctx: VerifyContext) -> VerificationResult:
    song = _active_song(ctx)
    ocode, open_res = ctx.api_post("/daw/chat/open", {"song": song})
    newer = _new_takes_since_baseline(open_res, ctx.baseline)

    punch_turn = None
    for t in reversed(newer):
        msg = str(t.get("message") or "").lower()
        if any(w in msg for w in ("punch", "mix", "hard", "drive", "tight")):
            punch_turn = t
            break
    if punch_turn is None and newer:
        punch_turn = newer[-1]

    kept_on_server = False
    if punch_turn is not None:
        used = str(punch_turn.get("used") or "").lower()
        picked = bool(punch_turn.get("picked", False))
        kept_on_server = picked or (bool(used) and used not in ("before", "now"))

    compared_labels: set[str] = set()
    clicked_keep = False
    arrow_switches = 0
    for step in ctx.history:
        if not step.get("ok", True):
            continue
        act = step.get("action") or {}
        lbl = str(step.get("target_label") or "").lower()
        if act.get("kind") == "click":
            if any(k in lbl for k in ("keep", "use it", "use ")):
                clicked_keep = True
            elif (
                step.get("target_role") == "button"
                and lbl not in ("versions", "save", "close", "+ new", "ref", "send")
                and any(
                    k in lbl for k in ("before", "after", "now", "option", "version", "take", "a", "b", "c", "1", "2")
                )
            ):
                compared_labels.add(lbl)
        elif act.get("kind") == "press_key" and str(act.get("key") or "").lower() in (
            "arrowleft",
            "arrowright",
            "left",
            "right",
        ):
            arrow_switches += 1

    compared_options = len(compared_labels) >= 2 or arrow_switches >= 1 or (clicked_keep and len(compared_labels) >= 1)
    checks = {
        "server_ok": ocode == 200,
        "punchier_turn_created": punch_turn is not None,
        "compared_options": compared_options,
        "favorite_kept": kept_on_server or clicked_keep,
    }
    passed = all(checks.values())
    reason = (
        "Requested punchier mix, compared options, and kept favorite"
        if passed
        else f"Punchier mix workflow incomplete (checks={checks})"
    )
    return VerificationResult(
        passed=passed,
        reason=reason,
        checks=checks,
        details={"song": song, "compared_labels": sorted(compared_labels), "kept_on_server": kept_on_server},
    )


def _verify_version_save_mute_restore(ctx: VerifyContext) -> VerificationResult:
    song = _active_song(ctx)
    target_ver = ctx.params.get("version_name", "Clean Mix").lower()
    q = urllib.parse.quote(song)
    vcode, ver_res = ctx.api_get(f"/daw/chat/versions?song={q}")
    versions = list(ver_res.get("versions") or [])
    saved_ver = next((v for v in versions if str(v.get("name") or "").strip().lower() == target_ver), None)

    wcode, whole_res = ctx.api_get(f"/daw/chat/whole?song={q}&had=")
    tracks = list(whole_res.get("tracks") or [])
    hats_track = next((t for t in tracks if "hat" in str(t.get("name") or "").lower()), None)
    hats_unmuted = hats_track is None or not bool(hats_track.get("muted", False))

    _, open_res = ctx.api_post("/daw/chat/open", {"song": song})
    newer = _new_takes_since_baseline(open_res, ctx.baseline)
    dom = ctx.dom_probe()

    # Check that muting hats happened before restoring
    history_blob = " ".join(_history_texts(ctx.history))
    muted_hats_attempted = ("mute" in history_blob and "hat" in history_blob) or any(
        "mute" in str(t.get("message") or "").lower() and "hat" in str(t.get("message") or "").lower() for t in newer
    )

    # Check that saved version was restored
    opened_saved = (
        bool(saved_ver and saved_ver.get("now"))
        or any("opened clean mix" in str(m).lower() for m in (dom.get("reply_messages") or []))
        or any(
            step.get("ok", True)
            and (step.get("action") or {}).get("kind") == "click"
            and "open" in str(step.get("target_label") or "").lower()
            and target_ver in str(step.get("target_label") or "").lower()
            for step in ctx.history
        )
    )

    checks = {
        "versions_ok": vcode == 200 and wcode == 200,
        "named_version_saved": saved_ver is not None,
        "hats_muted_in_between": muted_hats_attempted,
        "version_restored": opened_saved and hats_unmuted,
    }
    passed = all(checks.values())
    reason = (
        "Saved 'Clean Mix', muted hats, and restored 'Clean Mix'"
        if passed
        else f"Version save/mute/restore incomplete (checks={checks})"
    )
    return VerificationResult(
        passed=passed,
        reason=reason,
        checks=checks,
        details={"song": song, "versions_count": len(versions), "hats_unmuted": hats_unmuted},
    )


def _verify_song_tab_inspect_clip(ctx: VerifyContext) -> VerificationResult:
    dom = ctx.dom_probe()
    on_song_tab = dom.get("active_tab") == "whole"
    clip_open = bool(dom.get("clip_open", False))
    checks = {
        "on_song_tab": on_song_tab,
        "clip_inspector_open": clip_open,
    }
    passed = all(checks.values())
    clip_title = str(dom.get("clip_title") or "")
    reason = (
        f"Switched to Song tab and opened clip {clip_title!r}"
        if passed
        else f"Expected Song tab with an open clip (active_tab={dom.get('active_tab')}, clip_open={clip_open})"
    )
    return VerificationResult(passed=passed, reason=reason, checks=checks, details={"clip_title": clip_title})


def _verify_attach_reference_compare(ctx: VerifyContext) -> VerificationResult:
    song = _active_song(ctx)
    q = urllib.parse.quote(song)
    rcode, ref_res = ctx.api_get(f"/daw/chat/reference?song={q}")
    attached = rcode == 200 and bool(ref_res.get("attached", False))

    _, open_res = ctx.api_post("/daw/chat/open", {"song": song})
    newer = _new_takes_since_baseline(open_res, ctx.baseline)
    dom = ctx.dom_probe()
    said_after = list(dom.get("said_messages") or [])[int(ctx.baseline.get("said_count") or 0) :]

    compared = (
        any(any(w in str(t.get("message") or "").lower() for w in ("reference", "compare", "ref")) for t in newer)
        or any(any(w in m.lower() for w in ("reference", "compare", "ref")) for m in said_after)
        or any(
            step.get("ok", True)
            and (step.get("action") or {}).get("kind") == "click"
            and "compare" in str(step.get("target_label") or "").lower()
            for step in ctx.history
        )
    )

    checks = {
        "reference_attached": attached,
        "compared_to_reference": compared,
    }
    passed = all(checks.values())
    reason = (
        "Attached reference track and compared the song to it"
        if passed
        else f"Reference attach/compare incomplete (checks={checks})"
    )
    return VerificationResult(
        passed=passed,
        reason=reason,
        checks=checks,
        details={"song": song, "ref_name": ref_res.get("name")},
    )


def _verify_undo_last_change(ctx: VerifyContext) -> VerificationResult:
    song = _active_song(ctx)
    ocode, open_res = ctx.api_post("/daw/chat/open", {"song": song})
    takes = list(open_res.get("takes") or [])
    base_id = int(ctx.baseline.get("last_take_id") or 0)
    base_used = str(ctx.baseline.get("last_take_used") or "").lower()

    target_take = (
        next((t for t in takes if int(t.get("id") or 0) == base_id), None)
        if base_id
        else (takes[-1] if takes else None)
    )
    now_used = str(target_take.get("used") or "").lower() if target_take else ""

    reverted_on_server = False
    if target_take is not None and base_used not in ("", "before", "now"):
        reverted_on_server = now_used in ("before", "now")
    elif target_take is not None:
        # If baseline didn't record a standing edit, check if rev changed or latest take is now before/now
        q = urllib.parse.quote(song)
        _, whole_res = ctx.api_get(f"/daw/chat/whole?song={q}&had=")
        rev_changed = bool(whole_res.get("rev")) and whole_res.get("rev") != ctx.baseline.get("whole_rev")
        reverted_on_server = now_used in ("before", "now") and rev_changed

    undo_action_taken = any(
        step.get("ok", True)
        and (
            (
                (step.get("action") or {}).get("kind") == "click"
                and "undo" in str(step.get("target_label") or "").lower()
            )
            or (
                (step.get("action") or {}).get("kind") == "type"
                and "undo" in str((step.get("action") or {}).get("text") or "").lower()
            )
        )
        for step in ctx.history
    )

    checks = {
        "server_ok": ocode == 200,
        "undo_action_taken": undo_action_taken,
        "change_reverted": reverted_on_server,
    }
    passed = all(checks.values())
    reason = (
        f"Reverted last change (used={now_used!r})"
        if passed
        else f"Last change was not undone (base_used={base_used!r}, now_used={now_used!r}, checks={checks})"
    )
    return VerificationResult(passed=passed, reason=reason, checks=checks, details={"song": song, "now_used": now_used})


def _verify_switch_two_songs_keep_place(ctx: VerifyContext) -> VerificationResult:
    song_a = ctx.params.get("song_a") or str(ctx.baseline.get("active_song") or "qa_song")
    song_b = ctx.params.get("song_b") or "qa_song_b"

    visited_b = any(
        str(step.get("active_song_after") or "").lower() == song_b.lower()
        or (
            step.get("ok", True)
            and (step.get("action") or {}).get("kind") == "select"
            and song_b.lower() in str((step.get("action") or {}).get("value") or "").lower()
        )
        for step in ctx.history
    )

    dom = ctx.dom_probe()
    back_on_a = str(dom.get("active_song") or "").lower() == song_a.lower()
    ocode, open_res = ctx.api_post("/daw/chat/open", {"song": song_a})
    takes_now = len(open_res.get("takes") or [])
    base_takes = int(ctx.baseline.get("takes_count") or 0)
    place_kept = ocode == 200 and takes_now >= base_takes and int(dom.get("list_children") or 0) >= 1

    checks = {
        "visited_second_song": visited_b,
        "returned_to_first_song": back_on_a,
        "place_preserved": place_kept,
    }
    passed = all(checks.values())
    reason = (
        f"Switched to {song_b!r} and returned to {song_a!r} with place intact"
        if passed
        else f"Song switching incomplete (checks={checks}, final_song={dom.get('active_song')!r})"
    )
    return VerificationResult(
        passed=passed,
        reason=reason,
        checks=checks,
        details={"song_a": song_a, "song_b": song_b, "takes_now": takes_now, "base_takes": base_takes},
    )


TASK_SUITE: tuple[UsabilityTask, ...] = (
    UsabilityTask(
        id="create_song",
        title="Create electronic song at 126 BPM",
        category="creation",
        goal_template="Create a new electronic song called Midnight at 126 BPM.",
        optimal_steps=6,
        verifier=_verify_create_song,
        setup_note="Works from any loaded /daw/chat page.",
    ),
    UsabilityTask(
        id="quiet_bass_before_after",
        title="Lower bass 3 dB and compare Before vs After",
        category="mixing",
        goal_template="Make the bass 3 dB quieter and listen to Before vs After.",
        optimal_steps=6,
        verifier=_verify_quiet_bass_before_after,
        setup_note="Requires an active song with a Bass track and chat enabled.",
    ),
    UsabilityTask(
        id="punchier_mix_compare_keep",
        title="Punchier mix options, compare, and keep favorite",
        category="ab_compare",
        goal_template="Ask for a punchier mix, compare the options, and keep your favorite.",
        optimal_steps=7,
        verifier=_verify_punchier_mix_compare_keep,
        setup_note="Requires an active song with chat enabled.",
    ),
    UsabilityTask(
        id="version_save_mute_restore",
        title="Save version, mute hats, restore version",
        category="versions",
        goal_template="Save a named version called Clean Mix, mute the hats, then restore your saved version.",
        optimal_steps=9,
        verifier=_verify_version_save_mute_restore,
        setup_note="Requires an active song with a Hats track.",
    ),
    UsabilityTask(
        id="song_tab_inspect_clip",
        title="Switch to Song tab and inspect a clip",
        category="timeline",
        goal_template="Switch to the Song tab and inspect a clip.",
        optimal_steps=3,
        verifier=_verify_song_tab_inspect_clip,
        setup_note="Requires an active song with at least one clip.",
    ),
    UsabilityTask(
        id="attach_reference_compare",
        title="Attach reference track and compare",
        category="reference",
        goal_template="Attach the reference track at {ref_path} and compare the song to it.",
        optimal_steps=5,
        verifier=_verify_attach_reference_compare,
        setup_note="Requires a valid local WAV path passed via --ref-path.",
    ),
    UsabilityTask(
        id="undo_last_change",
        title="Undo the last change",
        category="undo",
        goal_template="Undo the last change.",
        optimal_steps=2,
        verifier=_verify_undo_last_change,
        setup_note="Requires at least one standing edit in the active song.",
    ),
    UsabilityTask(
        id="switch_two_songs_keep_place",
        title="Switch between two songs without losing place",
        category="navigation",
        goal_template="Switch to the song {song_b}, check what is in it, then switch back to {song_a} without losing your place.",
        optimal_steps=4,
        verifier=_verify_switch_two_songs_keep_place,
        setup_note="Requires at least two songs in the project list.",
    ),
)

TASKS_BY_ID: dict[str, UsabilityTask] = {t.id: t for t in TASK_SUITE}


def select_tasks(names: list[str] | None = None) -> list[UsabilityTask]:
    """Return all tasks or a validated subset by task ID."""
    if not names or names == ["all"]:
        return list(TASK_SUITE)
    chosen: list[UsabilityTask] = []
    for name in names:
        key = name.strip()
        if not key:
            continue
        if key not in TASKS_BY_ID:
            valid = ", ".join(TASKS_BY_ID)
            raise ValueError(f"Unknown task {key!r}. Valid tasks: {valid}")
        chosen.append(TASKS_BY_ID[key])
    return chosen


__all__ = [
    "TASKS_BY_ID",
    "TASK_SUITE",
    "UsabilityTask",
    "VerificationResult",
    "VerifyContext",
    "capture_baseline",
    "probe_live_dom",
    "select_tasks",
]
