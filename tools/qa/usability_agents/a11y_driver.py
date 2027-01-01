"""Pure-stdlib blind/a11y CDP driver for /daw/chat usability evaluation.

Exposes ONLY what a real human (or screen-reader user) can see on a 430x932 phone screen:
  - Phone screenshot (430x932 PNG)
  - Numbered list of visible interactive elements: [1], [2], ... with semantic role,
    accessible label, current value/options, bounding box, and disabled/pressed state
  - Visible on-screen text (headings, status lines, chat messages, dialog copy)

Strictly NO internal code, NO raw CSS selectors, NO DOM IDs/classes, and NO insider hints
are ever exposed in observations. Reuses `tools/qa/container/cdp.py`.
"""

from __future__ import annotations

import ast
import base64
import hashlib
import json
import re
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# Import pure-stdlib CDP client from tools/qa/container/cdp.py
_CONTAINER_DIR = str(Path(__file__).resolve().parent.parent / "container")
if _CONTAINER_DIR not in sys.path:
    sys.path.insert(0, _CONTAINER_DIR)

from cdp import BrowserController, CDPClient, CDPError  # noqa: E402

VIEWPORT_WIDTH = 430
VIEWPORT_HEIGHT = 932
MIN_WAIT_MS = 100
MAX_WAIT_MS = 10_000

VALID_ACTIONS = frozenset({"click", "type", "select", "press_key", "scroll", "wait", "done", "give_up"})

TYPABLE_ROLES = frozenset({"textbox", "spinbutton", "searchbox"})

BUSY_TEXT_MARKERS = (
    "thinking",
    "starting",
    "creating…",
    "creating...",
    "measuring reference",
    "making the sound",
    "opening ",
)

# JS executed via CDP to extract strictly human-visible interactive elements and text.
# Transient `data-a11y-idx` attributes stay internal to the driver and are never shown to models.
_EXTRACT_OBSERVATION_JS = r"""(() => {
  const VW = window.innerWidth || 430;
  const VH = window.innerHeight || 932;

  // Clear previous snapshot tokens
  for (const prev of document.querySelectorAll('[data-a11y-idx]')) {
    prev.removeAttribute('data-a11y-idx');
  }

  function isVisible(el) {
    if (!el || !el.isConnected) return false;
    let cur = el;
    while (cur && cur.nodeType === 1) {
      if (cur.hidden) return false;
      if (cur.inert) return false;
      if (cur.getAttribute('aria-hidden') === 'true') return false;
      const st = getComputedStyle(cur);
      if (st.display === 'none' || st.visibility === 'hidden' || parseFloat(st.opacity) === 0) {
        return false;
      }
      cur = cur.parentElement;
    }
    const r = el.getBoundingClientRect();
    if (r.width < 4 || r.height < 4) return false;
    if (r.bottom <= 0 || r.right <= 0 || r.top >= VH || r.left >= VW) return false;
    return true;
  }

  // Respect modal <dialog open> trapping just like a real user
  const openDialogs = [...document.querySelectorAll('dialog[open]')].filter(isVisible);
  const activeDialogEl = openDialogs.length ? openDialogs[openDialogs.length - 1] : null;
  const root = activeDialogEl || document.body;

  let activeDialogTitle = null;
  if (activeDialogEl) {
    const labelledBy = activeDialogEl.getAttribute('aria-labelledby');
    if (labelledBy) {
      const ref = document.getElementById(labelledBy);
      if (ref) activeDialogTitle = (ref.innerText || ref.textContent || '').trim();
    }
    if (!activeDialogTitle) {
      activeDialogTitle = activeDialogEl.getAttribute('aria-label') || '';
    }
    if (!activeDialogTitle) {
      const h = activeDialogEl.querySelector('h1,h2,h3');
      if (h) activeDialogTitle = (h.innerText || h.textContent || '').trim();
    }
    activeDialogTitle = activeDialogTitle || 'Dialog';
  }

  function cleanText(s, limit = 140) {
    const norm = String(s || '').replace(/\s+/g, ' ').trim();
    return norm.length > limit ? norm.slice(0, limit - 1) + '…' : norm;
  }

  function semanticRole(el) {
    const explicit = el.getAttribute('role');
    if (explicit) return explicit.toLowerCase();
    const tag = el.tagName.toLowerCase();
    if (tag === 'button') return 'button';
    if (tag === 'a') return 'link';
    if (tag === 'textarea') return 'textbox';
    if (tag === 'select') return 'combobox';
    if (tag === 'input') {
      const t = (el.getAttribute('type') || 'text').toLowerCase();
      if (t === 'number') return 'spinbutton';
      if (t === 'checkbox') return 'checkbox';
      if (t === 'radio') return 'radio';
      if (t === 'search') return 'searchbox';
      if (t === 'submit' || t === 'button' || t === 'reset') return 'button';
      return 'textbox';
    }
    if (el.classList.contains('rg') && el.hasAttribute('data-r')) return 'button';
    return 'button';
  }

  function accessibleLabel(el, role) {
    const aria = el.getAttribute('aria-label');
    if (aria && aria.trim()) return cleanText(aria);

    const labelledBy = el.getAttribute('aria-labelledby');
    if (labelledBy) {
      const parts = labelledBy.split(/\s+/).map(id => {
        const ref = document.getElementById(id);
        return ref ? (ref.innerText || ref.textContent || '').trim() : '';
      }).filter(Boolean);
      if (parts.length) return cleanText(parts.join(' '));
    }

    if (el.id) {
      const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (lbl) {
        const txt = cleanText(lbl.innerText || lbl.textContent || '');
        if (txt) return txt;
      }
    }
    const wrapLabel = el.closest('label');
    if (wrapLabel) {
      const clone = wrapLabel.cloneNode(true);
      for (const inp of clone.querySelectorAll('input,select,textarea')) inp.remove();
      const txt = cleanText(clone.innerText || clone.textContent || '');
      if (txt) return txt;
    }

    if (el.classList.contains('rg') && el.hasAttribute('data-r')) {
      const clipName = cleanText(el.getAttribute('title') || el.innerText || 'Clip', 60);
      const trk = el.closest('.trk');
      const trkName = trk ? cleanText((trk.querySelector('.ln') || {}).textContent || '', 40) : '';
      return trkName ? `Clip: ${clipName} (${trkName})` : `Clip: ${clipName}`;
    }

    const ph = el.getAttribute('placeholder');
    if (ph && ph.trim()) return cleanText(ph);

    const title = el.getAttribute('title');
    if (title && title.trim()) return cleanText(title);

    const text = cleanText(el.innerText || el.textContent || '');
    if (text) return text;

    return `Unlabeled ${role}`;
  }

  function parseTriBool(raw) {
    if (raw === 'true') return true;
    if (raw === 'false') return false;
    return null;
  }

  const selector = [
    'button',
    'a[href]',
    'input:not([type="hidden"])',
    'textarea',
    'select',
    '[role="button"]',
    '[role="tab"]',
    '[role="menuitem"]',
    '[role="option"]',
    '[role="checkbox"]',
    '[role="switch"]',
    '[role="combobox"]',
    '[tabindex]:not([tabindex="-1"])',
    '.trk .rg[data-r]'
  ].join(',');

  const seen = new Set();
  const candidates = [];
  for (const el of root.querySelectorAll(selector)) {
    if (seen.has(el)) continue;
    seen.add(el);
    if (!isVisible(el)) continue;
    // Skip if a nested clip/element is hidden behind an open clip overlay inside #tl
    if (!activeDialogEl) {
      const clipOverlay = document.getElementById('tlclip');
      if (clipOverlay && !clipOverlay.hidden && isVisible(clipOverlay)) {
        const inTl = el.closest('#tl');
        if (inTl && !el.closest('#tlclip')) continue;
      }
    }
    const r = el.getBoundingClientRect();
    candidates.push({ el, r });
  }

  // Sort in human reading order (top-to-bottom bands of 10px, then left-to-right)
  candidates.sort((a, b) => {
    const rowDiff = Math.round(a.r.top / 10) - Math.round(b.r.top / 10);
    if (rowDiff !== 0) return rowDiff;
    return a.r.left - b.r.left;
  });

  const elements = [];
  candidates.forEach((item, idx0) => {
    const index = idx0 + 1;
    const el = item.el;
    const r = item.r;
    el.setAttribute('data-a11y-idx', String(index));

    const role = semanticRole(el);
    const label = accessibleLabel(el, role);
    const tag = el.tagName.toLowerCase();
    const disabled = Boolean(el.disabled || el.getAttribute('aria-disabled') === 'true');
    const pressedRaw = el.getAttribute('aria-pressed') ?? el.getAttribute('aria-selected');
    const pressed = parseTriBool(pressedRaw);
    const expanded = parseTriBool(el.getAttribute('aria-expanded'));

    let value = null;
    let options = null;
    if (tag === 'select') {
      const optEls = [...el.options];
      options = optEls.map(o => ({
        value: String(o.value),
        label: cleanText(o.textContent || o.value, 80),
      }));
      const sel = optEls[el.selectedIndex];
      value = sel ? cleanText(sel.textContent || sel.value, 80) : String(el.value || '');
    } else if (tag === 'input' || tag === 'textarea') {
      value = String(el.value || '');
    }

    elements.push({
      index,
      role,
      label,
      value,
      options,
      bbox: {
        x: Math.round(r.left),
        y: Math.round(r.top),
        w: Math.round(r.width),
        h: Math.round(r.height),
      },
      disabled,
      pressed,
      expanded,
      in_dialog: activeDialogTitle,
    });
  });

  // Collect clean visible text lines so a blind/text model knows what is shown on screen
  const visibleText = [];
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  let node;
  while ((node = walker.nextNode())) {
    const parent = node.parentElement;
    if (!parent || !isVisible(parent)) continue;
    const tag = parent.tagName.toLowerCase();
    if (tag === 'script' || tag === 'style' || tag === 'option') continue;
    const txt = cleanText(node.nodeValue || '', 220);
    if (!txt) continue;
    if (visibleText.length === 0 || visibleText[visibleText.length - 1] !== txt) {
      visibleText.push(txt);
    }
    if (visibleText.length >= 60) break;
  }

  // Detect active tab label if present
  let activeTab = null;
  const selTab = document.querySelector('[role="tab"][aria-selected="true"]');
  if (selTab && isVisible(selTab)) {
    activeTab = cleanText(selTab.innerText || selTab.textContent || '', 40);
  }

  // Detect whether UI visibly looks busy (streaming/thinking/rendering)
  const busy = Boolean(
    document.body.classList.contains('works') ||
    root.querySelector('[aria-busy="true"]') ||
    visibleText.some(line => {
      const lo = line.toLowerCase();
      return (
        lo === 'thinking' ||
        lo === 'starting' ||
        lo.startsWith('creating') ||
        lo.startsWith('measuring reference') ||
        lo.startsWith('making the sound')
      );
    })
  );

  return {
    title: document.title || '',
    viewport: { width: VW, height: VH },
    active_dialog: activeDialogTitle,
    active_tab: activeTab,
    busy,
    visible_text: visibleText,
    elements,
  };
})()"""


@dataclass(frozen=True)
class BBox:
    x: int
    y: int
    w: int
    h: int

    @property
    def center(self) -> tuple[float, float]:
        return (self.x + self.w / 2.0, self.y + self.h / 2.0)

    def to_dict(self) -> dict[str, int]:
        return {"x": self.x, "y": self.y, "w": self.w, "h": self.h}


@dataclass(frozen=True)
class A11yElement:
    """One visible interactive element as perceived by a real user (no selectors/IDs)."""

    index: int
    role: str
    label: str
    bbox: BBox
    disabled: bool = False
    pressed: bool | None = None
    expanded: bool | None = None
    value: str | None = None
    options: tuple[dict[str, str], ...] = ()
    in_dialog: str | None = None

    def to_public_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "index": self.index,
            "role": self.role,
            "label": self.label,
            "bbox": self.bbox.to_dict(),
            "disabled": self.disabled,
        }
        if self.pressed is not None:
            out["pressed"] = self.pressed
        if self.expanded is not None:
            out["expanded"] = self.expanded
        if self.value is not None:
            out["value"] = self.value
        if self.options:
            out["options"] = [opt["label"] for opt in self.options]
        if self.in_dialog:
            out["in_dialog"] = self.in_dialog
        return out

    def format_line(self) -> str:
        parts = [f"[{self.index}] {self.role} {json.dumps(self.label)}"]
        if self.value is not None:
            parts.append(f"value={json.dumps(self.value)}")
        if self.options:
            opt_labels = [o["label"] for o in self.options]
            parts.append(f"options={json.dumps(opt_labels)}")
        flags: list[str] = []
        if self.disabled:
            flags.append("disabled")
        if self.pressed is True:
            flags.append("selected" if self.role == "tab" else "pressed")
        elif self.pressed is False and self.role in ("tab", "button"):
            flags.append("not-selected" if self.role == "tab" else "unpressed")
        if self.expanded is True:
            flags.append("expanded")
        if flags:
            parts.append("(" + ", ".join(flags) + ")")
        parts.append(f"@({self.bbox.x},{self.bbox.y},{self.bbox.w}x{self.bbox.h})")
        return " ".join(parts)


@dataclass
class Observation:
    """Blind user-visible snapshot of the screen: screenshot + a11y list + visible text."""

    title: str
    viewport: tuple[int, int]
    active_dialog: str | None
    active_tab: str | None
    busy: bool
    visible_text: list[str]
    elements: list[A11yElement]
    screenshot_png: bytes = b""
    captured_at: float = field(default_factory=time.time)

    def element_by_index(self, index: int) -> A11yElement | None:
        for elem in self.elements:
            if elem.index == index:
                return elem
        return None

    def fingerprint(self) -> str:
        """Stable hash of what the user visibly sees (used to detect no-ops & backtracks)."""
        canonical = {
            "dialog": self.active_dialog,
            "tab": self.active_tab,
            "text": self.visible_text,
            "elements": [
                (
                    e.role,
                    e.label,
                    e.value,
                    e.disabled,
                    e.pressed,
                    e.expanded,
                    e.in_dialog,
                )
                for e in self.elements
            ],
        }
        raw = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()[:16]

    def screenshot_data_url(self) -> str:
        if not self.screenshot_png:
            return ""
        b64 = base64.b64encode(self.screenshot_png).decode("ascii")
        return f"data:image/png;base64,{b64}"

    def to_prompt_text(self) -> str:
        """Render strictly user-visible state for an LLM (zero selectors, zero internal IDs)."""
        lines: list[str] = [
            f"Screen: {self.viewport[0]}x{self.viewport[1]} phone view",
        ]
        if self.active_dialog:
            lines.append(f"Open dialog: {self.active_dialog}")
        elif self.active_tab:
            lines.append(f"Active tab: {self.active_tab}")
        if self.busy:
            lines.append("Status: The app appears busy / working on a request.")

        lines.append("")
        lines.append("Visible text on screen:")
        if self.visible_text:
            for txt in self.visible_text[:45]:
                lines.append(f"  - {txt}")
        else:
            lines.append("  (none)")

        lines.append("")
        lines.append("Interactive elements (use the [number] index to act):")
        if self.elements:
            for elem in self.elements:
                lines.append("  " + elem.format_line())
        else:
            lines.append("  (no visible interactive elements)")
        return "\n".join(lines)

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "viewport": {"width": self.viewport[0], "height": self.viewport[1]},
            "active_dialog": self.active_dialog,
            "active_tab": self.active_tab,
            "busy": self.busy,
            "fingerprint": self.fingerprint(),
            "visible_text": self.visible_text,
            "elements": [e.to_public_dict() for e in self.elements],
        }


@dataclass(frozen=True)
class Action:
    """One plain user action parsed from an agent's reply."""

    kind: str
    index: int | None = None
    text: str = ""
    value: str = ""
    key: str = ""
    dy: int = 0
    ms: int = 0
    thought: str = ""
    raw: str = ""
    parse_error: str = ""

    def signature(self) -> str:
        """Compact key for comparing repeated actions."""
        if self.kind == "click":
            return f"click({self.index})"
        if self.kind == "type":
            return f"type({self.index}, {self.text!r})"
        if self.kind == "select":
            return f"select({self.index}, {self.value!r})"
        if self.kind == "press_key":
            return f"press_key({self.key!r})"
        if self.kind == "scroll":
            return f"scroll({self.dy})"
        if self.kind == "wait":
            return f"wait({self.ms})"
        if self.kind == "done":
            return f"done({self.text!r})"
        if self.kind == "give_up":
            return f"give_up({self.text!r})"
        return f"invalid({self.parse_error!r})"

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"kind": self.kind}
        if self.index is not None:
            out["index"] = self.index
        if self.text:
            out["text"] = self.text
        if self.value:
            out["value"] = self.value
        if self.key:
            out["key"] = self.key
        if self.kind == "scroll":
            out["dy"] = self.dy
        if self.kind == "wait":
            out["ms"] = self.ms
        if self.parse_error:
            out["parse_error"] = self.parse_error
        return out


@dataclass
class ActionResult:
    """Outcome of executing one user action."""

    ok: bool
    action: Action
    outcome: str
    is_misclick: bool = False
    is_no_op: bool = False
    target_label: str = ""
    target_role: str = ""
    terminal: bool = False


_FUNC_CALL_RE = re.compile(
    r"\b(click|type|select|press_key|scroll|wait|done|give_up)\s*\((.*)\)",
    re.DOTALL,
)


def _coerce_int(val: Any) -> int | None:
    if isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val
    if isinstance(val, float):
        return int(val)
    if isinstance(val, str):
        cleaned = val.strip().lstrip("[").rstrip("]")
        if re.fullmatch(r"-?\d+", cleaned):
            return int(cleaned)
    return None


def _action_from_dict(obj: dict[str, Any], raw: str, fallback_thought: str = "") -> Action:
    thought = str(obj.get("thought") or obj.get("reasoning") or fallback_thought or "").strip()
    kind_raw = str(obj.get("action") or obj.get("kind") or obj.get("tool") or "").strip().lower()
    if kind_raw not in VALID_ACTIONS:
        return Action(
            kind="invalid",
            thought=thought,
            raw=raw,
            parse_error=f"Unknown or missing action: {kind_raw!r}",
        )

    if kind_raw == "click":
        idx = _coerce_int(obj.get("index", obj.get("element", obj.get("id"))))
        if idx is None:
            return Action(kind="invalid", thought=thought, raw=raw, parse_error="click requires integer index")
        return Action(kind="click", index=idx, thought=thought, raw=raw)

    if kind_raw == "type":
        idx = _coerce_int(obj.get("index", obj.get("element", obj.get("id"))))
        text = obj.get("text", obj.get("value"))
        if idx is None or text is None:
            return Action(kind="invalid", thought=thought, raw=raw, parse_error="type requires index and text")
        return Action(kind="type", index=idx, text=str(text), thought=thought, raw=raw)

    if kind_raw == "select":
        idx = _coerce_int(obj.get("index", obj.get("element", obj.get("id"))))
        val = obj.get("value", obj.get("option", obj.get("text")))
        if idx is None or val is None:
            return Action(kind="invalid", thought=thought, raw=raw, parse_error="select requires index and value")
        return Action(kind="select", index=idx, value=str(val), thought=thought, raw=raw)

    if kind_raw == "press_key":
        key = obj.get("key", obj.get("text"))
        if not key:
            return Action(kind="invalid", thought=thought, raw=raw, parse_error="press_key requires key")
        return Action(kind="press_key", key=str(key), thought=thought, raw=raw)

    if kind_raw == "scroll":
        dy = _coerce_int(obj.get("dy", obj.get("delta", obj.get("amount", 300))))
        if dy is None:
            return Action(kind="invalid", thought=thought, raw=raw, parse_error="scroll requires integer dy")
        return Action(kind="scroll", dy=dy, thought=thought, raw=raw)

    if kind_raw == "wait":
        ms = _coerce_int(obj.get("ms", obj.get("duration_ms", 1500)))
        if ms is None:
            return Action(kind="invalid", thought=thought, raw=raw, parse_error="wait requires integer ms")
        return Action(kind="wait", ms=ms, thought=thought, raw=raw)

    if kind_raw == "done":
        summary = str(obj.get("summary", obj.get("text", obj.get("message", "")))).strip()
        return Action(kind="done", text=summary, thought=thought, raw=raw)

    # give_up
    reason = str(obj.get("reason", obj.get("text", obj.get("summary", "")))).strip()
    return Action(kind="give_up", text=reason, thought=thought, raw=raw)


def _extract_json_objects(text: str) -> list[dict[str, Any]]:
    """Find JSON object(s) in free-form LLM output (handles markdown fences & prose)."""
    results: list[dict[str, Any]] = []
    decoder = json.JSONDecoder()
    i = 0
    n = len(text)
    while i < n:
        pos = text.find("{", i)
        if pos < 0:
            break
        try:
            obj, end = decoder.raw_decode(text, pos)
            if isinstance(obj, dict):
                results.append(obj)
            i = end
        except ValueError:
            i = pos + 1
    return results


def _parse_call_args(arg_str: str) -> list[Any]:
    """Parse Python-style function arguments safely with ast.literal_eval."""
    stripped = arg_str.strip()
    if not stripped:
        return []
    try:
        node = ast.parse(f"f({stripped})", mode="eval")
        if not isinstance(node.body, ast.Call):
            return []
        args: list[Any] = []
        for a in node.body.args:
            args.append(ast.literal_eval(a))
        for kw in node.body.keywords:
            args.append((kw.arg, ast.literal_eval(kw.value)))
        return args
    except (SyntaxError, ValueError):
        return []


def parse_agent_action(raw_text: str) -> Action:
    """Parse an action from a weaker model's output (JSON preferred, call-syntax fallback)."""
    raw = (raw_text or "").strip()
    if not raw:
        return Action(kind="invalid", raw=raw, parse_error="Empty model response")

    # 1. Try JSON objects (prefer one containing "action" or "kind")
    objs = _extract_json_objects(raw)
    for obj in reversed(objs):
        if any(k in obj for k in ("action", "kind", "tool")):
            return _action_from_dict(obj, raw)

    # 2. Fallback: parse function-call syntax like click(3) or type(5, "Midnight")
    m = _FUNC_CALL_RE.search(raw)
    if m:
        kind = m.group(1).lower()
        thought = raw[: m.start()].strip()
        # Trim trailing fence or "Action:" label from thought
        thought = re.sub(r"(?:```[a-z]*\s*|action\s*:\s*)$", "", thought, flags=re.IGNORECASE).strip()
        raw_args = m.group(2).strip()
        # If there are trailing lines after the closing paren, trim at balanced paren
        parsed_args = _parse_call_args(raw_args)
        pos_args: list[Any] = []
        kw_args: dict[str, Any] = {}
        for item in parsed_args:
            if isinstance(item, tuple) and len(item) == 2 and isinstance(item[0], str):
                kw_args[item[0]] = item[1]
            else:
                pos_args.append(item)

        if kind == "click":
            idx = _coerce_int(kw_args.get("index", pos_args[0] if pos_args else raw_args))
            if idx is not None:
                return Action(kind="click", index=idx, thought=thought, raw=raw)
        elif kind == "type":
            idx = _coerce_int(kw_args.get("index", pos_args[0] if len(pos_args) >= 1 else None))
            txt = kw_args.get("text", pos_args[1] if len(pos_args) >= 2 else None)
            if idx is not None and txt is not None:
                return Action(kind="type", index=idx, text=str(txt), thought=thought, raw=raw)
        elif kind == "select":
            idx = _coerce_int(kw_args.get("index", pos_args[0] if len(pos_args) >= 1 else None))
            val = kw_args.get("value", pos_args[1] if len(pos_args) >= 2 else None)
            if idx is not None and val is not None:
                return Action(kind="select", index=idx, value=str(val), thought=thought, raw=raw)
        elif kind == "press_key":
            key = kw_args.get("key", pos_args[0] if pos_args else raw_args.strip("\"'"))
            if key:
                return Action(kind="press_key", key=str(key), thought=thought, raw=raw)
        elif kind == "scroll":
            dy = _coerce_int(kw_args.get("dy", pos_args[0] if pos_args else raw_args))
            if dy is not None:
                return Action(kind="scroll", dy=dy, thought=thought, raw=raw)
        elif kind == "wait":
            ms = _coerce_int(kw_args.get("ms", pos_args[0] if pos_args else raw_args))
            if ms is not None:
                return Action(kind="wait", ms=ms, thought=thought, raw=raw)
        elif kind == "done":
            summary = kw_args.get("summary", pos_args[0] if pos_args else raw_args.strip("\"'"))
            return Action(kind="done", text=str(summary), thought=thought, raw=raw)
        elif kind == "give_up":
            reason = kw_args.get("reason", pos_args[0] if pos_args else raw_args.strip("\"'"))
            return Action(kind="give_up", text=str(reason), thought=thought, raw=raw)

    return Action(
        kind="invalid",
        thought=raw[:200],
        raw=raw,
        parse_error="Could not parse valid JSON or action call from model reply",
    )


def _normalize_key(key: str) -> tuple[str, str, int, str]:
    """Map human key names to CDP (key, code, windowsVirtualKeyCode, text)."""
    cleaned = key.strip()
    lower = cleaned.lower()
    mapping: dict[str, tuple[str, str, int, str]] = {
        " ": (" ", "Space", 32, " "),
        "space": (" ", "Space", 32, " "),
        "spacebar": (" ", "Space", 32, " "),
        "enter": ("Enter", "Enter", 13, "\r"),
        "return": ("Enter", "Enter", 13, "\r"),
        "escape": ("Escape", "Escape", 27, ""),
        "esc": ("Escape", "Escape", 27, ""),
        "arrowleft": ("ArrowLeft", "ArrowLeft", 37, ""),
        "left": ("ArrowLeft", "ArrowLeft", 37, ""),
        "arrowright": ("ArrowRight", "ArrowRight", 39, ""),
        "right": ("ArrowRight", "ArrowRight", 39, ""),
        "arrowup": ("ArrowUp", "ArrowUp", 38, ""),
        "up": ("ArrowUp", "ArrowUp", 38, ""),
        "arrowdown": ("ArrowDown", "ArrowDown", 40, ""),
        "down": ("ArrowDown", "ArrowDown", 40, ""),
        "tab": ("Tab", "Tab", 9, ""),
        "backspace": ("Backspace", "Backspace", 8, ""),
    }
    if lower in mapping:
        return mapping[lower]
    if len(cleaned) == 1:
        return (cleaned, f"Key{cleaned.upper()}", ord(cleaned.upper()), cleaned)
    return (cleaned, cleaned, 0, "")


class A11yDriver:
    """Drives a live browser tab over CDP using ONLY user-visible elements and actions."""

    def __init__(
        self,
        cdp: CDPClient,
        *,
        viewport: tuple[int, int] = (VIEWPORT_WIDTH, VIEWPORT_HEIGHT),
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self.cdp = cdp
        self.viewport = viewport
        self._sleep = sleeper
        self._last_observation: Observation | None = None

    @property
    def last_observation(self) -> Observation | None:
        return self._last_observation

    def ensure_phone_viewport(self) -> None:
        """Enforce the 430x932 phone viewport via CDP Emulation."""
        w, h = self.viewport
        self.cdp.send(
            "Emulation.setDeviceMetricsOverride",
            {
                "width": w,
                "height": h,
                "deviceScaleFactor": 1,
                "mobile": True,
            },
            timeout=10.0,
        )

    def navigate(self, url: str, settle_s: float = 1.0) -> None:
        self.ensure_phone_viewport()
        self.cdp.navigate(url)
        if settle_s > 0:
            self._sleep(settle_s)

    def observe(self, *, capture_screenshot: bool = True) -> Observation:
        """Capture the current phone screenshot and visible interactive element list."""
        raw = self.cdp.evaluate(_EXTRACT_OBSERVATION_JS, await_promise=False, timeout=15.0)
        if not isinstance(raw, dict):
            raise CDPError(f"Unexpected observation payload: {raw!r}")

        elements: list[A11yElement] = []
        for item in raw.get("elements") or []:
            bb = item.get("bbox") or {}
            opts = tuple(
                {"value": str(o.get("value", "")), "label": str(o.get("label", ""))}
                for o in (item.get("options") or [])
            )
            elements.append(
                A11yElement(
                    index=int(item["index"]),
                    role=str(item.get("role", "button")),
                    label=str(item.get("label", "")),
                    bbox=BBox(
                        x=int(bb.get("x", 0)),
                        y=int(bb.get("y", 0)),
                        w=int(bb.get("w", 0)),
                        h=int(bb.get("h", 0)),
                    ),
                    disabled=bool(item.get("disabled", False)),
                    pressed=item.get("pressed"),
                    expanded=item.get("expanded"),
                    value=item.get("value"),
                    options=opts,
                    in_dialog=item.get("in_dialog"),
                )
            )

        png = self.cdp.screenshot_png() if capture_screenshot else b""
        vp = raw.get("viewport") or {}
        obs = Observation(
            title=str(raw.get("title", "")),
            viewport=(
                int(vp.get("width", self.viewport[0])),
                int(vp.get("height", self.viewport[1])),
            ),
            active_dialog=raw.get("active_dialog"),
            active_tab=raw.get("active_tab"),
            busy=bool(raw.get("busy", False)),
            visible_text=[str(t) for t in (raw.get("visible_text") or [])],
            elements=elements,
            screenshot_png=png,
        )
        self._last_observation = obs
        return obs

    def _dispatch_mouse_click(self, x: float, y: float) -> None:
        self.cdp.send("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y}, timeout=5.0)
        self.cdp.send(
            "Input.dispatchMouseEvent",
            {"type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1},
            timeout=5.0,
        )
        self.cdp.send(
            "Input.dispatchMouseEvent",
            {"type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1},
            timeout=5.0,
        )

    def click(self, index: int) -> ActionResult:
        act = Action(kind="click", index=index)
        obs = self._last_observation
        if obs is None:
            return ActionResult(ok=False, action=act, outcome="No screen observation available", is_misclick=True)
        elem = obs.element_by_index(index)
        if elem is None:
            return ActionResult(
                ok=False,
                action=act,
                outcome=f"No visible element with index [{index}]",
                is_misclick=True,
            )
        if elem.disabled:
            return ActionResult(
                ok=False,
                action=act,
                outcome=f"Element [{index}] ({elem.label}) is disabled",
                is_misclick=True,
                target_label=elem.label,
                target_role=elem.role,
            )
        cx, cy = elem.bbox.center
        self._dispatch_mouse_click(cx, cy)
        self._sleep(0.15)
        return ActionResult(
            ok=True,
            action=act,
            outcome=f"Clicked [{index}] {elem.role} {elem.label!r}",
            target_label=elem.label,
            target_role=elem.role,
        )

    def type(self, index: int, text: str) -> ActionResult:
        act = Action(kind="type", index=index, text=text)
        obs = self._last_observation
        if obs is None:
            return ActionResult(ok=False, action=act, outcome="No screen observation available", is_misclick=True)
        elem = obs.element_by_index(index)
        if elem is None:
            return ActionResult(
                ok=False,
                action=act,
                outcome=f"No visible element with index [{index}]",
                is_misclick=True,
            )
        if elem.disabled:
            return ActionResult(
                ok=False,
                action=act,
                outcome=f"Element [{index}] ({elem.label}) is disabled",
                is_misclick=True,
                target_label=elem.label,
                target_role=elem.role,
            )
        if elem.role not in TYPABLE_ROLES:
            return ActionResult(
                ok=False,
                action=act,
                outcome=f"Element [{index}] ({elem.role} {elem.label!r}) cannot be typed into",
                is_misclick=True,
                target_label=elem.label,
                target_role=elem.role,
            )

        js = f"""(() => {{
          const el = document.querySelector('[data-a11y-idx="{index}"]');
          if (!el) return {{ ok: false, reason: 'Element disappeared' }};
          el.focus();
          const proto = el.tagName === 'TEXTAREA'
            ? HTMLTextAreaElement.prototype
            : HTMLInputElement.prototype;
          const desc = Object.getOwnPropertyDescriptor(proto, 'value');
          if (desc && desc.set) desc.set.call(el, {json.dumps(text)});
          else el.value = {json.dumps(text)};
          el.dispatchEvent(new Event('input', {{ bubbles: true }}));
          el.dispatchEvent(new Event('change', {{ bubbles: true }}));
          return {{ ok: true, value: String(el.value) }};
        }})()"""
        res = self.cdp.evaluate(js, await_promise=False, timeout=10.0)
        if not isinstance(res, dict) or not res.get("ok"):
            return ActionResult(
                ok=False,
                action=act,
                outcome=f"Failed to type into [{index}] ({elem.label}): {res}",
                is_misclick=True,
                target_label=elem.label,
                target_role=elem.role,
            )
        self._sleep(0.1)
        return ActionResult(
            ok=True,
            action=act,
            outcome=f"Typed {text!r} into [{index}] {elem.label!r}",
            target_label=elem.label,
            target_role=elem.role,
        )

    def select(self, index: int, value: str) -> ActionResult:
        act = Action(kind="select", index=index, value=value)
        obs = self._last_observation
        if obs is None:
            return ActionResult(ok=False, action=act, outcome="No screen observation available", is_misclick=True)
        elem = obs.element_by_index(index)
        if elem is None:
            return ActionResult(
                ok=False,
                action=act,
                outcome=f"No visible element with index [{index}]",
                is_misclick=True,
            )
        if elem.disabled or elem.role != "combobox":
            return ActionResult(
                ok=False,
                action=act,
                outcome=f"Element [{index}] ({elem.role} {elem.label!r}) is not a selectable dropdown",
                is_misclick=True,
                target_label=elem.label,
                target_role=elem.role,
            )

        # Match requested value against available options (exact value, exact label, case-insensitive, substring)
        chosen_val: str | None = None
        chosen_lbl: str = ""
        want = value.strip()
        want_lo = want.lower()
        for matcher in (
            lambda o: o["value"] == want or o["label"] == want,
            lambda o: o["value"].lower() == want_lo or o["label"].lower() == want_lo,
            lambda o: want_lo and (want_lo in o["label"].lower() or want_lo in o["value"].lower()),
        ):
            for opt in elem.options:
                if matcher(opt):
                    chosen_val = opt["value"]
                    chosen_lbl = opt["label"]
                    break
            if chosen_val is not None:
                break

        if chosen_val is None:
            return ActionResult(
                ok=False,
                action=act,
                outcome=f"Option {value!r} not found in [{index}] ({elem.label})",
                is_misclick=True,
                target_label=elem.label,
                target_role=elem.role,
            )

        js = f"""(() => {{
          const el = document.querySelector('[data-a11y-idx="{index}"]');
          if (!el || el.tagName !== 'SELECT') return {{ ok: false, reason: 'Dropdown disappeared' }};
          el.focus();
          el.value = {json.dumps(chosen_val)};
          el.dispatchEvent(new Event('input', {{ bubbles: true }}));
          el.dispatchEvent(new Event('change', {{ bubbles: true }}));
          return {{ ok: true, value: el.value }};
        }})()"""
        res = self.cdp.evaluate(js, await_promise=False, timeout=10.0)
        if not isinstance(res, dict) or not res.get("ok"):
            return ActionResult(
                ok=False,
                action=act,
                outcome=f"Failed to select {value!r} on [{index}]: {res}",
                is_misclick=True,
                target_label=elem.label,
                target_role=elem.role,
            )
        self._sleep(0.2)
        return ActionResult(
            ok=True,
            action=act,
            outcome=f"Selected {chosen_lbl!r} in [{index}] {elem.label!r}",
            target_label=elem.label,
            target_role=elem.role,
        )

    def press_key(self, key: str) -> ActionResult:
        act = Action(kind="press_key", key=key)
        cdp_key, code, vk, text = _normalize_key(key)
        self.cdp.send(
            "Input.dispatchKeyEvent",
            {
                "type": "keyDown",
                "key": cdp_key,
                "code": code,
                "windowsVirtualKeyCode": vk,
                "text": text,
            },
            timeout=5.0,
        )
        self.cdp.send(
            "Input.dispatchKeyEvent",
            {
                "type": "keyUp",
                "key": cdp_key,
                "code": code,
                "windowsVirtualKeyCode": vk,
            },
            timeout=5.0,
        )
        self._sleep(0.15)
        return ActionResult(ok=True, action=act, outcome=f"Pressed key {key!r}")

    def scroll(self, dy: int) -> ActionResult:
        act = Action(kind="scroll", dy=dy)
        js = f"""(() => {{
          const openDialogs = [...document.querySelectorAll('dialog[open]')];
          const target = openDialogs.length
            ? openDialogs[openDialogs.length - 1]
            : (document.getElementById('thread') || document.scrollingElement || document.documentElement);
          const before = target.scrollTop;
          target.scrollBy(0, {int(dy)});
          const after = target.scrollTop;
          return {{ before, after, moved: after !== before }};
        }})()"""
        res = self.cdp.evaluate(js, await_promise=False, timeout=10.0)
        moved = bool(isinstance(res, dict) and res.get("moved"))
        self._sleep(0.1)
        return ActionResult(
            ok=True,
            action=act,
            outcome=f"Scrolled by {dy}px" + ("" if moved else " (already at scroll boundary)"),
            is_no_op=not moved,
        )

    def wait(self, ms: int) -> ActionResult:
        clamped = max(MIN_WAIT_MS, min(MAX_WAIT_MS, int(ms)))
        act = Action(kind="wait", ms=clamped)
        self._sleep(clamped / 1000.0)
        return ActionResult(ok=True, action=act, outcome=f"Waited {clamped} ms")

    def done(self, summary: str) -> ActionResult:
        act = Action(kind="done", text=summary)
        return ActionResult(ok=True, action=act, outcome=f"Done: {summary}", terminal=True)

    def give_up(self, reason: str) -> ActionResult:
        act = Action(kind="give_up", text=reason)
        return ActionResult(ok=False, action=act, outcome=f"Gave up: {reason}", terminal=True)

    def execute(self, action: Action) -> ActionResult:
        """Execute a parsed Action against the live tab."""
        if action.kind == "click" and action.index is not None:
            return self.click(action.index)
        if action.kind == "type" and action.index is not None:
            return self.type(action.index, action.text)
        if action.kind == "select" and action.index is not None:
            return self.select(action.index, action.value)
        if action.kind == "press_key":
            return self.press_key(action.key)
        if action.kind == "scroll":
            return self.scroll(action.dy)
        if action.kind == "wait":
            return self.wait(action.ms)
        if action.kind == "done":
            return self.done(action.text)
        if action.kind == "give_up":
            return self.give_up(action.text)
        return ActionResult(
            ok=False,
            action=action,
            outcome=action.parse_error or f"Invalid action: {action.kind}",
            is_misclick=True,
        )


__all__ = [
    "BUSY_TEXT_MARKERS",
    "VALID_ACTIONS",
    "VIEWPORT_HEIGHT",
    "VIEWPORT_WIDTH",
    "A11yDriver",
    "A11yElement",
    "Action",
    "ActionResult",
    "BBox",
    "BrowserController",
    "CDPClient",
    "CDPError",
    "Observation",
    "parse_agent_action",
]
