// The lane editor (Anthony, 7 December 2026: "I need an audio lane editor": split under the playhead, drag within
// the lane, silence allowed between clips, overlapping clips crossfade, each clip its own gain, over unity too, and
// its own fades). A tap on an audio lane's name in the timeline opens it over the timeline; the back key or Esc
// closes it. Only a collage lane can be edited (zpkt.app.lane_commands says so for any other).
//
// The page holds the lane's regions (lane.read) while a hand moves them and sends the whole lane back on release
// (lane.put): the app cuts and mixes the files, Live plays them, Listen streams them. Nothing here makes sound: the
// line through each clip is its gain and fades as drawn, the waveform is the sound's outline shaped by that line.
//
//   a clip, dragged sideways      moves along the lane (snaps to the 16th, other clips' edges and the playhead;
//                                 Alt: no snap); over another one it crossfades
//   a clip, dragged up or down    its gain (-70 to +24 dB; 0 dB holds a little)
//   the dot at a clip's corner    its fade in or fade out
//   a tap on the bar numbers, on the space between clips or on the clip already chosen: the playhead goes there
//   Split                         cuts the clip under the playhead (the chosen one first) in two
//
// A MIDI lane (Anthony, 10 December 2026: "MIDI also needs to be default collage") draws each clip's notes inside it;
// its clips drag, split and copy the same way, never over one another, and have no gain or fades.
(() => {
  "use strict";
  const L = window.zpktLine;
  if (!L) return;
  const $ = s => document.querySelector(s);
  const esc = s => String(s == null ? "" : s).replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
  const pct = v => `${v.toFixed(4)}%`;
  const MIN_S = 0.02;  // the shortest region, seconds (zpkt.live.collage.MIN_SECONDS)
  const DB = [-70, 24];
  const N = {track: null, name: "", color: "", lane: null, regions: [], got: [], sel: null, view: null, busy: false, drag: null, error: ""};

  const tempo = () => +(N.lane && N.lane.tempo) || +L.state.tempo || 120;
  const per = () => (N.lane && N.lane.beats_per_bar) || L.per();
  const rate = r => (r.bpm || tempo()) / 60;  // beats a second of the sound takes
  const secs = r => r.out - r.in;
  const len = r => secs(r) * rate(r);
  const endOf = r => r.at + len(r);
  const byId = id => N.regions.find(r => r.id === id);
  const midi = () => !!(N.lane && N.lane.midi);
  const plot = () => $("#tllane .lplot");
  const ppb = () => { const p = plot(); return p ? p.clientWidth / (N.view[1] - N.view[0]) : 1; };  // px a beat
  const xp = b => (b - N.view[0]) / (N.view[1] - N.view[0]) * 100;

  // ---- what a region plays: its fades, its crossfades (as zpkt.live.lane._overlaps), and its gain ---------------
  function overlaps() {
    const rs = [...N.regions].sort((a, b) => a.at - b.at || (a.id < b.id ? -1 : 1));
    const xf = new Map(rs.map(r => [r.id, {in: null, out: null}]));
    rs.forEach((a, i) => {
      for (const b of rs.slice(i + 1)) {
        const s = b.at, e = Math.min(endOf(a), endOf(b));
        if (e - s <= 1e-6 || endOf(a) > endOf(b) + 1e-6) continue;
        for (const [r, side] of [[a, "out"], [b, "in"]]) {
          const old = xf.get(r.id)[side];
          if (!old || e - s > old[1] - old[0]) xf.get(r.id)[side] = [s, e];
        }
      }
    });
    return xf;
  }
  function env(r, u, xf) {  // u: seconds into the region
    let g = 1;
    const L1 = secs(r);
    if (r.fade_in > 0 && u < r.fade_in) g *= 0.5 - 0.5 * Math.cos(Math.PI * u / r.fade_in);
    if (r.fade_out > 0 && u > L1 - r.fade_out) g *= 0.5 + 0.5 * Math.cos(Math.PI * Math.min(1, (u - (L1 - r.fade_out)) / r.fade_out));
    const x = xf && xf.get(r.id);
    for (const side of ["in", "out"]) {
      const w = x && x[side];
      if (!w) continue;
      const u0 = (w[0] - r.at) / rate(r), u1 = (w[1] - r.at) / rate(r);
      const t = Math.min(1, Math.max(0, (u - u0) / Math.max(u1 - u0, 1e-9)));
      g *= side === "in" ? Math.sin(Math.PI / 2 * t) : Math.cos(Math.PI / 2 * t);
    }
    return g;
  }
  // the gain as a height in the clip: -40 dB at the foot, +24 dB at the top (0 dB at 62.5 %)
  const level = db => Math.min(1, Math.max(0, (Math.max(-40, db) + 40) / 64));
  const lin = db => (db <= DB[0] ? 0 : Math.pow(10, db / 20));
  const dbText = db => (db <= DB[0] ? "−inf dB" : `${db > 0.05 ? "+" : db < -0.05 ? "−" : ""}${Math.abs(db).toFixed(1)} dB`);

  // ---- drawing -------------------------------------------------------------------------------------------------------
  const ICON = {
    back: '<path d="M15 5 8 12l7 7" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/>',
    split: '<circle cx="6" cy="18" r="2.6" fill="none" stroke="currentColor" stroke-width="2"/><circle cx="18" cy="18" r="2.6" fill="none" stroke="currentColor" stroke-width="2"/><path d="M7.8 16.2 16 4M16.2 16.2 8 4" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>',
    out: '<circle cx="10" cy="10" r="6.5" fill="none" stroke="currentColor" stroke-width="2.2"/><path d="m15 15 6 6M7 10h6" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"/>',
    in: '<circle cx="10" cy="10" r="6.5" fill="none" stroke="currentColor" stroke-width="2.2"/><path d="m15 15 6 6M7 10h6M10 7v6" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"/>',
    minus: '<path d="M6 12h12" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"/>',
    plus: '<path d="M6 12h12M12 6v12" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"/>',
  };
  const key = (k, label, icon, cls = "hk") => `<button type="button" class="${cls}" data-k="${k}" aria-label="${label}"><svg width="16" height="16" viewBox="0 0 24 24" aria-hidden="true">${ICON[icon]}</svg></button>`;

  function shell() {
    const el = $("#tllane");
    el.innerHTML = `<div class="ch">${key("close", "Back to the song", "back")}<span class="cn"><b><i class="cd" style="background:${esc(N.color || "#999")}"></i>${esc(N.name)}</b><small></small></span>${key("split", "Split the clip at the playhead", "split")}${key("out", "Zoom out", "out")}${key("in", "Zoom in", "in")}</div>`
      + `<div class="lb"><div class="lnums" data-seek="1"></div><div class="lplot" style="--c:${esc(N.color || "#999")}"><div class="lin"></div><i class="cph" hidden></i></div><div class="lsel"></div></div>`;
    el.hidden = false;
    const p = plot();
    p.addEventListener("pointerdown", down);
    p.addEventListener("pointermove", moveTo);
    p.addEventListener("pointerup", up);
    p.addEventListener("pointercancel", up);
    p.addEventListener("wheel", wheel, {passive: false});
  }

  function wave(r, cols, xf) {
    const pk = N.lane && N.lane.outlines && N.lane.outlines[r.source];
    if (!pk || !pk.peaks || !pk.peaks.length) return "";
    const v = pk.peaks, S = secs(r), g = lin(r.gain_db);
    let d = "";
    for (let k = 0; k < cols; k++) {
      const u0 = k / cols * S, u1 = (k + 1) / cols * S;
      let s0 = r.reversed ? r.out - u1 : r.in + u0, s1 = r.reversed ? r.out - u0 : r.in + u1;
      const i0 = Math.max(0, Math.floor(s0 * pk.rate)), i1 = Math.min(v.length, Math.max(i0 + 1, Math.ceil(s1 * pk.rate)));
      let top = 0;
      for (let i = i0; i < i1; i++) if (v[i] > top) top = v[i];
      const h = Math.min(46, top / 255 * 46 * g * env(r, (u0 + u1) / 2, xf));
      if (h < 0.3) continue;
      d += `M${k} ${(56 - h).toFixed(1)}h1v${(2 * h).toFixed(1)}h-1z`;
    }
    return d ? `<path class="wv" d="${d}"/>` : "";
  }
  function notes(r, cols) {  // a MIDI clip's notes, low to high in the clip's own pitch range
    const ns = r.notes || [];
    if (!ns.length) return "";
    const lo = Math.min(...ns.map(n => n[0])), hi = Math.max(...ns.map(n => n[0])), rows = Math.max(12, hi - lo + 3);
    const B = len(r), h = Math.max(1.5, Math.min(8, 96 / rows));
    let d = "";
    for (const [p, t, dur] of ns) {
      const x = t / B * cols, w = Math.max(0.8, dur / B * cols), y = 98 - ((p - lo + 1.5) / rows) * 96 - h / 2;
      d += `M${x.toFixed(2)} ${y.toFixed(2)}h${w.toFixed(2)}v${h.toFixed(2)}h${(-w).toFixed(2)}z`;
    }
    return `<path class="nt" d="${d}"/>`;
  }
  function cutNotes(ns, a, b) {  // the notes starting in beats [a, b), from a, cut at b (zpkt.live.lane.notes_between)
    return (ns || []).filter(n => n[1] >= a - 1e-6 && n[1] < b - 1e-6).map(n => [n[0], Math.max(0, n[1] - a), Math.min(n[2], b - n[1]), n[3], n[4]]);
  }
  function line(r, cols, xf) {  // the gain and fades as one line, as the clip plays them
    const S = secs(r), top = level(r.gain_db), n = Math.min(cols, 240);
    let d = "";
    for (let k = 0; k <= n; k++) {
      const u = k / n * S;
      d += `${k ? "L" : "M"}${(k / n * cols).toFixed(2)} ${(100 - 96 * top * env(r, u, xf)).toFixed(2)}`;
    }
    return `<path class="gl" d="${d}"/>`;
  }

  function draw() {
    const el = $("#tllane");
    if (N.track == null || el.hidden) return;
    const p = plot();
    if (!p) return;
    const sub = el.querySelector(".cn small");
    if (N.error) sub.textContent = N.error;
    else sub.textContent = N.lane ? `${N.regions.length} ${N.regions.length === 1 ? "clip" : "clips"}` : "";
    p.classList.toggle("busy", N.busy);
    if (!N.lane || !N.view) {  // not read yet, or the app would not open this lane: say why in the middle, not only under the name
      p.querySelector(".lin").innerHTML = `<div class="cwait"></div>` + (N.error ? `<p class="cerr">${esc(N.error)}</p>` : "");
      sel(); playhead(true); return;
    }
    const [v0, v1] = N.view, W = p.clientWidth, xf = overlaps();
    // bars
    const bpx = W / (v1 - v0) * per(), every = [1, 2, 4, 8, 16, 32, 64].find(k => bpx * k >= 28) || 128;
    let grid = "", nums = "";
    for (let b = Math.floor(v0 / per()); b * per() <= v1; b++) {
      const x = xp(b * per());
      if (x < -1) continue;
      grid += `<i class="${b % every ? "bt" : "br"}" style="left:${pct(x)}"></i>`;
      if (!(b % every)) nums += `<i style="left:${pct(x)}">${b + 1}</i>`;
    }
    if (bpx / per() >= 14) for (let q = Math.ceil(v0); q <= v1; q++) if (q % per()) grid += `<i class="bt q" style="left:${pct(xp(q))}"></i>`;
    $("#tllane .lnums").innerHTML = nums;
    // the regions: later ones over earlier ones, the chosen one on top
    const order = [...N.regions].sort((a, b) => a.at - b.at);
    const body = order.map((r, k) => {
      const a = xp(r.at), w = xp(endOf(r)) - a;
      if (a + w < -2 || a > 102) return "";
      const px = w / 100 * W, cols = Math.max(1, Math.min(1200, Math.round(px / 2)));
      const on = r.id === N.sel, top = level(r.gain_db);
      const fi = r.fade_in / secs(r) * 100, fo = r.fade_out / secs(r) * 100;
      const y = `calc(14px + (100% - 14px) * ${(1 - 0.96 * top).toFixed(4)})`;  // on the line, under the title bar
      return `<div class="lr ${on ? "on" : ""} ${r.muted ? "muted" : ""} ${px < 40 ? "nn" : ""}" data-id="${esc(r.id)}" style="left:${pct(a)};width:${pct(w)};z-index:${on ? 400 : k + 1}">`
        + `<span class="lt">${esc(r.name || "Clip")}</span>`
        + `<svg viewBox="0 0 ${cols} 100" preserveAspectRatio="none" aria-hidden="true">${r.midi ? notes(r, cols) : wave(r, cols, xf) + line(r, cols, xf)}</svg>`
        + (r.midi ? "" : on ? `<b class="fh" data-h="fade_in" style="left:max(7px, ${pct(fi)});top:${y}" aria-label="Fade in"></b><b class="fh" data-h="fade_out" style="left:min(calc(100% - 7px), ${pct(100 - fo)});top:${y}" aria-label="Fade out"></b>` : "")
        + (!r.midi && (on || Math.abs(r.gain_db) > 0.05) ? `<small class="gd">${dbText(r.gain_db)}</small>` : "")
        + `</div>`;
    }).join("");
    p.querySelector(".lin").innerHTML = grid + body;
    sel();
    playhead(true);
  }
  function sel() {
    const r = N.lane && byId(N.sel), box = $("#tllane .lsel");
    if (!box) return;
    if (!r) { box.innerHTML = ""; box.classList.add("none"); return; }
    box.classList.remove("none");
    box.innerHTML = `<b><i class="cd" style="background:${esc(r.color || N.color || "#999")}"></i>${esc(r.name || "Clip")}</b>`;
    if (r.midi) return;  // a MIDI clip has no gain or fades
    box.innerHTML += `${key("g-", "Gain down 1 dB", "minus", "hk sm")}<button type="button" class="gv" data-k="g0" aria-label="Gain, tap for 0 dB">${dbText(r.gain_db)}</button>${key("g+", "Gain up 1 dB", "plus", "hk sm")}`
      + `<span class="fv"><i class="fi"></i>${r.fade_in.toFixed(2)} s</span><span class="fv"><i class="fo"></i>${r.fade_out.toFixed(2)} s</span>`;
  }
  // the playhead, and whether Split has a clip to cut
  let lastPos = null;
  function under(pos) {
    if (pos == null) return null;
    const inside = r => pos > r.at + MIN_S * rate(r) && pos < endOf(r) - MIN_S * rate(r);
    const s = byId(N.sel);
    if (s && inside(s)) return s;
    return [...N.regions].sort((a, b) => b.at - a.at).find(inside) || null;
  }
  function playhead(force) {
    const ph = $("#tllane .cph"), pos = L.state.pos;
    if (!ph || !N.view) return;
    if (!force && pos === lastPos) return;
    lastPos = pos;
    const x = pos == null ? -1 : xp(pos);
    ph.hidden = !(x >= 0 && x <= 100);
    ph.style.left = pct(x);
    const k = $('#tllane [data-k="split"]');
    if (k) k.disabled = N.busy || !under(pos);
  }
  function tickHead() { if (N.track != null) { playhead(false); requestAnimationFrame(tickHead); } }

  // ---- reading and writing ---------------------------------------------------------------------------------------
  // A read the app did not answer (a network blip) keeps the lane as the app last had it, never an edit that was
  // not sent, and asks again every few seconds until the app answers (and at once when the page reconnects).
  let readRetry = 0;
  async function read() {
    clearTimeout(readRetry); readRetry = 0;
    const keep = byId(N.sel), track = N.track;
    const r = await L.command("lane.read", {track});
    if (N.track !== track) return;
    if (!r.ok) {
      N.error = r.body.error || "The lane could not be read.";
      if (r.offline) {
        N.regions = N.got.map(x => ({...x}));
        readRetry = setTimeout(() => { if (N.track === track && !N.drag && !N.busy) read(); }, 3000);
      } else N.lane = null;
      N.view = N.view || [0, 16 * per()];
      draw();
      return;
    }
    N.error = "";
    N.lane = r.body; N.name = r.body.name || N.name;
    N.got = r.body.regions.map(x => ({...x}));
    N.regions = N.got.map(x => ({...x}));
    if (keep) {  // the chosen clip stays chosen: the same sound nearest where it was
      const same = N.regions.filter(x => x.source === keep.source && Math.abs(x.at - keep.at) < 1e-3);
      N.sel = same.length ? same[0].id : (byId(keep.id) ? keep.id : null);
    }
    if (!N.view) {
      if (L.view) N.view = [(L.view[0] - 1) * per(), L.view[1] * per()];
      else if (N.regions.length) {
        const lo = Math.min(...N.regions.map(x => x.at)), hi = Math.max(...N.regions.map(endOf)), pad = Math.max(per(), (hi - lo) * 0.1);
        N.view = [Math.max(0, lo - pad), hi + 2 * pad];
      } else N.view = [0, 16 * per()];
      viewAt(N.view[0], N.view[1] - N.view[0]);
    }
    draw();
  }
  const FIELDS = ["source", "in", "out", "reversed", "at", "gain_db", "fade_in", "fade_out", "name"];
  let timer = 0;
  function later() { clearTimeout(timer); timer = setTimeout(commit, 450); }  // the gain keys: one row for a run
  const put = () => L.command("lane.put", {track: N.track, rev: N.lane.rev, regions: N.regions.map(r => Object.fromEntries(FIELDS.map(f => [f, r[f]])))});
  function said(r) {
    if (!r.ok) L.caption({bar: null, cmd: "", say: r.body.error || "Live did not take the change."}, true);
    else if (r.body.changed) L.caption({bar: null, cmd: "", say: r.body.words || "Lane changed"});
  }
  async function commit() {
    clearTimeout(timer); timer = 0;
    if (!N.lane || N.busy) return;
    N.busy = true; draw();
    const r = await put();
    N.busy = false;
    said(r);
    await read();
  }

  // ---- hands ---------------------------------------------------------------------------------------------------------
  function snap(at, r, free) {  // a region's new start: the 16th, the other clips' edges, the playhead
    if (free) return Math.max(0, at);
    const px = ppb(), near = 10 / px, len1 = len(r);
    let best = null, gap = near;
    const edges = [];
    for (const o of N.regions) if (o.id !== r.id) edges.push(o.at, endOf(o));
    if (L.state.pos != null) edges.push(L.state.pos);
    for (const e of edges) for (const s of [e, e - len1]) if (Math.abs(s - at) < gap) { gap = Math.abs(s - at); best = s; }
    if (best != null) return Math.max(0, best);
    const g = px * 0.25 >= 8 ? 0.25 : px >= 8 ? 1 : per();
    return Math.max(0, Math.round(at / g) * g);
  }
  function down(e) {
    if (N.busy || !N.lane || (e.button != null && e.button > 0)) return;
    const p = plot(), h = e.target.closest(".fh"), rg = e.target.closest(".lr");
    const r = rg && byId(rg.dataset.id);
    try { p.setPointerCapture(e.pointerId); } catch (err) { /* synthetic pointers */ }
    N.drag = {x: e.clientX, y: e.clientY, mode: h ? h.dataset.h : r ? "clip" : "empty", id: r && r.id, was: r ? {...r} : null, view: [...N.view], moved: false, chosen: r && r.id === N.sel};
    if (r && r.id !== N.sel) { N.sel = r.id; draw(); }
    e.preventDefault();
  }
  function moveTo(e) {
    const d = N.drag;
    if (!d) return;
    const dx = e.clientX - d.x, dy = e.clientY - d.y;
    if (!d.moved && Math.hypot(dx, dy) < 6) return;
    if (!d.moved) {
      d.moved = true;
      if (d.mode === "clip") d.mode = Math.abs(dx) >= Math.abs(dy) || midi() ? "move" : "gain";
      if (d.mode === "empty") d.mode = "pan";
    }
    const r = d.id && byId(d.id), px = ppb();
    if (d.mode === "move") r.at = snap(d.was.at + dx / px, r, e.altKey);
    else if (d.mode === "gain") {
      const h = plot().clientHeight * 0.96;
      let db = d.was.gain_db <= -40 && dy < 0 ? -40 : d.was.gain_db;
      db = Math.min(DB[1], db - dy / h * 64);
      if (db < -40) db = DB[0];
      if (Math.abs(db) < 0.6) db = 0;
      r.gain_db = Math.round(db * 10) / 10;
    } else if (d.mode === "fade_in" || d.mode === "fade_out") {
      const ps = px * rate(r), S = secs(r), other = d.mode === "fade_in" ? r.fade_out : r.fade_in;
      const v = d.was[d.mode] + (d.mode === "fade_in" ? dx : -dx) / ps;
      r[d.mode] = Math.round(Math.min(S - other, Math.max(0, v)) * 100) / 100;
    } else if (d.mode === "pan") {
      viewAt(d.view[0] - dx / px, d.view[1] - d.view[0]);
    }
    draw();
  }
  function up(e) {
    const d = N.drag;
    N.drag = null;
    if (!d) return;
    if (!d.moved) {  // a tap: the playhead goes there, unless it chose a clip
      if (d.mode === "clip" && !d.chosen) return;
      const box = plot().getBoundingClientRect();
      seek(N.view[0] + (e.clientX - box.left) / ppb());
      return;
    }
    const r = d.id && byId(d.id);
    if (r && ["move", "gain", "fade_in", "fade_out"].includes(d.mode)) {
      const keys = {move: "at", gain: "gain_db"}[d.mode] || d.mode;
      if (Math.abs(r[keys] - d.was[keys]) > 1e-9) commit();
    }
  }
  function seek(beat) {
    beat = Math.max(0, Math.round(beat * 4) / 4);
    L.state.pos = beat; playhead(true);
    L.move("seek", {beat});
  }
  // how far the lane reaches, in beats: the song, or its clips where they reach further, and a bar after. The view
  // never goes wider or further right (zoomed out to 4096 beats on a 194-bar song, and the wheel panned on for ever).
  function extent() {
    const song = (L.song && L.song.bars ? L.song.bars : 16) * per();
    return Math.max(song, ...N.regions.map(endOf)) + per();
  }
  // the view [a, a + w], kept inside the lane
  function viewAt(a, w) {
    const all = extent();
    w = Math.min(w, all);
    a = Math.min(Math.max(0, a), all - w);
    N.view = [a, a + w];
  }
  function wheel(e) {
    if (!N.view) return;
    e.preventDefault();
    const w = N.view[1] - N.view[0], box = plot().getBoundingClientRect();
    if (e.ctrlKey || e.metaKey) {
      const at = N.view[0] + (e.clientX - box.left) / box.width * w;
      zoom(Math.exp(e.deltaY * 0.01), at);
    } else {
      viewAt(N.view[0] + (e.deltaX || e.deltaY) / ppb(), w); draw();
    }
  }
  function zoom(f, at) {
    const w = N.view[1] - N.view[0], nw = Math.min(extent(), Math.max(1, w * f));
    if (at == null) at = L.state.pos != null && L.state.pos >= N.view[0] && L.state.pos <= N.view[1] ? L.state.pos : N.view[0] + w / 2;
    viewAt(at - (at - N.view[0]) * nw / w, nw); draw();
  }
  function split() {
    const pos = L.state.pos, r = under(pos);
    if (!r || N.busy) return;
    const u = (pos - r.at) / rate(r), S = secs(r);
    const left = {...r}, right = {...r, at: pos};
    if (r.reversed) { left.in = r.out - u; right.out = r.out - u; } else { left.out = r.in + u; right.in = r.in + u; }
    left.fade_in = Math.min(r.fade_in, u); left.fade_out = 0;
    right.fade_in = 0; right.fade_out = Math.min(r.fade_out, S - u);
    right.id = `${r.id}~r`;
    if (r.midi) { const ub = pos - r.at; left.notes = cutNotes(r.notes, 0, ub); right.notes = cutNotes(r.notes, ub, len(r)); }
    N.regions = N.regions.filter(x => x !== r).concat([left, right]);
    N.sel = right.id;
    draw(); commit();
  }
  $("#tllane").addEventListener("click", e => {
    const k = e.target.closest("[data-k]");
    if (k) {
      const r = byId(N.sel);
      if (k.dataset.k === "close") return close();
      if (k.dataset.k === "split") return split();
      if (k.dataset.k === "in" || k.dataset.k === "out") return zoom(k.dataset.k === "in" ? 0.5 : 2);
      if (r && !N.busy && k.dataset.k[0] === "g") {
        r.gain_db = k.dataset.k === "g0" ? 0 : Math.min(DB[1], Math.max(-40, Math.round(r.gain_db) + (k.dataset.k === "g+" ? 1 : -1)));
        draw(); later();
      }
      return;
    }
    const n = e.target.closest(".lnums");
    if (n) { const box = n.getBoundingClientRect(); seek(N.view[0] + (e.clientX - box.left) / box.width * (N.view[1] - N.view[0])); }
  });

  function open(track, name, color) {
    N.track = track; N.name = name; N.color = color; N.lane = null; N.regions = []; N.got = []; N.sel = null; N.error = "";
    N.view = null; N.busy = false;
    const tl = $("#tl"); tl.scrollTop = 0; tl.scrollLeft = 0;  // the header (and Back) on screen, whatever focus scrolled
    shell(); draw(); read();
    requestAnimationFrame(tickHead);
  }
  function close(send = true) {
    // a change still waiting for its run to end (the gain keys) is sent now, not dropped: Back within 450 ms of a
    // gain key lost it. Not when another song is open (`send` false): the lane is not there any more.
    if (send && timer && N.lane && N.track != null) { clearTimeout(timer); timer = 0; put().then(said); }
    N.track = null; N.lane = null; N.got = []; N.drag = null; clearTimeout(timer); timer = 0; clearTimeout(readRetry); readRetry = 0;
    const el = $("#tllane"); el.hidden = true; el.innerHTML = "";
  }
  document.addEventListener("keydown", e => { if (e.key === "Escape" && N.track != null && !e.target.closest("input")) close(); });
  window.addEventListener("resize", () => draw());
  window.zpktLane = {
    open, close,
    refresh() { if (N.track != null && !N.drag && !N.busy) read(); },
    get state() { return N; },
  };
})();
