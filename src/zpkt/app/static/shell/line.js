// The timeline (/line/): the song in Live as lanes under a ruler, and one command line to the agent.
// The agent changes the timeline with its `timeline` tool (line.apply); the app keeps the marks, notes and lanes per
// set (zpkt.app.line_commands), each change a History row, so undo, redo and the song's versions are the app's own.
// This page draws that state, says the agent's sentence as a caption, and carries out focus, play and stop for the
// turns it sent. The head has the song (open, save, save as a version, new), undo and redo, and Listen.
(() => {
  "use strict";
  const $ = s => document.querySelector(s);
  const esc = s => String(s == null ? "" : s).replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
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

  // ---- geometry ---------------------------------------------------------------------------------------------------
  const per = () => (L.song && L.song.beats_per_bar) || 4;
  const total = () => Math.max(1, (L.song && L.song.bars) || 0, ...L.lanes.map(l => l.shape ? l.at + l.shape.bars.length - 1 : 0));
  const span = () => L.view || [1, total()];
  // Everything is drawn for the view and one view's width on each side (R), in a layer three times the bars'
  // column wide (.tx). A pan or a pinch moves and stretches that layer at once (shift); the timeline is drawn
  // again when the hand rests or the layer runs out (Anthony, 6 December 2026: "Horizontal panning is too slow").
  let R = null;
  const rspan = () => R || span();
  // x in % of the drawn layer for the start of bar b (1-based, fractions allowed)
  const xb = b => { const [a, z] = rspan(); return (b - a) / (z - a + 1) * 100; };
  const wb = n => { const [a, z] = rspan(); return n / (z - a + 1) * 100; };
  // x in % of the bars' column, as seen now
  const xv = b => { const [a, z] = span(); return (b - a) / (z - a + 1) * 100; };
  const pct = v => `${v.toFixed(3)}%`;

  // ---- zoom and scroll (Anthony, 5 December 2026: "be able to zoom in and out and scroll the timeline"). The view
  // is [first bar, last bar], fractions allowed; null is the whole song. Pinch or the keys zoom, a drag or the wheel
  // scrolls; a tap still moves the playhead.
  const MIN_BARS = 2;
  let frame = 0;
  function setView(a, n) {
    const all = total();
    n = Math.min(all, Math.max(MIN_BARS, n));
    if (n >= all - 1e-6) L.view = null;
    else { a = Math.min(all - n + 1, Math.max(1, a)); L.view = [a, a + n - 1]; }
    if (!frame) frame = requestAnimationFrame(() => { frame = 0; shift(); });
  }
  // move and stretch the drawn layer to the view; draw anew when the view leaves what is drawn, or 140 ms after
  // the last move
  let idle = 0;
  function shift() {
    const D = L.drawn, [a, z] = span(), n = z - a + 1;
    clearTimeout(idle);
    if (!D || D.n / n > 2.5 || D.n / n < 0.4 || Math.abs(a - D.a) > D.n * 0.85 || Math.abs(z - (D.a + D.n - 1)) > D.n * 0.85) return draw();
    const t = `translateX(${((D.a - a) / n * 100 / 3).toFixed(4)}%) scaleX(${(D.n / n).toFixed(5)})`;
    for (const el of document.querySelectorAll("#tlrows .tx")) el.style.transform = t;
    head();
    idle = setTimeout(draw, 140);
  }
  // zoom by `f` (under 1: in) keeping the bar at `at` (0-1 across the bars' column) where it is
  function zoomAt(f, at) {
    const [a, z] = span(), n = z - a + 1, nn = Math.min(total(), Math.max(MIN_BARS, n * f));
    setView(a + at * n - at * nn, nn);
  }

  // ---- vertical zoom (Anthony, 6 December 2026: "The timeline needs vertical zoom"): L.rows is [first row, rows in
  // view] of the tracks; null shows them all, squeezed to fit. Zoomed in, rows grow past their usual height. The keys
  // beside the horizontal ones, a pinch that spreads up and down, a drag up or down, or Alt with the wheel.
  // Rows in view may be fractions: a drag, the wheel or a pinch moves the tracks smoothly, by CSS alone (placeRows).
  let rowFrame = 0;
  function setRows(a, n) {
    const all = shownTracks().length;
    n = Math.min(all, Math.max(1, n));
    if (n >= all - 0.02) L.rows = null;
    else L.rows = [Math.min(all - n, Math.max(0, a)), n];
    if (!rowFrame) rowFrame = requestAnimationFrame(() => { rowFrame = 0; placeRows(); });
  }
  function placeRows() {
    const box = document.querySelector(".trks"), inn = box && box.firstElementChild, tl = $("#tl");
    if (!inn) return;
    const all = shownTracks().length;
    tl.classList.toggle("vz", !!L.rows);
    if (!L.rows) {
      box.style.maxHeight = ""; inn.style.transform = "";  // zoomed all the way out, the tracks fill the timeline (Anthony, 6 December 2026)
      tl.classList.toggle("thin", all && box.clientHeight / all < 12);
    } else {
      box.style.maxHeight = "";
      const [f, n] = L.rows, h = box.clientHeight / n;
      inn.style.setProperty("--rh", `${h}px`);
      inn.style.transform = `translateY(${(-f * h).toFixed(2)}px)`;
      tl.classList.toggle("thin", h < 12);
    }
    const tall = document.querySelector('[data-z="tall"]'), short = document.querySelector('[data-z="short"]');
    if (tall) tall.disabled = all <= 1 || !!(L.rows && L.rows[1] <= 1.01);
    if (short) short.disabled = !L.rows;
  }
  const rowH = () => { const box = document.querySelector(".trks"); return box ? box.clientHeight / rowSpan()[1] : 20; };
  const rowSpan = () => L.rows || [0, L.song ? shownTracks().length : 0];
  function zoomRows(f) {
    const [a, n] = rowSpan(), nn = Math.max(1, Math.round(n * f));
    setRows(a + (n - nn) / 2, nn);
  }

  // ---- what plays in a clip (Anthony, 6 December 2026: "render waveform/midi in the clips"): an audio clip's file
  // as its loudest sample per column, placed by the clip's warp markers; a MIDI clip's notes as bars, low to high.
  // Drawn only for the part of the clip in view, in beats across (the SVG stretches to the clip's width).
  function inClip(c, beat) {  // arrangement beat -> the clip's own beat (warped, MIDI) or second (unwarped)
    let x = c.sm + (beat - c.start);
    if (c.kind === "audio" && !c.warping) x = c.sm + (beat - c.start) * 60 / (+L.state.tempo || 120);
    if (c.looping && c.le > c.ls && x >= c.le) x = c.ls + (x - c.ls) % (c.le - c.ls);
    return x;
  }
  function secondOf(c, b) {  // the clip's beat -> seconds into its file, along its warp markers
    const m = c.markers || [];
    if (m.length < 2) return b * 60 / (+L.state.tempo || 120);
    let k = 0;
    while (k < m.length - 2 && m[k + 1][1] <= b) k++;
    const [s0, b0] = m[k], [s1, b1] = m[k + 1];
    return s0 + (b - b0) * (s1 - s0) / ((b1 - b0) || 1e-9);
  }
  function wave(c, from, to, px) {
    const pk = L.peaks.get(c.file);
    if (!pk || pk.then || !pk.peaks.length) return "";
    const cols = Math.max(1, Math.min(1800, Math.round(px / 2))), step = (to - from) / cols, v = pk.peaks;
    let d = "";
    for (let k = 0; k < cols; k++) {
      const b0 = from + k * step, b1 = b0 + step;
      let s0 = inClip(c, b0), s1 = inClip(c, b1 - 1e-6);
      if (c.warping) { s0 = secondOf(c, s0); s1 = secondOf(c, s1); }
      if (s1 < s0) s1 = s0 + step * 60 / (+L.state.tempo || 120);  // a loop's turn inside one column
      const i0 = Math.max(0, Math.floor(s0 * pk.rate)), i1 = Math.min(v.length, Math.max(i0 + 1, Math.ceil(s1 * pk.rate)));
      let top = 0;
      for (let i = i0; i < i1; i++) if (v[i] > top) top = v[i];
      if (!top) continue;
      const h = Math.max(1, top / 255 * 48);  // linear: a loud, mastered file still shows its shape
      d += `M${(b0 - from).toFixed(3)} ${(50 - h).toFixed(1)}h${step.toFixed(3)}v${(2 * h).toFixed(1)}h${(-step).toFixed(3)}z`;
    }
    return d ? `<path d="${d}"/>` : "";
  }
  function notes(c, from, to) {
    const ns = c.notes || [];
    if (!ns.length) return "";
    let lo = 127, hi = 0;
    for (const n of ns) { lo = Math.min(lo, n[0]); hi = Math.max(hi, n[0]); }
    const rows = Math.max(8, hi - lo + 1), h = 92 / rows, pad = (100 - h * rows) / 2;
    const loop = c.looping && c.le > c.ls ? c.le - c.ls : 0;
    let r = "";
    for (const [pitch, st, len] of ns) {
      const k0 = loop ? Math.max(0, Math.floor((from - c.start + c.sm - st - len) / loop)) : 0;
      for (let k = k0; k < (loop ? k0 + 512 : 1); k++) {  // a looping clip plays its notes again every loop
        if (k && st + k * loop < c.sm) continue;
        const at = c.start + (st + k * loop - c.sm);
        if (at >= Math.min(to, c.end)) break;
        const e = Math.min(at + len, c.end);
        if (e <= from || at < c.start - 1e-6) continue;
        const x = Math.max(at, from) - from;
        r += `<rect x="${x.toFixed(3)}" y="${(pad + (hi - pitch) * h).toFixed(2)}" width="${Math.max(0.02, Math.min(e, to) - from - x).toFixed(3)}" height="${Math.max(h * 0.8, 1.2).toFixed(2)}"/>`;
      }
    }
    return r;
  }
  // the SVG in a region: the part [vf, vt] (bars) of the region [f, t] that is in view
  function inside(r, f, t, px) {
    const c = L.clips[r.id];
    if (!c || px < 6) return "";
    const [a, z] = rspan(), vf = Math.max(f, a), vt = Math.min(t, z + 1);
    if (vt <= vf) return "";
    const from = (vf - 1) * per(), to = (vt - 1) * per(), w = to - from;
    const body = c.kind === "midi" ? notes(c, from, to) : wave(c, from, to, px * (vt - vf) / (t - f));
    if (!body) return "";
    return `<svg class="cc ${c.kind}" viewBox="0 0 ${w.toFixed(3)} 100" preserveAspectRatio="none" style="left:${pct((vf - f) / (t - f) * 100)};width:${pct((vt - vf) / (t - f) * 100)}">${body}</svg>`;
  }
  async function loadClips() {
    const r = await command("arrangement.clips");
    if (!r.ok) return;
    L.clips = r.body.clips || {};
    draw(); clipPanel();
    for (const c of Object.values(L.clips)) {
      if (c.kind !== "audio" || !c.file || L.peaks.has(c.file)) continue;
      const p = command("arrangement.peaks", {file: c.file});
      L.peaks.set(c.file, p);
      const got = await p;
      L.peaks.set(c.file, got.ok ? got.body : {rate: 1, peaks: []});
      draw(); clipPanel();
    }
  }

  // ---- one clip in detail (Anthony, 7 December 2026: "a view in timeline where I click on a clip and shows that
  // clip in detail. And I want it have music notation option for midi clips"). A tap on a clip opens it over the
  // timeline: a MIDI clip's notes as a piano roll or as a score (score.js writes the notes as ABC, abcjs engraves
  // them), an audio clip's waveform over its bars. The roll and the score show one pass of the clip (its loop when it
  // loops), the waveform the clip as it lies in the song. It follows Live: an edit of the notes redraws it. The back
  // key or Esc closes it; the command line stays, and the agent is told which clip is open.
  const CVIEW = "zpkt.line.clipview";
  let shownClip = "", abcjs = null;
  function region(id) {
    if (!L.song || !id) return null;
    for (const t of L.song.tracks) for (const r of t.regions) if (r.id === id) return {t, r};
    return null;
  }
  const clipSpan = c => (c.looping && c.le > c.ls ? [c.ls, c.le] : [c.sm, c.sm + c.end - c.start]);  // the clip's own beats
  const PCS = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"];
  const pname = p => PCS[p % 12] + (Math.floor(p / 12) - 2);  // Live's names: middle C (60) is C3
  const nbars = b => +(b / per()).toFixed(2);
  function clipView() {
    try { return localStorage.getItem(CVIEW) === "score" ? "score" : "roll"; } catch (e) { return "roll"; }
  }
  function openClip(id) {
    L.open = id; shownClip = "";
    clipPanel();
  }
  function closeClip() {
    L.open = null; shownClip = "";
    const el = $("#tlclip"); el.hidden = true; el.innerHTML = "";
  }
  // bar lines across the clip's beats [0, w]: every bar, or every few when they crowd; numbered from `first`
  function barGrid(w, first, px) {
    const every = [1, 2, 4, 8, 16, 32].find(k => px * k * per() / w >= 28) || 64;
    let lines = "", nums = "";
    for (let b = 0; b <= w + 1e-6; b += per()) {
      const k = Math.round(b / per()), x = pct(b / w * 100);
      lines += `<i class="${k % every ? "bt" : "br"}" style="left:${x}"></i>`;
      if (!(k % every) && b < w - 1e-6) nums += `<i style="left:${x}">${first + k}</i>`;
    }
    if (px * 1 / w >= 10) for (let b = 1; b < w; b++) if (b % per()) lines += `<i class="bt" style="left:${pct(b / w * 100)}"></i>`;
    return {lines, nums};
  }
  function pianoRoll(c, color, px) {
    const [a, z] = clipSpan(c), w = z - a, ns = c.notes || [];
    let rows;  // pitches, top to bottom
    if (c.pads) rows = [...new Set(ns.map(n => n[0]))].sort((x, y) => y - x);
    else {
      let lo = 127, hi = 0;
      for (const n of ns) { lo = Math.min(lo, n[0]); hi = Math.max(hi, n[0]); }
      if (!ns.length) { lo = 60; hi = 71; }
      lo -= 1; hi += 1;
      while (hi - lo + 1 < 12) { if ((hi - lo) % 2) lo--; else hi++; }
      rows = [];
      for (let p = Math.min(127, hi); p >= Math.max(0, lo); p--) rows.push(p);
    }
    const n = Math.max(1, rows.length), at = new Map(rows.map((p, k) => [p, k]));
    const named = c.pads || n <= 24;
    let bg = "", keys = "", body = "";
    rows.forEach((p, k) => {
      if (!c.pads && [1, 3, 6, 8, 10].includes(p % 12)) bg += `<rect x="0" y="${k}" width="${w}" height="1"/>`;
      const label = c.pads ? (c.pads[p] || pname(p)) : (named || p % 12 === 0 ? pname(p) : "");
      if (label) keys += `<i style="top:${pct((k + 0.5) / n * 100)}" class="${p % 12 === 0 ? "c" : ""}">${esc(label)}</i>`;
    });
    for (const [p, st, len, vel] of ns) {
      if (!at.has(p)) continue;
      const x = Math.max(0, st - a), e = Math.min(w, st + len - a);
      if (e <= x) continue;
      body += `<rect x="${x.toFixed(4)}" y="${at.get(p) + 0.08}" width="${(e - x).toFixed(4)}" height="0.84" style="opacity:${(0.45 + 0.55 * (vel || 100) / 127).toFixed(2)}"/>`;
    }
    const g = barGrid(w, 1, px);
    return `<div class="cnums">${g.nums}</div><div class="cplot"><div class="ckeys ${c.pads ? "pads" : ""}">${keys}</div><div class="cgrid" style="--c:${esc(color)}">${g.lines}<svg viewBox="0 0 ${w.toFixed(4)} ${n}" preserveAspectRatio="none"><g class="bk">${bg}</g><g class="nn">${body}</g></svg><i class="cph" hidden></i></div></div>`;
  }
  function audioView(c, color, px) {
    const w = c.end - c.start, first = Math.round(c.start / per()) + 1, g = barGrid(w, first, px);
    const pk = L.peaks.get(c.file), body = pk && !pk.then ? wave(c, c.start, c.end, px) : "";
    return `<div class="cnums">${g.nums}</div><div class="cplot"><div class="cgrid wav" style="--c:${esc(color)}">${g.lines}<svg viewBox="0 0 ${w.toFixed(4)} 100" preserveAspectRatio="none">${body}</svg><i class="cph" hidden></i></div></div>`;
  }
  function loadAbc() {
    if (!abcjs) abcjs = new Promise((ok, no) => {
      const sc = document.createElement("script");
      sc.src = "/app/shell/abcjs-basic-min.js";
      sc.onload = () => ok(window.ABCJS);
      sc.onerror = () => { abcjs = null; no(new Error("abcjs")); };
      document.head.appendChild(sc);
    });
    return abcjs;
  }
  // the score, as large as fits the panel (down to 60 %; a longer clip scrolls)
  async function engrave(box, c) {
    const [a, z] = clipSpan(c);
    const text = window.Score.abc(c.notes || [], {from: a, to: z, beatsPerBar: per(), pads: c.pads});
    box.dataset.abc = text;
    let A;
    try { A = await loadAbc(); } catch (e) { box.textContent = "The score could not be drawn."; return; }
    if (!box.isConnected || box.dataset.abc !== text) return;
    const ink = getComputedStyle(document.body).color;
    let scale = 1;
    for (let k = 0; k < 3; k++) {
      A.renderAbc(box, text, {staffwidth: Math.max(160, box.clientWidth / scale - 24), scale, foregroundColor: ink,
        paddingtop: 6, paddingbottom: 6, paddingleft: 6, paddingright: 6,
        wrap: {minSpacing: 1.6, maxSpacing: 2.6, preferredMeasuresPerLine: 4}});
      const svg = box.querySelector("svg");
      if (!svg) return;
      const h = svg.getBoundingClientRect().height;
      if (h <= box.clientHeight || scale <= 0.6) break;
      scale = Math.max(0.6, scale * box.clientHeight / h);
    }
  }
  function clipPanel() {
    const el = $("#tlclip"), at = region(L.open), c = L.open && L.clips[L.open];
    if (!L.open) return;
    if (!at) { if (L.song) closeClip(); return; }
    const view = c && c.kind === "midi" ? clipView() : "roll";
    const w = $("#tl").clientWidth, h = $("#tl").clientHeight;
    const pk = c && c.kind === "audio" ? L.peaks.get(c.file) : null;
    const key = JSON.stringify([L.open, at.r.name, at.t.name, c, view, w, h, !!(pk && !pk.then), per()]);
    if (key === shownClip) return clipHead();
    shownClip = key;
    const {t, r} = at, color = r.color || t.color || "#999";
    const from = Math.round(r.start / per()) + 1, to = Math.max(from, Math.round(r.end / per()));
    const loop = c && c.looping && c.le > c.ls ? c.le - c.ls : 0;
    const sub = [t.name, from === to ? `bar ${from}` : `bars ${from}–${to}`, loop ? `loops every ${nbars(loop)} ${nbars(loop) === 1 ? "bar" : "bars"}` : ""].filter(Boolean).join(" · ");
    const seg = c && c.kind === "midi" ? `<span class="cseg" role="group" aria-label="Show the notes as">${["roll", "score"].map(v => `<button type="button" data-c="${v}" aria-pressed="${view === v}">${v === "roll" ? "Roll" : "Score"}</button>`).join("")}</span>` : "";
    const px = w - 60;
    const body = !c ? `<div class="cwait"></div>` : view === "score" ? `<div class="cscore"></div>` : c.kind === "midi" ? pianoRoll(c, color, px) : audioView(c, color, px);
    el.innerHTML = `<div class="ch"><button type="button" class="hk" data-c="close" aria-label="Back to the song"><svg width="16" height="16" viewBox="0 0 24 24" aria-hidden="true"><path d="M15 5 8 12l7 7" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/></svg></button><span class="cn"><b><i class="cd" style="background:${esc(color)}"></i>${esc(r.name || "Clip")}</b><small>${esc(sub)}</small></span>${seg}</div><div class="cb ${view}">${body}</div>`;
    el.hidden = false;
    if (c && view === "score") engrave(el.querySelector(".cscore"), c);
    clipHead();
  }
  // the playhead in the open clip: in the roll at the clip's own beat (a loop's turn included), on the waveform at
  // the song's beat; hidden outside the clip and on the score
  function clipHead() {
    const ph = document.querySelector("#tlclip .cph"), c = L.open && L.clips[L.open], pos = L.state.pos;
    if (!ph || !c) return;
    if (pos == null || pos < c.start || pos >= c.end) { ph.hidden = true; return; }
    let x;
    if (c.kind === "midi") { const [a, z] = clipSpan(c); x = (inClip(c, pos) - a) / (z - a); }
    else x = (pos - c.start) / (c.end - c.start);
    ph.hidden = !(x >= 0 && x <= 1);
    ph.style.left = pct(x * 100);
  }
  function clipKey(k) {
    if (k === "close") return closeClip();
    if (k === "roll" || k === "score") {
      try { localStorage.setItem(CVIEW, k); } catch (e) { /* private mode */ }
      clipPanel();
    }
  }
  document.addEventListener("keydown", e => {
    // Esc closes the topmost panel only: the lane editor (lane.js) lies over an open clip
    const laneOpen = window.zpktLane && window.zpktLane.state.track != null;
    if (e.key === "Escape" && L.open && !laneOpen && !e.target.closest("input")) closeClip();
    if ((e.key === "Enter" || e.key === " ") && e.target.matches(".ln[data-lane]")) { e.preventDefault(); e.target.click(); }
  });

  // ---- drawing ------------------------------------------------------------------------------------------------------
  function ruler() {
    const [a, z] = rspan(), [va, vz] = span(), n = vz - va + 1;
    const every = n > 96 ? 16 : n > 40 ? 8 : n > 16 ? 4 : n > 8 ? 2 : 1;
    let h = "";
    for (let b = Math.ceil((a - 1) / every) * every + 1; b <= z; b += every) h += `<i class="bn" style="left:${pct(xb(b))}">${b}</i><i class="gl" style="left:${pct(xb(b))}"></i>`;
    const locs = (L.song && L.song.locators) || [];
    locs.forEach((x, k) => {
      const from = x.beat / per() + 1, to = k + 1 < locs.length ? locs[k + 1].beat / per() + 1 : total() + 1;
      if (to <= a || from > z + 1) return;
      h += `<i class="sec" title="${esc(x.name)}" style="left:${pct(xb(from))};width:calc(${pct(wb(to - from))} - 2px)"><span>${esc(x.name)}</span></i>`;
    });
    for (const m of L.marks) h += `<i class="mk ${esc(m.tone || "")}" style="left:${pct(xb(m.bars[0]))};width:calc(${pct(wb(m.bars[1] - m.bars[0] + 1))} - 1px)" title="${esc(m.label)}"><span>${esc(m.label)}</span></i>`;
    for (const t of L.notes) h += `<i class="nt" style="left:${pct(xb(t.bars[0]))}"><span>${esc(t.label)}</span></i>`;
    L.pins.forEach((p, k) => { if (p.bar >= a && p.bar <= z) h += `<button type="button" class="pn ${k === L.pins.length - 1 ? "last" : ""}" data-pin="${k}" style="left:${pct(xb(p.bar))}" aria-label="${esc(p.cmd)}: ${esc(p.say)}"></button>`; });
    const facts = [L.state.tempo ? +(+L.state.tempo).toFixed(2) : "", L.view ? `${Math.round(va)}–${Math.round(vz)}` : ""].filter(Boolean).join(" · ");
    const zk = (d, label, path, off) => `<button type="button" class="zk" data-z="${d}" aria-label="${label}" ${off ? "disabled" : ""}><svg width="16" height="16" viewBox="0 0 24 24" aria-hidden="true"><circle cx="10" cy="10" r="6.5" fill="none" stroke="currentColor" stroke-width="2.2"/><path d="m15 15 6 6${path}" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"/></svg></button>`;
    const vk = (d, label, path, off) => `<button type="button" class="zk" data-z="${d}" aria-label="${label}" ${off ? "disabled" : ""}><svg width="16" height="16" viewBox="0 0 24 24" aria-hidden="true"><path d="${path}" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg></button>`;
    const rows = L.song ? shownTracks().length : 0;
    const near = (f, t) => t >= a && f <= z + 1;  // drawn here: the ruler grows only for what it shows
    const tall = L.marks.some(m => near(m.bars[0], m.bars[1] + 1)) || L.notes.some(t => near(t.bars[0], t.bars[0])) ? "rm" : L.pins.some(p => near(p.bar, p.bar)) ? "rp" : "";
    const keys = zk("out", "Zoom out", "M7 10h6", !L.view) + zk("in", "Zoom in", "M7 10h6M10 7v6", n <= MIN_BARS + 1e-6)
      + vk("short", "Shorter tracks", "M5 12h14M12 3v5M9 5.5l3 3 3-3M12 21v-5M9 18.5l3-3 3 3", !L.rows)
      + vk("tall", "Taller tracks", "M5 3h14M5 21h14M12 7v10M9 10l3-3 3 3M9 14l3 3 3-3", rows <= 1 || (L.rows && L.rows[1] <= 1.01));
    // the view's facts and the zoom keys in one row over the timeline; the ruler under it is as tall as what it holds
    // (Anthony, 7 December 2026, after Gemini's critique: the 2x2 keys had made the ruler 72 px)
    $("#tlbar").innerHTML = `<b>${esc(facts)}</b><span class="zks">${keys}</span>`;
    return `<div class="row ruler ${tall}"><span class="ln"></span><div class="tr"><div class="tx">${h}</div></div></div>`;
  }

  // the tracks with clips; a song with no clip anywhere (a collage not begun) shows all its tracks, empty
  function shownTracks() {
    const all = L.song.tracks.filter(t => !/^mon /.test(t.name));
    const full = all.filter(t => t.regions.length);
    return full.length ? full : all;
  }
  function tracks() {
    if (!L.song) return "";
    const [a, z] = rspan();
    const cw = 3 * ($("#tlrows").clientWidth - 80) / 100;  // px per % of the drawn layer
    return `<div class="trks"><div class="trkin">` + shownTracks().map(t => {
      const rg = t.regions.map(r => {
        const from = r.start / per() + 1, to = r.end / per() + 1;
        if (to <= a || from > z + 1) return "";
        const px = wb(to - from) * cw;
        return `<i class="rg ${r.muted ? "muted" : ""} ${px < 36 ? "nn" : ""}" data-r="${esc(r.id)}" style="left:${pct(xb(from))};width:${pct(wb(to - from))};${r.color ? `--c:${esc(r.color)}` : ""}" title="${esc(r.name)}"><span>${esc(r.name)}</span>${inside(r, from, to, px)}</i>`;
      }).join("");
      const lane = !t.lane ? "" : ` data-lane="${esc(t.id.slice(1))}" role="button" tabindex="0" aria-label="Edit the lane ${esc(t.name)}"`;  // a collage lane's name opens the lane editor (lane.js); no other track's can be edited there
      return `<div class="row trk ${t.muted ? "muted" : ""}"><span class="ln"${lane} title="${esc(t.name)}"><i class="cd" style="background:${esc(t.color || "#999")}"></i>${esc(t.name)}</span><div class="tr"><div class="tx">${rg}</div></div></div>`;
    }).join("") + `</div></div>`;
  }

  function lanes() {
    const [a, z] = rspan(), [va, vz] = span();
    return L.lanes.map(l => {
      if (!l.shape) return `<div class="row mz wait"><span class="ln">${esc(l.name)}<small>${l.error ? esc(l.error) : "measuring"}</small></span><div class="tr"></div></div>`;
      const bars = l.shape.bars, s = l.shape.summary, lo = -60, hi = -6;
      const y = db => (1 - (Math.max(lo, Math.min(hi, db)) - lo) / (hi - lo)) * 44;
      const pts = bars.map((b, k) => [xb(l.at + k + 0.5), y(b.rms_db)]);
      const line = pts.map(p => `${p[0].toFixed(2)},${p[1].toFixed(1)}`).join(" ");
      const area = pts.length ? `${pts[0][0].toFixed(2)},44 ${line} ${pts[pts.length - 1][0].toFixed(2)},44` : "";
      const cw = ($("#tlrows").clientWidth - 80) / (vz - va + 1);  // px of one bar
      const cells = bars.map((b, k) => {
        const bar = l.at + k;
        if (bar < a || bar > z) return "";
        return `<i class="ce ${b.kind}" style="left:${pct(xb(bar))};width:calc(${pct(wb(1))} - 1px)" title="bar ${bar}: ${esc(b.type || "")} ${b.kind}${b.like ? ` like ${b.like}` : ""}, ${b.rms_db} dB">${cw >= 9 && b.type ? esc(b.type) : ""}</i>`;
      }).join("");
      const sh = s.share || {};
      const sub = `${Math.round((sh.repeat || 0) * 100)}% rep · ${s.types} kinds`;
      return `<div class="row mz"><span class="ln" title="${esc(l.file)}">${esc(l.name)}<small>${esc(sub)}</small></span><div class="tr"><div class="tx"><svg viewBox="0 0 100 44" preserveAspectRatio="none"><polygon class="ar" points="${area}"/><polyline class="cv" points="${line}"/></svg><div class="cells">${cells}</div></div></div></div>`;
    }).join("");
  }

  function draw() {
    clearTimeout(idle);
    const box = $("#tlrows"), [a, z] = span(), n = z - a + 1;
    R = [a - n, z + n]; L.drawn = {a, n};
    box.innerHTML = ruler() + tracks() + lanes();
    placeRows();
    labels();
    head();
  }

  // Labels never overlap: a mark's name goes on the first of two rows where it fits, else it is hidden (its span
  // keeps it as a title); a note's flag hides its name when the one before it would cover it.
  function labels() {
    const ends = [-1e9, -1e9];
    for (const m of [...document.querySelectorAll(".ruler .mk")].sort((a, b) => a.offsetLeft - b.offsetLeft)) {
      const sp = m.querySelector("span"), x = m.offsetLeft, w = sp.offsetWidth;
      m.classList.remove("r1", "hide");
      const row = x >= ends[0] + 4 ? 0 : x >= ends[1] + 4 ? 1 : -1;
      if (row < 0) { m.classList.add("hide"); continue; }
      if (row === 1) m.classList.add("r1");
      ends[row] = x + 4 + w;
    }
    let end = -1e9;
    for (const t of [...document.querySelectorAll(".ruler .nt")].sort((a, b) => a.offsetLeft - b.offsetLeft)) {
      t.classList.toggle("hide", t.offsetLeft < end + 4);
      if (!t.classList.contains("hide")) end = t.offsetLeft + 3 + t.querySelector("span").offsetWidth;
    }
  }

  function head() {
    keys();
    loopDraw();
    clipHead();
    const h = $("#tlhead"), pos = L.state.pos;
    if (pos == null || !L.song) { h.style.display = "none"; return; }
    const bar = pos / per() + 1, [a, z] = span();
    if (bar < a || bar > z + 1) { h.style.display = "none"; return; }
    const tr = document.querySelector(".ruler .tr");
    if (!tr) return;
    const r = tr.getBoundingClientRect(), o = $("#tl").getBoundingClientRect();
    h.style.left = `${r.left - o.left + r.width * xv(bar) / 100}px`;
    h.style.display = "block";
  }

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
    gliding++;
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
  $("#tl").addEventListener("click", e => {
    if (e.target.closest("#tlclip")) { const k = e.target.closest("[data-c]"); if (k) clipKey(k.dataset.c); return; }
    if (e.target.closest("#tllane")) return;  // lane.js has its own hands
    const ln = e.target.closest(".ln[data-lane]");
    if (ln) return openLane(+ln.dataset.lane);  // the keyboard's (Enter or Space); a touch or the mouse opened it on the lift
    if (L.dragged) { L.dragged = false; return; }  // the end of a drag or a pinch is not a tap
    const zb = e.target.closest("[data-z]");
    if (zb && (zb.dataset.z === "tall" || zb.dataset.z === "short")) return zoomRows(zb.dataset.z === "tall" ? 0.5 : 2);
    if (zb) return zoomAt(zb.dataset.z === "in" ? 0.5 : 2, L.state.pos != null && L.view ? Math.min(1, Math.max(0, xv(L.state.pos / per() + 1) / 100)) : 0.5);
    const b = e.target.closest("[data-pin]");
    if (b) return caption(L.pins[+b.dataset.pin]);
    const rg = e.target.closest(".trk .rg[data-r]");
    if (rg) return openClip(rg.dataset.r);  // a tap on a clip opens it; the ruler and the space between clips seek
    // a tap anywhere on the timeline (ruler, tracks, lanes) puts the playhead on the nearest beat there (Anthony,
    // 5 December 2026: "Make the timeline tappable and make the play head travel to where I tap, on the beat")
    const tr = e.target.closest(".row .tr");
    if (tr && !e.target.closest(".mk, .nt")) {
      const r = tr.getBoundingClientRect(), [a, z] = span();
      const beats = (z - a + 1) * per(), at = Math.min(1, Math.max(0, (e.clientX - r.left) / r.width));
      const beat = Math.max(0, Math.round((a - 1) * per() + at * beats));
      L.state.pos = beat; head();  // drawn there at once; Live's report follows
      return move("seek", {beat});
    }
  });

  // The timeline clips what does not fit (overflow: hidden) and moves by its view, never by scrolling; but focus
  // scrolls a hidden overflow all the same: a lane name reached by Tab scrolled #tl 407 px, and the lane editor then
  // opened with its header (and its back key) off screen. Such a scroll is put back at once; zoomed in on tracks,
  // the focused lane is brought into the view instead.
  document.addEventListener("scroll", e => {
    const t = e.target;
    if (t instanceof Element && t.matches("#tl, #tlrows, #tlrows .trks, #tlrows .trkin, #tlrows .row, #tlrows .tr") && (t.scrollTop || t.scrollLeft)) {
      t.scrollTop = 0; t.scrollLeft = 0;
    }
  }, true);
  $("#tl").addEventListener("focusin", e => {
    const ln = e.target.closest && e.target.closest(".trk .ln");
    if (!ln || !L.rows) return;
    const k = [...document.querySelectorAll("#tlrows .trk")].indexOf(ln.closest(".trk")), [f, n] = L.rows;
    if (k >= 0 && k < f) setRows(k, n);
    else if (k >= 0 && k + 1 > f + n) setRows(k + 1 - n, n);
  });

  // gestures: one finger (or the mouse) dragged sideways scrolls, two fingers pinch; the wheel scrolls, and zooms
  // with Ctrl or Cmd (a trackpad's pinch comes as the wheel with Ctrl)
  const ptrs = new Map();
  let g = null;  // the gesture: {a, n, w, left, x, y, d, m, axis, r, rn, rowH}
  const bars = () => document.querySelector(".ruler .tr");
  function start() {
    const tr = bars(); if (!tr) return;
    const r = tr.getBoundingClientRect(), [a, z] = span(), p = [...ptrs.values()];
    const x = p.reduce((s, q) => s + q.x, 0) / p.length, y = p.reduce((s, q) => s + q.y, 0) / p.length;
    const two = p.length > 1, dx = two ? Math.abs(p[0].x - p[1].x) : 0, dy = two ? Math.abs(p[0].y - p[1].y) : 0;
    const [ra, rn] = rowSpan();
    // a pinch zooms the way the fingers spread: across, the bars; up and down, the tracks
    g = {a, n: z - a + 1, w: r.width, left: r.left, x, y, d: dy > dx ? dy : Math.hypot(dx, dy), axis: dy > dx * 1.2 ? "y" : "x", m: (x - r.left) / r.width, r: ra, rn, rowH: rowH(), moved: false, t: performance.now(), vx: 0, vy: 0};
  }
  // After a drag the timeline glides on at the speed the hand left it, slowing to a stop (time constant ~330 ms).
  let gliding = 0;
  function glide(vx, vy) {
    const id = ++gliding;
    let t0 = performance.now();
    const step = now => {
      if (id !== gliding) return;
      const dt = Math.min(40, now - t0); t0 = now;
      const k = Math.pow(0.997, dt); vx *= k; vy *= k;
      if (Math.abs(vx) < 0.02 && Math.abs(vy) < 0.02) return;
      panBy(vx * dt, vy * dt);
      requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  }
  // move the view by px across and down, the way a finger moves the content
  function panBy(dx, dy) {
    const tr = bars(); if (!tr) return;
    const [a, z] = span(), n = z - a + 1;
    if (dx) setView(a - dx / tr.getBoundingClientRect().width * n, n);
    if (dy && L.rows) setRows(L.rows[0] - dy / Math.max(1, rowH()), L.rows[1]);
  }
  // Anthony, 7 December 2026: the lane editor opens from the lane, not from a clip
  function openLane(i) {
    if (!window.zpktLane) return;
    const t = L.song && L.song.tracks.find(x => x.id === `t${i}`);
    window.zpktLane.open(i, t ? t.name : "", t ? t.color : "");
  }
  // A lane's name opens its editor when the finger lifts, not on the click after: iOS sends that click up to 300 ms
  // late, and a redraw in between (a hand's small slip pans and redraws, peaks arrive) leaves it on a name no longer
  // there, so nothing opened (Anthony, 9 December 2026). The rows hold the touch so its lift comes here.
  let laneTap = null, laneTapped = -1e9;
  $("#tlrows").addEventListener("pointerdown", e => {
    const ln = e.isPrimary && e.target.closest(".ln[data-lane]");
    laneTap = ln ? {id: e.pointerId, lane: +ln.dataset.lane, x: e.clientX, y: e.clientY, t: performance.now()} : null;
    if (laneTap) { try { e.currentTarget.setPointerCapture(e.pointerId); } catch (_) {} }
  });
  $("#tlrows").addEventListener("pointerup", e => {
    const k = laneTap; laneTap = null;
    if (!k || k.id !== e.pointerId || ptrs.size > 1) return;
    if (Math.hypot(e.clientX - k.x, e.clientY - k.y) > 12 || performance.now() - k.t > 700) return;
    laneTapped = performance.now();
    openLane(k.lane);
  });
  $("#tlrows").addEventListener("pointercancel", () => { laneTap = null; });
  // the click that follows that lift lands where the editor now is: it presses nothing
  document.addEventListener("click", e => {
    if (performance.now() - laneTapped > 600) return;
    laneTapped = -1e9; e.preventDefault(); e.stopPropagation();
  }, true);
  // a second tap soon after the first does not zoom the page on iOS (Anthony, 9 December 2026)
  let lastEnd = -1e9;
  $("#tlrows").addEventListener("touchend", e => {
    if (!e.touches.length && e.timeStamp - lastEnd < 350) e.preventDefault();
    lastEnd = e.timeStamp;
  }, {passive: false});
  $("#tlrows").addEventListener("pointerdown", e => {
    gliding++;  // a touch stops a glide
    if (e.target.closest("button")) return;
    // A redraw mid-pinch replaces what the fingers touched, and iOS then sends their lifts there, not here: fingers
    // that never lifted made every later drag a pinch, and the tracks stuck (Anthony, 6 December 2026). A first
    // finger means no other is down; a pinch holds its fingers so their lifts come here.
    if (e.isPrimary) ptrs.clear();
    ptrs.set(e.pointerId, {x: e.clientX, y: e.clientY});
    if (ptrs.size > 1) for (const id of ptrs.keys()) { try { e.currentTarget.setPointerCapture(id); } catch (_) {} }
    start();
  });
  $("#tlrows").addEventListener("pointermove", e => {
    if (!ptrs.has(e.pointerId) || !g) return;
    ptrs.set(e.pointerId, {x: e.clientX, y: e.clientY});
    const p = [...ptrs.values()], x = p.reduce((s, q) => s + q.x, 0) / p.length, y = p.reduce((s, q) => s + q.y, 0) / p.length;
    if (p.length > 1) g.pinched = true;
    if (p.length > 1 && g.d && g.axis === "y") {
      const d = Math.abs(p[0].y - p[1].y);
      g.moved = true;
      setRows(g.r, g.rn * g.d / Math.max(1, d));
    } else if (p.length > 1 && g.d) {
      const d = Math.hypot(p[0].x - p[1].x, p[0].y - p[1].y), nn = g.n * g.d / Math.max(1, d);
      g.moved = true;
      setView(g.a + g.m * g.n - ((x - g.left) / g.w) * Math.min(total(), Math.max(MIN_BARS, nn)), nn);
    } else if (g.moved || Math.abs(x - g.x) > 4 || (L.rows && Math.abs(y - g.y) > 4)) {
      if (!g.moved) e.currentTarget.setPointerCapture(e.pointerId);
      g.moved = true;
      setView(g.a - (x - g.x) / g.w * g.n, g.n);
      if (L.rows) setRows(g.r - (y - g.y) / Math.max(1, g.rowH), g.rn);  // zoomed in on tracks, a drag also moves up and down
      const now = performance.now(), dt = Math.max(1, now - g.t);  // the hand's speed, px per ms, smoothed
      g.vx = 0.7 * g.vx + 0.3 * (x - (g.lx == null ? g.x : g.lx)) / dt;
      g.vy = 0.7 * g.vy + 0.3 * (y - (g.ly == null ? g.y : g.ly)) / dt;
      g.lx = x; g.ly = y; g.t = now;
    }
  });
  const lift = e => {
    if (!ptrs.delete(e.pointerId)) return;
    if (g && g.moved) L.dragged = true;
    const fling = !ptrs.size && g && g.moved && g.axis && performance.now() - g.t < 80 && !g.pinched ? [g.vx, L.rows ? g.vy : 0] : null;
    if (ptrs.size) { start(); if (g) g.pinched = true; } else { g = null; setTimeout(() => { L.dragged = false; }, 50); }
    if (fling && Math.hypot(fling[0], fling[1]) > 0.15) glide(fling[0], fling[1]);
  };
  ["pointerup", "pointercancel"].forEach(t => $("#tlrows").addEventListener(t, lift));
  $("#tlrows").addEventListener("wheel", e => {
    const tr = bars(); if (!tr) return;
    e.preventDefault();
    gliding++;
    const r = tr.getBoundingClientRect(), at = Math.min(1, Math.max(0, (e.clientX - r.left) / r.width));
    if (e.ctrlKey || e.metaKey) return zoomAt(Math.exp(e.deltaY * 0.01), at);
    if (e.altKey) { const [ra, rn] = rowSpan(), nn = Math.max(1, rn * Math.exp(e.deltaY * 0.01)); return setRows(ra + (rn - nn) / 2, nn); }
    const [a, z] = span(), n = z - a + 1, up = Math.abs(e.deltaY) > Math.abs(e.deltaX);
    const px = e.deltaMode === 1 ? 32 : e.deltaMode === 2 ? r.width : 1;  // lines or pages to pixels
    if (L.rows && up) return panBy(0, -e.deltaY * px * 1.5);  // zoomed in on tracks: the wheel moves up and down
    setView(a + (up ? e.deltaY : e.deltaX) * px * 1.5 / r.width * n, n);
  }, {passive: false});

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
