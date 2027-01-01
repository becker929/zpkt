// The song as lanes under a ruler: its tracks, what plays in each clip, zoom, pan, and one clip in detail. The timeline
// (/line/, line.js) draws the song in Live with it, and the chat page (/daw/chat, whole.js) a song of zpkt daw.
//
//   const T = zpktTimeline(L, page)
//
// `L` is the page's state, and it stays the page's: {song, state, view, rows, clips, peaks, marks, notes, lanes, pins}.
//   song    {bars, beats_per_bar, tracks: [{id, name, color, muted, hush, lane, regions}], locators}. `hush`: why nobody
//           hears the track, or nothing
//   state   {tempo, pos}
// `page` is what the page does itself:
//   command(kind, args)   "arrangement.clips" and "arrangement.peaks" (zpkt.app.clipview has their form)
//   seek(beat)            a tap beside the clips
//   pin(p)                a tap on a pin. Only a page with pins has it
//   head()                called when the playhead is drawn, for what the page draws there. May be left out
//   tracks(all)           those of the song that are shown. Left out: all
//   facts(first, last)    the words over the ruler, from the bars in view. Left out: the tempo, and the bars when zoomed
//
// The page has #tl with #tlbar, #tlrows, #tlhead and #tlclip in it, and timeline.css. Nothing here makes sound.
window.zpktTimeline = (L, page) => {
  "use strict";
  const $ = s => document.querySelector(s);
  const esc = s => String(s == null ? "" : s).replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));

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
    tl.classList.toggle("low", all > 0 && box.clientHeight / rowSpan()[1] < 26);  // no room for a name and a picture in a clip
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
    const r = await page.command("arrangement.clips");
    if (!r.ok) return;
    L.clips = r.body.clips || {};
    draw(); clipPanel();
    for (const c of Object.values(L.clips)) {
      if (c.kind !== "audio" || !c.file || L.peaks.has(c.file)) continue;
      const p = page.command("arrangement.peaks", {file: c.file});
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
    return `<div class="cnums bare">${g.nums}</div><div class="cplot"><div class="cgrid wav" style="--c:${esc(color)}">${g.lines}<svg viewBox="0 0 ${w.toFixed(4)} 100" preserveAspectRatio="none">${body}</svg><i class="cph" hidden></i></div></div>`;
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
    const {start, end} = c || r;  // a clip can be drawn in pieces (zpkt.daw.timeline), and this is about all of it
    const from = Math.round(start / per()) + 1, to = Math.max(from, Math.round(end / per()));
    const loop = c && c.looping && c.le > c.ls ? c.le - c.ls : 0;
    const sub = [t.name, from === to ? `bar ${from}` : `bars ${from}–${to}`, loop ? `loops every ${nbars(loop)} ${nbars(loop) === 1 ? "bar" : "bars"}` : "", t.hush ? `silent: ${t.hush}` : ""].filter(Boolean).join(" · ");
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
    const facts = page.facts ? page.facts(Math.round(va), Math.round(vz)) : [L.state.tempo ? +(+L.state.tempo).toFixed(2) : "", L.view ? `${Math.round(va)}–${Math.round(vz)}` : ""].filter(Boolean).join(" · ");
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
    const all = page.tracks ? page.tracks(L.song.tracks) : L.song.tracks;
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
        return `<i class="rg ${r.muted ? "muted" : ""} ${px < 36 ? "nn" : ""}" data-r="${esc(r.id)}" role="button" tabindex="0" aria-label="Inspect clip ${esc(r.name)} on ${esc(t.name)}" style="left:${pct(xb(from))};width:${pct(wb(to - from))};${r.color ? `--c:${esc(r.color)}` : ""}" title="${esc(r.name)}"><span>${esc(r.name)}</span>${inside(r, from, to, px)}</i>`;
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
    if (page.head) page.head();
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

  // ---- hands ---------------------------------------------------------------------------------------------------------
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
    if (b) return page.pin(L.pins[+b.dataset.pin]);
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
      return page.seek(beat);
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

  const hold = () => { gliding++; };  // a hand on something else stops a glide
  return {esc, per, span, xv, draw, head, setRows, shownTracks, region, loadClips, clipPanel, closeClip, hold};
};
