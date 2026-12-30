// The timeline (/line/): the song in Live as lanes under a ruler, and one command line to the agent.
// The agent changes the timeline with its `timeline` tool (line.apply); the app keeps the marks, notes and lanes per
// set (zpkt.app.line_commands), each change a History row, so undo, redo and the song's versions are the app's own.
// This page draws that state, says the agent's sentence as a caption, and carries out focus, play and stop for the
// turns it sent. The head has the song (open, save, save as a version, new), undo and redo, and Listen.
(() => {
  "use strict";
  const $ = s => document.querySelector(s);
  const API = "/app/ask/api";
  const L = {
    song: null,          // arrangement.read: {bars, beats_per_bar, tracks, locators}
    state: {},           // the app's state (set, tempo, pos, playing)
    view: null,          // [first bar, last bar] in view; null: the whole song
    marks: [], notes: [], lanes: [],   // the app's state for the set (line.read)
    pins: [],            // earlier commands: {bar, cmd, say}
    sid: null, next: 0, running: false, turn: null, started: 0, mine: false, turnBar: null,
    hist: null, songs: null, projects: null, sheet: false, busy: "", elsewhere: "", closed: "", ask: null,
    shapes: new Map(),   // file|bpm -> render.measure shape (or a promise)
    rows: null,          // [first track row, rows in view]; null: all the tracks
    clips: {},           // arrangement.clips: region id -> what the clip plays (audio file and warp, or notes)
    peaks: new Map(),    // file -> arrangement.peaks {rate, peaks} (or a promise, or null when it failed)
  };

  async function command(kind, args = {}) {
    try {
      const r = await fetch("/api/command", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({kind, args})});
      return {ok: r.ok, body: await r.json()};
    } catch (e) { return {ok: false, offline: true, body: {error: "The app did not answer."}}; }
  }

  const T = window.zpktTimeline(L, {
    command, pin: p => caption(p), seek: beat => move("seek", {beat}),
    head: () => { keys(); loopDraw(); },
    tracks: all => all.filter(t => !/^mon /.test(t.name)),  // the monitors in Live are no part of the song
  });
  const {esc, per, span, xv, draw, head, setRows, region, loadClips, clipPanel, closeClip} = T;

  // ---- the loop (Anthony, 6 December 2026: "Timeline needs to indicate and let me control looping"): Live's loop
  // brace along the ruler's foot, lit and shading the bars it holds while Live loops. The loop key switches it on
  // and off; its edges drag to new bars and its middle moves it, in whole bars (whole beats zoomed in to 8 bars or
  // fewer). Live's own changes come back as Live reports them. A move of the transport (steps.loop): no History row.
  const loopOn = () => !!L.state.loop && L.state.loop !== "off";
  const loopSpan = () => L.lp || L.state.loop_span;  // [start, length] in beats; L.lp while a hand moves it
  function loopDraw() {
    const el = $("#tlloop"), k = $("#tloop"), sp = loopSpan(), tr = document.querySelector(".ruler .tr");
    k.setAttribute("aria-pressed", String(loopOn()));
    k.setAttribute("aria-label", loopOn() ? "Stop looping" : "Loop");
    if (!sp || !tr || !L.song) { el.hidden = true; return; }
    const [a, z] = span(), from = sp[0] / per() + 1, to = (sp[0] + sp[1]) / per() + 1;
    if (to <= a || from >= z + 1) { el.hidden = true; return; }
    const r = tr.getBoundingClientRect(), o = $("#tl").getBoundingClientRect(), cl = r.left - o.left;
    const x0 = cl + r.width * xv(from) / 100, x1 = cl + r.width * xv(to) / 100;
    const l0 = Math.max(x0, cl), l1 = Math.min(x1, cl + r.width);
    el.hidden = false;
    el.classList.toggle("on", loopOn());
    el.style.top = `${r.top - o.top}px`;
    el.style.left = `${l0}px`;
    el.style.width = `${Math.max(2, l1 - l0)}px`;
    el.querySelector('[data-lh="a"]').hidden = x0 < cl - 1;  // an edge out of view has no handle
    el.querySelector('[data-lh="z"]').hidden = x1 > cl + r.width + 1;
  }
  async function loopTo(on, start, length) {
    const was = L.state.loop_span, wasOn = L.state.loop;
    L.state.loop_span = [start, length]; L.state.loop = on ? (loopOn() ? L.state.loop : "on") : "off"; L.lp = null;
    loopDraw();  // drawn at once; Live's report follows
    const r = await command("steps.loop", {was: {on, start, length}});
    if (!r.ok) {
      L.state.loop_span = was; L.state.loop = wasOn; loopDraw();
      caption({bar: null, cmd: "Loop", say: r.body.error || "Live did not answer."}, true);
    }
  }
  $("#tloop").addEventListener("click", () => {
    const sp = L.state.loop_span, [a, z] = span();
    if (loopOn() || (sp && sp[0] + sp[1] > (a - 1) * per() && sp[0] < z * per())) {
      return loopTo(!loopOn(), sp ? sp[0] : 0, sp ? sp[1] : 4 * per());
    }
    // switched on with the loop nowhere in view: it loops the whole bars in view (at most 8)
    const first = Math.ceil(a - 1e-6), n = Math.max(1, Math.min(8, Math.floor(z + 1 - first + 1e-6)));
    return loopTo(true, (first - 1) * per(), n * per());
  });
  let lg = null;  // the hand on the loop: {h: a | z | m, x, sp, moved}
  const lpEl = $("#tlloop");
  lpEl.addEventListener("pointerdown", e => {
    const h = e.target.closest("[data-lh]");
    if (!h || !L.state.loop_span) return;
    e.preventDefault(); e.stopPropagation();
    T.hold();
    h.setPointerCapture(e.pointerId);
    lg = {h: h.dataset.lh, x: e.clientX, sp: [...L.state.loop_span], moved: false};
    lpEl.classList.add("drag");
  });
  lpEl.addEventListener("pointermove", e => {
    const tr = document.querySelector(".ruler .tr");
    if (!lg || !tr) return;
    const [a, z] = span(), r = tr.getBoundingClientRect();
    if (!lg.moved && Math.abs(e.clientX - lg.x) < 3) return;
    lg.moved = true;
    const db = (e.clientX - lg.x) / r.width * (z - a + 1) * per();
    const q = z - a + 1 <= 8 ? 1 : per(), snap = v => Math.round(v / q) * q;
    let s = lg.sp[0], end = lg.sp[0] + lg.sp[1];
    if (lg.h === "m") { s = Math.max(0, snap(s + db)); end = s + lg.sp[1]; }
    else if (lg.h === "a") s = Math.max(0, Math.min(snap(s + db), end - q));
    else end = Math.max(snap(end + db), s + q);
    L.lp = [s, end - s];
    loopDraw();
  });
  const lpUp = () => {
    if (!lg) return;
    const moved = lg.moved, sp = L.lp;
    lg = null; lpEl.classList.remove("drag");
    if (moved && sp) loopTo(loopOn(), sp[0], sp[1]);
    else { L.lp = null; loopDraw(); }
  };
  lpEl.addEventListener("pointerup", lpUp);
  lpEl.addEventListener("pointercancel", lpUp);

  function facts() {
    const set = (L.song && L.song.set) || L.state.set || "";
    $("#lset").textContent = set ? titleOf(set) : "Timeline";  // the song's title, as /app/ shows it
    $("#lfacts").textContent = [L.state.tempo ? `${+(+L.state.tempo).toFixed(2)} BPM` : "", L.song ? `${L.song.bars} bars` : ""].filter(Boolean).join(" · ");
  }

  // The timeline's agent runs on Sonnet 5.5 (Anthony, 5 December 2026: "I want to use sonnet 5.5"); Ask keeps its own.
  const MODEL = "claude-sonnet-5-5";

  // ---- the activity line (Anthony, 5 December 2026: "Show me thinking and activity in a scrolling and looping ...
  // marquee where the current activity line is. Don't obscure the timeline anymore"). Nothing is drawn over the
  // timeline: while a turn runs the line follows the newest thinking, activity or answer (its end in view); the last
  // answer, thinking line or summary then loops until the next command.
  // It always scrolls, at one readable speed (Anthony, 5 December 2026: "always scrolls at a standard, readable
  // speed"): MQ_PX_S pixels a second, whatever the length, looping. Words added while the answer streams join the end
  // without a jump; a new text starts from the left.
  const MQ_PX_S = 90;  // 1.5x the first 60 (Anthony, 6 December 2026: "narrow font and move 1.5X speed")
  const still = matchMedia("(prefers-reduced-motion: reduce)");
  let mqText = "", mqKind = "", mqX = 0, mqW = 0, mqT = 0;
  function tick(text, kind, live) {
    text = String(text || "").replace(/\s+/g, " ").trim();
    if (live) text = text.slice(-240);  // the newest words; the whole answer loops once the turn is over
    if (text === mqText && kind === mqKind) return;
    if (!text.startsWith(mqText) || kind !== mqKind) mqX = 0;  // a new line starts at the left
    mqText = text; mqKind = kind;
    const m = $("#mq"), t = $("#mqt");
    m.className = kind || "say";
    if (still.matches || !text) { t.textContent = text; t.style.transform = ""; mqW = 0; return; }
    t.innerHTML = `<span class="c">${esc(text)}</span><span class="gap"></span>`;
    mqW = Math.max(1, t.scrollWidth);
    const copies = Math.ceil(m.clientWidth / mqW) + 1;  // enough to fill the line while it moves
    t.innerHTML = `<span class="c">${esc(text)}</span><span class="gap"></span>` + Array(copies).join(`<span class="c" aria-hidden="true">${esc(text)}</span><span class="gap"></span>`);  // read once
    mqX %= mqW;
  }
  function roll(now) {
    const dt = mqT ? Math.min(0.1, (now - mqT) / 1000) : 0;
    mqT = now;
    if (mqW && !still.matches) {
      mqX = (mqX + MQ_PX_S * dt) % mqW;
      $("#mqt").style.transform = `translateX(${-mqX}px)`;
    }
    requestAnimationFrame(roll);
  }
  requestAnimationFrame(roll);
  // what used to be a caption on the timeline: the command, then its answer, on the activity line
  function caption(p, bad, going) {
    tick(p.cmd && !going ? `${p.cmd} — ${p.say || ""}` : p.say, bad ? "bad" : "say", !!going);
  }
  // ---- transport (Anthony, 5 December 2026: "Add transport controls"): to the start, play / stop, and a tap on the
  // ruler puts the playhead on that bar. The person's own acts ("transport" from you), as on /app/.
  function keys() {
    const on = !!L.state.playing, k = $("#tplay");
    k.setAttribute("aria-pressed", String(on));
    k.setAttribute("aria-label", on ? "Stop" : "Play");
    $("#tplayicon").setAttribute("d", on ? "M7 7h10v10H7z" : "M8 5v14l11-7z");
  }
  async function move(action, args) {
    const r = await command("transport", {action, ...(args || {})});
    if (!r.ok) caption({bar: null, cmd: "Transport", say: r.body.error || "Live did not answer."}, true);
    else if (action === "play" || action === "stop") { L.state.playing = action === "play"; keys(); }
  }
  $("#tplay").addEventListener("click", () => move(L.state.playing ? "stop" : "play"));
  $("#tstart").addEventListener("click", () => move("seek", {beat: 0}));

  // ---- the timeline's state: the app's (line.read), changed by line.apply ------------------------------------------
  const keyOf = l => `${l.file}|${l.bpm || ""}`;
  async function loadLine() {
    const r = await command("line.read");
    if (!r.ok) return;
    const st = r.body.state, was = new Map(L.lanes.map(l => [keyOf(l), l]));
    const before = new Set(L.marks.concat(L.notes).map(m => JSON.stringify(m.bars)));
    L.marks = st.marks; L.notes = st.notes;
    L.lanes = st.lanes.map(l => { const o = was.get(keyOf(l)); return {...l, shape: o ? o.shape : null, error: o ? o.error : ""}; });
    if (L.mine && L.turnBar == null) {  // the first bar this turn marked places its caption and pin
      const added = L.marks.concat(L.notes).find(m => !before.has(JSON.stringify(m.bars)));
      if (added) L.turnBar = added.bars[0];
    }
    draw(); measureLanes();
  }
  // focus, play and stop: what the page that asked does
  function pageAct(acts) {
    for (const a of acts) {
      const bars = Array.isArray(a.bars) ? a.bars : null;
      if (a.do === "focus") L.view = !bars ? null : [Math.max(1, bars[0]), Math.max(bars[0], bars[1])];
      else if (a.do === "play") { (bars ? command("transport", {action: "seek", beat: (bars[0] - 1) * per()}) : Promise.resolve()).then(() => command("transport", {action: "play"})); }
      else if (a.do === "stop") command("transport", {action: "stop"});
      if (bars && L.mine && L.turnBar == null) L.turnBar = bars[0];
    }
    draw();
  }

  async function measureLanes() {
    for (const l of L.lanes) {
      if (l.shape || l.error) continue;
      const key = keyOf(l);
      if (!L.shapes.has(key)) L.shapes.set(key, command("render.measure", {file: l.file, detail: "shape", ...(l.bpm ? {bpm: l.bpm} : {})}));
      const r = await L.shapes.get(key);
      if (r.ok && r.body.bars) l.shape = r.body; else l.error = (r.body && r.body.error) || "could not measure";
      draw();
    }
  }

  // ---- the conversation -------------------------------------------------------------------------------------------
  function busy(on, what, kind) {
    L.running = on;
    document.querySelector("#tick .pulse").hidden = !on;
    $("#cmdgo").disabled = on;
    if (!on) $("#cmdsec").textContent = "";
    if (on && what) tick(what, kind || "act", true);
    if (on && !L.started) L.started = Date.now();
    if (!on) L.started = 0;
  }
  setInterval(() => { if (L.running && L.started) $("#cmdsec").textContent = `${Math.round((Date.now() - L.started) / 1000)} s`; }, 500);

  const TOOL_WORDS = [[/state/i, "Reading Live"], [/bounce/i, "Bouncing"], [/measure/i, "Measuring"], [/change_live/i, "Changing Live"], [/propose/i, "Changing Live"], [/Bash|shell/i, "Working"], [/Read|Grep|Glob/i, "Reading files"]];
  const toolWord = n => (TOOL_WORDS.find(([r]) => r.test(n || "")) || [0, "Working"])[1];

  // A change of Live in detail (Anthony, 5 December 2026: "Make changing live say more detail"): the agent's few
  // words (`why`) beside "Changing Live", and what each step does in the caption, at the bar it names.
  function stepWords(st) {
    if (!st || typeof st !== "object") return "";
    if (st.does || st.text) return String(st.does || st.text);
    const skip = new Set(["code", "params", "args", "name"]);
    return Object.entries(st).filter(([k]) => !skip.has(k)).map(([k, v]) => `${k} ${typeof v === "object" ? JSON.stringify(v) : v}`).join(", ") + ".";
  }
  function liveChange(e) {
    if (!/change_live|propose_live/i.test(e.tool_name || "")) return null;
    const p = e.parameters || {}, steps = Array.isArray(p.steps) ? p.steps : [];
    const words = steps.map(stepWords).filter(Boolean);
    const bars = steps.map(st => st && st.args && Number(st.args.bar)).filter(b => b >= 1);
    return {why: String(p.why || ""), steps: words.length > 3 ? `${words.slice(0, 3).join(" ")} And ${words.length - 3} more.` : words.join(" "), bar: bars.length ? Math.min(...bars) : null};
  }
  const lastLine = t => { const ls = String(t || "").split(/\n+/).map(x => clean(x)).filter(Boolean); return ls.length ? ls[ls.length - 1] : ""; };
  const clean = t => t.replace(/```[\s\S]*?(```|$)/g, "").replace(/[*_`#]/g, "").replace(/\s+/g, " ").trim();
  // one event of the conversation, as it comes (the replay at the start only finds whether a turn is running)
  function take(e, live) {
    if (e.type === "prompt") { L.turn = {cmd: e.text.replace(/\n\n\[timeline:[^\]]*\]$/, ""), text: "", next: false, thought: "", act: "", gist: "", gistKind: "think"}; if (live) busy(true, "Thinking", "think"); return; }
    if (!L.turn) return;
    if (e.type !== "message" && e.type !== "gist" && L.turn.text) L.turn.next = true;
    if (e.type === "thought") {  // the raw thinking is not shown: Haiku's plain line for it comes as a gist
      L.turn.thought = e.delta ? L.turn.thought + e.content : e.content;
      return;
    }
    // Haiku's line for a thought, a tool call or its result (ask/gist.py; Anthony, 6 December 2026: "summarized by
    // a haiku ... brevity and plain language"). The agent's own words, below, stay word for word.
    if (e.type === "gist") {
      L.turn.gist = e.text;
      L.turn.gistKind = e.of === "thought" ? "think" : "act";  // a summary of a tool call is a tool call
      if (live) tick(e.text, L.turn.gistKind, true);
      return;
    }
    // The answer is the agent's last message, not all its messages run together (an early "rerunning" note
    // stuck to the answer): any other event between two messages starts a new one.
    if (e.type === "message" && e.role === "assistant") {
      L.turn.text = e.delta && !L.turn.next ? L.turn.text + e.content : e.content;
      L.turn.next = false;
      if (live) { const say = clean(L.turn.text); if (say) tick(say, "say", true); }
      return;
    }
    if (e.type === "tool_use" && live) {
      const change = liveChange(e), word = toolWord(e.tool_name);
      if (change && L.mine && change.bar != null && L.turnBar == null) L.turnBar = change.bar;
      L.turn.act = change && change.why ? change.why : word;  // the gist for this call follows in a second
      return busy(true, L.turn.act);
    }
    if (e.type === "permission") { L.ask = e; askCard(); if (live) busy(true, "Asking you"); return; }
    if (e.type === "permission_answer") { if (L.ask && L.ask.id === e.id) { L.ask = null; askCard(); if (live) busy(true, e.answered === "no" ? "Thinking" : "Changing Live"); } return; }
    if (e.type === "run_end" || e.type === "error") {
      const say = clean(L.turn.text), stopped = !!e.signal || e.code === 143, failed = !stopped && (e.type === "error" || (e.error && !say));
      const last = say || L.turn.gist || lastLine(L.turn.thought) || L.turn.act || (stopped ? "Stopped." : failed ? "That did not work." : "Done.");
      // loops until the next command; a turn that ended before this page loaded is not said again (a fresh load showed
      // yesterday's last answer)
      if (live) tick(last, failed ? "bad" : say ? "say" : last === L.turn.gist ? L.turn.gistKind : last === L.turn.act ? "act" : "think", false);
      if (live && L.mine) {
        L.pins.push({bar: L.turnBar != null ? L.turnBar : span()[0], cmd: L.turn.cmd, say: last});
        if (L.pins.length > 40) L.pins.shift();
      }
      L.turn = null; L.ask = null; askCard();
      if (live) { busy(false); L.mine = false; L.turnBar = null; draw(); }
    }
  }

  // The agent asks before it changes Live in a way History cannot take back (propose_live), or for anything else the
  // tool gate holds. The page shows the card and answers it: "Do it" or "Don't". "Always" stays on /app/'s Ask.
  function askCard() {
    const el = $("#lask"), e = L.ask;
    el.hidden = !e;
    if (!e) { el.innerHTML = ""; return; }
    const t = e.tool || {}, steps = t.steps || [];
    const items = steps.length
      ? steps.map(st => `<li>${esc(st.text || st.name || "")}${st.no_undo ? "<small>no undo</small>" : ""}</li>`).join("")
      : (t.paths || []).map(x => `<li>${esc(x)}</li>`).join("");
    const opts = (e.options || []).filter(o => o.kind === "allow_once" || o.kind === "reject_once");
    el.innerHTML = `<b id="laskt">${esc(t.title || t.why || "The agent asks to go on")}</b>${items ? `<ol>${items}</ol>` : ""}<div class="ko">${opts.map(o => `<button type="button" class="${o.kind === "allow_once" ? "do" : ""}" data-o="${esc(o.id)}">${esc(o.name)}</button>`).join("")}</div>`;
  }
  $("#lask").addEventListener("click", async ev => {
    const b = ev.target.closest("[data-o]");
    if (!b || !L.ask) return;
    const id = L.ask.id;
    $("#lask").querySelectorAll("button").forEach(x => { x.disabled = true; });
    const r = await fetch(`${API}/sessions/${L.sid}/permission`, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({id, option: b.dataset.o})}).catch(() => null);
    if (!r || !r.ok) {
      if (L.ask && L.ask.id === id) { L.ask = null; askCard(); }
      caption({bar: null, cmd: "Answer", say: "That question had already ended."}, true);
    }
  });

  async function openConversation() {
    const m = await (await fetch(`${API}/main?kind=line`)).json();
    L.sid = m.session.id;
    const page = await (await fetch(`${API}/sessions/${L.sid}/events?turns=1`)).json();
    for (const e of page.events || []) take(e, false);
    L.next = page.next || 0;
    if (page.running) busy(true, "Working");
    const es = new EventSource(`${API}/sessions/${L.sid}/stream?from=${L.next}`);
    es.onmessage = ev => take(JSON.parse(ev.data), true);
    es.addEventListener("state", ev => { const s = JSON.parse(ev.data); if (!s.running && L.running && !L.turn) busy(false); });
  }

  $("#cmd").addEventListener("submit", async e => {
    e.preventDefault();
    if (L.running) return;  // a turn runs to its end: there is no stop (Anthony, 5 December 2026: "Remove stop button altogether")
    const text = $("#cmdin").value.trim();
    if (!text || !L.sid) return;
    const [a, z] = span();
    const set = (L.song && L.song.set) || L.state.set || "?";
    const marks = L.marks.map(m => `${m.label || "mark"} ${m.bars[0]}-${m.bars[1]}`).join(", ");
    const oc = region(L.open);
    const clip = oc ? `; clip open: ${oc.t.name} / ${oc.r.name || "clip"}, bars ${Math.round(oc.r.start / per()) + 1}-${Math.max(Math.round(oc.r.start / per()) + 1, Math.round(oc.r.end / per()))}` : "";
    const ctx = `[timeline: ${set}, bars ${Math.round(a)}-${Math.round(z)} in view${marks ? `; marks: ${marks}` : ""}${L.lanes.length ? `; lanes: ${L.lanes.map(l => `${l.name} = ${l.file}`).join("; ")}` : ""}${clip}]`;
    busy(true, "Sending"); L.mine = true; L.turnBar = null;
    const r = await fetch(`${API}/sessions/${L.sid}/messages`, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({prompt: `${text}\n\n${ctx}`, engine: "claude", model: MODEL, mode: "auto"})});
    if (r.ok) $("#cmdin").value = "";
    else { busy(false); L.mine = false; const b = await r.json().catch(() => ({})); caption({bar: null, cmd: text, say: b.error || "The agent did not start."}, true); }
  });

  // ---- undo and redo: the app's History, the same steps as on /app/ (timeline changes and Live's together) ----------
  // History as the app has it; when the app does not answer, asked again every few seconds until it does, so the keys
  // never stay off after a lost connection
  let histRetry = 0, stepping = false;
  async function loadHist() {
    clearTimeout(histRetry);
    try {
      const r = await fetch("/api/history");
      if (r.ok) { L.hist = await r.json(); undoKeys(); return true; }
    } catch (e) { /* the app did not answer */ }
    histRetry = setTimeout(loadHist, 3000);
    return false;
  }
  const histWords = p => (p ? String(p.words || p.label || p.why || "") : "");
  function undoKeys() {
    const h = L.hist || {};
    $("#lundo").disabled = stepping || !h.can_undo; $("#lredo").disabled = stepping || !h.can_redo;
    $("#lundo").setAttribute("aria-label", h.can_undo ? `Undo ${histWords(h.undo)}`.trim() : "Undo");
    $("#lredo").setAttribute("aria-label", h.can_redo ? `Redo ${histWords(h.redo)}`.trim() : "Redo");
  }
  // The row this page shows next goes with the ask (expect): when another tab, an agent or the MiniLab moved History
  // on, the app steps nothing and says what is next now. The caption names the row the app stepped, from its reply.
  async function step(kind) {
    const undo = kind === "history.undo", next = L.hist && L.hist[undo ? "undo" : "redo"];
    stepping = true; undoKeys();
    const r = await command(kind, next && next.id != null ? {expect: next.id} : {});
    stepping = false;
    if (!r.ok) caption({bar: null, cmd: undo ? "Undo" : "Redo", say: r.body.error || "That did not work."}, true);
    else caption({bar: null, cmd: undo ? "Undone" : "Redone", say: [r.body.words || "the last change", ...(r.body.notes || [])].join(" ")});
    if (!(await loadHist())) undoKeys();  // offline: the keys as History last was, and History asked again
  }
  $("#lundo").addEventListener("click", () => step("history.undo"));
  $("#lredo").addEventListener("click", () => step("history.redo"));

  // ---- songs and versions: the app's projects and songs (project.*, song.*), as in /app/'s Songs sheet -------------
  // The songs and projects; when the app does not answer, the sheet says so and asks again every few seconds while
  // it is open (it said "Loading" for ever).
  let songsRetry = 0;
  async function loadSongs() {
    clearTimeout(songsRetry);
    let ok = false;
    try {
      const [a, b] = await Promise.all([fetch("/api/songs"), fetch("/api/projects")]);
      if (a.ok) L.songs = await a.json();
      if (b.ok) L.projects = await b.json();
      ok = a.ok && b.ok;
    } catch (e) { /* the app did not answer */ }
    L.songsFailed = !ok;
    if (!ok && L.sheet) songsRetry = setTimeout(loadSongs, 3000);
    sheet(); facts();
  }
  const titleOf = name => { const x = ((L.songs && L.songs.songs) || []).find(s => s.name === name); return x ? x.title : name; };
  function sheet() {
    const el = $("#lsheet");
    if (L.closed && !L.sheet) L.sheet = "closed";
    el.hidden = !L.sheet;
    el.classList.toggle("full", L.sheet === "closed");
    if (!L.sheet) return;
    const d = {songs: (L.songs && L.songs.songs) || []}, busy = L.busy || L.elsewhere || "", off = busy ? "disabled" : "";
    const now = (L.song && L.song.set) || L.state.set || "";
    const closed = L.sheet === "closed";
    const head = closed
      ? `<div class="sh"><h3>Songs</h3>${busy ? `<span class="busy" role="status">${esc(busy)}</span>` : ""}</div>`
      : `<div class="sh"><h3>${esc(titleOf(now))}</h3>${busy ? `<span class="busy" role="status">${esc(busy)}</span>` : ""}<button type="button" class="k" data-s="hide" aria-label="Hide">${X}</button></div>`;
    const form = closed
      ? `<div class="sh" role="group" aria-label="Songs"><button type="button" class="k" data-s="new" ${off}>New song</button></div>`
      : L.sheet === "saveas" || L.sheet === "new"
      ? `<form id="lsform"><input id="lsname" maxlength="48" autocomplete="off" autocorrect="off" autocapitalize="off" spellcheck="false" enterkeyhint="done" placeholder="${L.sheet === "new" ? "Name of the new song" : "Name of this version"}" aria-label="${L.sheet === "new" ? "Name of the new song" : "Name of this version"}"><button class="k on" type="submit" ${off}>${L.sheet === "new" ? "Make" : "Save"}</button><button class="k" type="button" data-s="back">Cancel</button></form>`
      : `<div class="sh" role="group" aria-label="This song"><button type="button" class="k" data-s="save" ${off}>Save</button><button type="button" class="k" data-s="saveas" ${off}>New version</button><button type="button" class="k" data-s="new" ${off}>New song</button><button type="button" class="k" data-s="shut" ${off}>Close</button></div>`;
    if (L.unsaved) {  // instead of the song keys: the one question an open is waiting on
      const u = L.unsaved;
      el.innerHTML = head + `<div class="sh unsaved" role="group" aria-label="Unsaved changes"><span class="nm">${esc(titleOf(u.name) || u.name || "This set")}<small>unsaved changes</small></span><button type="button" class="k on" data-s="discard" ${off}>Open without saving</button><button type="button" class="k" data-s="keep" ${off}>Stay</button></div>`;
      return;
    }
    const cur = L.projects && L.projects.current;
    const items = ((L.projects && L.projects.projects) || []).map(p => {
      const last = p.steps.reduce((a, st, i) => (st.set ? i : a), -1), here = p.id === cur;
      const keys = p.steps.map((st, i) => {
        const next = here && i === last + 1 && p.state === "open";
        const what = st.open && closed ? `data-s="reopen" data-name="${esc(st.set)}" ${off}` : st.open ? 'aria-pressed="true" disabled' : st.set && st.exists ? `data-s="popen" data-p="${esc(p.id)}" data-step="${esc(st.key)}" ${off}` : next ? `data-s="pnext" ${off}` : "disabled";
        return `<button type="button" class="k ${st.open ? "on" : ""} ${next ? "next" : ""}" ${what} aria-label="${esc(p.title)}, step ${esc(st.numeral)} ${esc(st.title)}${st.open ? ": open now" : next ? ": start it from this set" : ""}">${esc(st.numeral)}</button>`;
      }).join("");
      return `<div class="row2"><span class="nm">${esc(p.title)}${p.state !== "open" ? `<small>${esc(p.state)}</small>` : ""}</span><span class="steps">${keys}</span></div>`;
    });
    items.push(...d.songs.map(x => `<div class="row2"><span class="nm">${esc(x.title)}<small>${esc(x.name)}</small></span>${x.current && !closed ? '<span class="busy">open</span>' : x.current ? `<button type="button" class="k on" data-s="reopen" data-name="${esc(x.name)}" ${off}>Open</button>` : `<button type="button" class="k" data-s="open" data-name="${esc(x.name)}" ${off}>Open</button>`}</div>`));
    const typed = $("#lsname") ? $("#lsname").value : "";  // a redraw (the song changed elsewhere) keeps what is typed
    const empty = L.songs ? "No songs yet." : L.songsFailed ? "" : "Loading";
    const failed = L.songsFailed ? `<div class="row2 failed" role="status"><span class="nm">The app did not answer.</span><button type="button" class="k" data-s="retry">Try again</button></div>` : "";
    // Nothing scrolls: the rows that fit, from L.songsFrom, and when some are left off a last row with More (the
    // next rows) and First (back to the top)
    const from = Math.max(0, Math.min(L.songsFrom || 0, items.length - 1));
    el.innerHTML = head + form + `<div class="rows">${failed}${items.length ? "" : empty ? `<div class="row2"><span class="nm">${empty}</span></div>` : ""}</div>`;
    const rows = el.querySelector(".rows"), over = () => rows.scrollHeight > rows.clientHeight + 1;
    let shown = 0;
    for (const html of items.slice(from)) {
      rows.insertAdjacentHTML("beforeend", html); shown++;
      if (over() && shown > 1) { rows.lastElementChild.remove(); shown--; break; }
    }
    if (from > 0 || from + shown < items.length) {
      const nav = () => `<div class="row2 more"><span class="nm">${from + 1}–${from + shown} <small>of ${items.length}</small></span>`
        + (from > 0 ? `<button type="button" class="k" data-s="first">First</button>` : "")
        + (from + shown < items.length ? `<button type="button" class="k" data-s="more" data-to="${from + shown}">More</button>` : "") + `</div>`;
      rows.insertAdjacentHTML("beforeend", nav());
      while (over() && shown > 1) { rows.lastElementChild.remove(); rows.lastElementChild.remove(); shown--; rows.insertAdjacentHTML("beforeend", nav()); }
    }
    if ($("#lsname")) { $("#lsname").value = typed; if (!busy) $("#lsname").focus({preventScroll: true}); }
  }
  // Close (Anthony, 5 December 2026: save, then back to the song list). Live always has a set open, so closing is
  // the page's: the song is saved, Live stops, and the list stands in for the timeline until a song is opened, also
  // after a reload (kept per set in this browser).
  const CLOSED = "zpkt-line-closed";
  function setClosed(name) {
    L.closed = name;
    try { name ? localStorage.setItem(CLOSED, name) : localStorage.removeItem(CLOSED); } catch (e) { /* private mode */ }
    document.body.classList.toggle("closed", !!name);
  }
  async function shut() {
    const name = (L.song && L.song.set) || L.state.set || "";
    L.busy = "Saving"; sheet();
    const r = await command("song.save", {});
    L.busy = "";
    if (!r.ok) { sheet(); caption({bar: null, cmd: "Close", say: r.body.error || "The song was not saved."}, true); return; }
    if (L.state.playing) await command("transport", {action: "stop"});
    setClosed(name); L.sheet = "closed"; sheet(); loadSongs();
  }
  const X = '<svg width="16" height="16" viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"/></svg>';
  async function songCmd(kind, args, label) {
    L.busy = label; sheet();
    const r = await command(kind, args);
    L.busy = "";
    L.unsaved = null;
    if (!r.ok && r.body && typeof r.body.unsaved === "string") {  // the set in front has changes the app cannot save
      L.unsaved = {kind, args, label, name: r.body.unsaved};
      L.sheet = L.closed ? "closed" : "main"; sheet(); return;
    }
    if (!r.ok) { L.sheet = L.closed ? "closed" : "main"; sheet(); caption({bar: null, cmd: label, say: r.body.error || "That did not work."}, true); return; }
    if (kind === "song.save") { L.sheet = "main"; caption({bar: null, cmd: "Save", say: r.body.saved ? "Saved." : "Nothing new to save."}); }
    else { setClosed(""); L.sheet = false; caption({bar: null, cmd: label, say: `Now on ${titleOf(r.body.name) || r.body.name}.`}); }
    loadSongs();
  }
  $("#lset").addEventListener("click", () => { L.sheet = L.sheet ? false : "main"; L.songsFrom = 0; sheet(); if (L.sheet) loadSongs(); });
  // Esc hides the sheet (not the list that stands in for a closed song): before the lane editor's Esc, so one Esc
  // closes the top one only
  document.addEventListener("keydown", e => {
    if (e.key !== "Escape" || !L.sheet || L.sheet === "closed" || e.target.id === "lsname") return;
    e.stopImmediatePropagation(); L.unsaved = null; L.sheet = false; sheet();
  });
  $("#lsheet").addEventListener("click", e => {
    const b = e.target.closest("[data-s]");
    if (!b || b.disabled) return;
    const w = b.dataset.s;
    if (w === "discard" && L.unsaved) { const u = L.unsaved; songCmd(u.kind, {...u.args, unsaved: "discard"}, u.label); }
    else if (w === "keep") { L.unsaved = null; sheet(); }
    else if (w === "hide") { L.unsaved = null; L.sheet = false; sheet(); }
    else if (w === "shut") shut();
    else if (w === "reopen") { setClosed(""); L.sheet = false; sheet(); caption({bar: null, cmd: "Open", say: `Now on ${titleOf(b.dataset.name)}.`}); }
    else if (w === "back") { L.sheet = L.closed ? "closed" : "main"; sheet(); }
    else if (w === "more" || w === "first") { L.songsFrom = w === "more" ? +b.dataset.to : 0; sheet(); }
    else if (w === "retry") { L.songsFailed = false; sheet(); loadSongs(); }
    else if (w === "saveas" || w === "new") { L.sheet = w; sheet(); }
    else if (w === "save") songCmd("song.save", {}, "Saving");
    else if (w === "open") songCmd("song.open", {name: b.dataset.name}, "Opening");
    else if (w === "popen") songCmd("project.open", {id: b.dataset.p, step: b.dataset.step}, "Opening");
    else if (w === "pnext") songCmd("project.advance", {}, "Starting the next step");
  });
  $("#lsheet").addEventListener("keydown", e => {  // Esc in the name field is Cancel
    if (e.key === "Escape" && e.target.id === "lsname") { e.preventDefault(); e.stopPropagation(); L.sheet = L.closed ? "closed" : "main"; sheet(); }
  });
  $("#lsheet").addEventListener("submit", e => {
    e.preventDefault();
    const title = $("#lsname").value.trim();
    if (!title) return;
    if (L.sheet === "new") songCmd("song.new", {title}, "Making the song");
    else songCmd("song.save_as", {title}, "Saving the version");
  });

  // ---- Live ---------------------------------------------------------------------------------------------------------
  async function readSong() {
    const r = await command("arrangement.read");
    $("#tl").classList.remove("is-loading");
    if (r.ok) { L.song = r.body; if (L.rows) setRows(L.rows[0], L.rows[1]); facts(); draw(); loadClips(); if (L.sheet) sheet(); }
  }
  function live() {
    const es = new EventSource("/events?app=1");
    // the app answers again after a lost connection: what may have changed meanwhile is read again
    let lost = false;
    es.onerror = () => { lost = true; };
    es.onopen = () => { if (!lost) return; lost = false; readSong(); loadLine(); loadHist(); loadSongs(); if (window.zpktLane) window.zpktLane.refresh(); };
    es.onmessage = ev => {
      const m = JSON.parse(ev.data);
      if (m.t === "full") { L.state = m.state || {}; facts(); head(); }
      else if (m.t === "pos") { L.state.pos = m.b; L.state.playing = m.p; head(); }
      else if (m.t === "loop") { L.state.loop = m.loop; if (m.start != null && m.length != null) L.state.loop_span = [m.start, m.length]; loopDraw(); }
      else if (m.t === "arr") { readSong(); if (window.zpktLane) window.zpktLane.refresh(); }
      else if (m.t === "busy") { L.elsewhere = m.what || ""; if (L.sheet) sheet(); }  // an open from any page: keys wait
      else if (m.t === "song") {  // another song is open (here or in another tab): everything is read again, the sheet too
        closeClip(); if (window.zpktLane) window.zpktLane.close(false);
        if (L.closed && m.name && m.name !== L.closed) { setClosed(""); L.sheet = false; }
        if (L.unsaved) { L.unsaved = null; if (L.sheet) L.sheet = L.closed ? "closed" : "main"; }  // its question was about the set before
        L.view = null; L.rows = null; L.clips = {}; L.lanes = [];
        sheet(); readSong(); loadLine(); loadHist(); loadSongs();
      }
      else if (m.t === "line") { loadLine(); if (m.page && L.mine && m.group === `ask-${L.sid}`) pageAct(m.page); }
      else if (m.t === "hist") { L.hist = m; undoKeys(); }
    };
  }
  window.addEventListener("resize", () => { draw(); clipPanel(); });
  readSong().then(() => {  // a song closed in this browser stays closed until one is opened
    let was = "";
    try { was = localStorage.getItem(CLOSED) || ""; } catch (e) { /* private mode */ }
    const now = (L.song && L.song.set) || L.state.set || "";
    if (was && was === now) { setClosed(was); sheet(); loadSongs(); } else if (was) setClosed("");
  }).then(live);
  loadLine(); loadHist(); loadSongs();
  openConversation().catch(() => caption({bar: null, cmd: "", say: "The agent's conversation could not be opened."}, true));
  // A whole turn through the same way as the agent's (the checks use it: zpkt.app.linecheck). Nothing is sent to the
  // agent and nothing is kept: a reload forgets it.
  // The person's own actions, the way the agent's come (the checks use it: zpkt.app.linecheck): line.apply as "you",
  // so they are kept and are a History row, and the caption says `say`.
  L.script = async (cmd, actions, say) => {
    const r = await command("line.apply", {actions, words: say});
    if (!r.ok) { caption({bar: null, cmd, say: r.body.error || "That did not work."}, true); return r; }
    L.mine = true; L.turnBar = null;
    await loadLine();
    if (r.body.page && r.body.page.length) pageAct(r.body.page);
    const p = {bar: L.turnBar != null ? L.turnBar : span()[0], cmd, say};
    L.mine = false; L.turnBar = null;
    L.pins.push(p); draw(); caption(p);
    return r;
  };
  L.per = per;
  L.command = command; L.caption = caption; L.move = move;  // for the lane editor (lane.js)
  window.zpktLine = L;
})();
