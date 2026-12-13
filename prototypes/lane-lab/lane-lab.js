// Lane Lab — standalone mobile audio-lane interaction prototype for zpkt.
// Strictly visual/tactile (contrib/docs/sound.md): zero Web Audio synthesis or DSP.
// Three modes share one 32-bar techno fixture, one undo/redo stack, and one structured op log:
//   1. wheel — dual thumb encoders (horizontal jog + vertical lane drum) with vertical gear shift
//   2. slide — tap-to-arm accordion multi-lane canvas + relative lower thumb trackpad
//   3. chain — staged multi-step action sequences with live dotted ghost diff preview
(() => {
  "use strict";

  const BPM = 132;
  const BEATS_PER_BAR = 4;
  const TOTAL_BARS = 32;
  const TOTAL_BEATS = TOTAL_BARS * BEATS_PER_BAR;
  const BPS = BPM / 60;
  const MIN_BEATS = 0.25;
  const DB_MIN = -40;
  const DB_MAX = 18;
  const SNAPS = [
    { v: 4, label: "1 bar" },
    { v: 1, label: "1 beat" },
    { v: 0.25, label: "1/16" },
    { v: 0, label: "free" },
  ];
  const PALETTE = ["#f08c4b", "#89b4fa", "#d4a5ff", "#6fd6a8", "#f3c95b", "#f28b82", "#7bdff2"];

  const $ = (s, root = document) => root.querySelector(s);
  const esc = s => String(s == null ? "" : s).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
  const clone = x => JSON.parse(JSON.stringify(x));
  const r2 = v => Math.round(v * 100) / 100;
  const r1 = v => Math.round(v * 10) / 10;
  const pct = v => `${v.toFixed(4)}%`;
  const endOf = c => c.at + c.len;
  const dbText = db => (db <= DB_MIN ? "-inf" : `${db > 0.05 ? "+" : ""}${db.toFixed(1)} dB`);
  const gainLevel = db => clamp((Math.max(DB_MIN, db) - DB_MIN) / (DB_MAX - DB_MIN), 0, 1);
  const barBeat = b => {
    const clamped = Math.max(0, b);
    const bar = Math.floor(clamped / BEATS_PER_BAR) + 1;
    const rem = clamped - (bar - 1) * BEATS_PER_BAR;
    const beat = Math.floor(rem) + 1;
    const sub = Math.round((rem - Math.floor(rem)) * 4);
    if (sub === 0) return `${bar}.${beat}`;
    return `${bar}.${beat}.${sub + 1}`;
  };
  const snapLabel = v => (SNAPS.find(s => s.v === v) || SNAPS[1]).label;
  const haptic = (ms = 4) => { try { if (navigator.vibrate) navigator.vibrate(ms); } catch (_) { /* unsupported */ } };

  // Deterministic normalized peak tables [0..1] representing rendered source audio (visual only).
  function makePeaks(kind, seed, count = 256) {
    let s = seed >>> 0;
    const rnd = () => { s = (s * 1664525 + 1013904223) >>> 0; return s / 4294967296; };
    const out = new Array(count);
    for (let i = 0; i < count; i++) {
      const t = i / count; // fraction across an 8-bar (32-beat) source
      const beat = (t * 32) % 1;
      const step = (t * 128) % 1;
      const idx16 = Math.floor(t * 128) % 16;
      let v = 0.08;
      if (kind === "kick") {
        v = beat < 0.09 ? 0.98 : 0.88 * Math.exp(-(beat - 0.09) * 5.2) + 0.04 * rnd();
      } else if (kind === "rumble") {
        const swell = Math.sin(clamp((beat - 0.14) / 0.84, 0, 1) * Math.PI);
        v = 0.12 + 0.74 * swell * (0.85 + 0.15 * rnd());
      } else if (kind === "synth") {
        const pat = [1, 0, 0.35, 0.85, 0, 0.4, 0.92, 0, 0.25, 0.95, 0, 0.45, 0.78, 0, 0.6, 0.2][idx16];
        v = pat * Math.exp(-step * 2.8) * (0.78 + 0.22 * Math.sin(t * Math.PI * 6)) + 0.06 * rnd();
      } else if (kind === "vox") {
        const phrase = Math.sin(t * Math.PI * 5) > 0.22 ? Math.pow(Math.sin(t * Math.PI * 19), 2) : 0;
        v = 0.04 + phrase * (0.55 + 0.42 * rnd());
      } else if (kind === "hats") {
        const acc = idx16 % 4 === 2 ? 0.92 : idx16 % 2 === 1 ? 0.52 : 0.22;
        v = acc * Math.exp(-step * 4.5) * (0.8 + 0.2 * rnd());
      } else {
        v = 0.1 + 0.85 * Math.pow(t, 1.8) * (0.7 + 0.3 * rnd());
      }
      out[i] = clamp(v, 0.03, 1);
    }
    return out;
  }

  const SOURCES = {
    kick_909: { durBeats: 32, peaks: makePeaks("kick", 11) },
    rumble_sub: { durBeats: 32, peaks: makePeaks("rumble", 29) },
    arp_acid: { durBeats: 32, peaks: makePeaks("synth", 47) },
    chord_dub: { durBeats: 32, peaks: makePeaks("synth", 73) },
    hats_ride: { durBeats: 32, peaks: makePeaks("hats", 91) },
    vox_cut: { durBeats: 32, peaks: makePeaks("vox", 107) },
    riser_rev: { durBeats: 16, peaks: makePeaks("fill", 131, 128) },
  };

  let nextId = 100;
  const uid = p => `${p}${++nextId}`;

  function initialDoc() {
    nextId = 100;
    return {
      lanes: [
        { id: "l-kick", name: "Kick", color: "#f08c4b" },
        { id: "l-sub", name: "Rumble", color: "#89b4fa" },
        { id: "l-syn", name: "Synths 1", color: "#d4a5ff" },
        { id: "l-vox", name: "Voices 1", color: "#6fd6a8" },
      ],
      clips: [
        { id: "c1", lane: "l-kick", name: "kick_main", source: "kick_909", at: 0, len: 32, srcIn: 0, gain: 0, fi: 0, fo: 0, rev: false, muted: false },
        { id: "c2", lane: "l-kick", name: "kick_peak", source: "kick_909", at: 48, len: 64, srcIn: 0, gain: 0.5, fi: 0, fo: 0.05, rev: false, muted: false },
        { id: "c3", lane: "l-sub", name: "rumble_a", source: "rumble_sub", at: 0, len: 32, srcIn: 0, gain: -2.0, fi: 0.2, fo: 0.3, rev: false, muted: false },
        { id: "c4", lane: "l-sub", name: "rumble_b", source: "rumble_sub", at: 48, len: 64, srcIn: 8, gain: -1.5, fi: 0.1, fo: 0.4, rev: false, muted: false },
        { id: "c5", lane: "l-syn", name: "arp_loop", source: "arp_acid", at: 16, len: 32, srcIn: 0, gain: -1.0, fi: 0.25, fo: 0.25, rev: false, muted: false },
        { id: "c6", lane: "l-syn", name: "chord_tail", source: "chord_dub", at: 64, len: 32, srcIn: 4, gain: -3.0, fi: 0.15, fo: 0.6, rev: false, muted: false },
        { id: "c7", lane: "l-vox", name: "vox_hook", source: "vox_cut", at: 24, len: 16, srcIn: 2, gain: 0, fi: 0.1, fo: 0.2, rev: false, muted: false },
        { id: "c8", lane: "l-vox", name: "riser_in", source: "riser_rev", at: 40, len: 8, srcIn: 8, gain: -2.5, fi: 0.5, fo: 0.05, rev: false, muted: false },
      ],
    };
  }

  const S = {
    mode: "wheel",
    doc: initialDoc(),
    undo: [],
    redo: [],
    log: [],
    logPage: 0,
    playhead: 24, // bar 7.1
    playing: false,
    loopOn: true,
    loop: [16, 32], // bar 5.1 -> 9.1
    snap: 1, // beats
    laneId: "l-syn",
    clipId: "c5",
    view: [0, 96], // bars 1..25 visible in Wheel; clamped to [0, TOTAL_BEATS]
    status: "Drag the wheel horizontally; slide vertically to shift gear.",
    // Wheel state
    wParam: "pos", // pos | in | out | gain | fade | head
    wFadeSide: "fi",
    wBaseGear: "snap", // fine | tight | snap | fast
    wActiveGear: null,
    wPhaseX: 0,
    wPhaseY: 0,
    wDragging: false,
    wDrumDrag: false,
    wBadge: "",
    wTick: false,
    // Slide state
    sView: [0, TOTAL_BEATS],
    sPadMode: "move", // move | trim | env | range
    sFine: false,
    sRange: null, // [a, b]
    sDrag: null,
    sSnapX: null,
    sLoupe: null, // { x, y, text }
    sNewHot: false,
    // Chain state
    cFlow: null, // active wizard state or null
    cLast: null, // last recipe snapshot for Replay
    cJogPhase: 0,
  };

  // ---- helpers on document ----
  const laneById = (id, doc = S.doc) => doc.lanes.find(l => l.id === id) || doc.lanes[0];
  const clipById = (id, doc = S.doc) => doc.clips.find(c => c.id === id) || null;
  const clipsOn = (laneId, doc = S.doc) => doc.clips.filter(c => c.lane === laneId).sort((a, b) => a.at - b.at);

  function ensureSelection() {
    if (!S.doc.lanes.some(l => l.id === S.laneId)) S.laneId = S.doc.lanes[0].id;
    const c = clipById(S.clipId);
    if (c) S.laneId = c.lane;
    else {
      const first = clipsOn(S.laneId)[0] || S.doc.clips[0] || null;
      S.clipId = first ? first.id : null;
    }
  }

  function commit(beforeDoc, summary, ops) {
    S.undo.push({ doc: beforeDoc, laneId: S.laneId, clipId: S.clipId, summary });
    if (S.undo.length > 60) S.undo.shift();
    S.redo = [];
    S.log.unshift({ n: S.log.length + 1, mode: S.mode, summary, ops });
    S.logPage = 0;
    S.status = summary;
    haptic(6);
    render();
  }

  function doUndo() {
    const item = S.undo.pop();
    if (!item) return;
    S.redo.push({ doc: clone(S.doc), laneId: S.laneId, clipId: S.clipId, summary: item.summary });
    S.doc = item.doc;
    ensureSelection();
    S.status = `Undo: ${item.summary}`;
    render();
  }

  function doRedo() {
    const item = S.redo.pop();
    if (!item) return;
    S.undo.push({ doc: clone(S.doc), laneId: S.laneId, clipId: S.clipId, summary: item.summary });
    S.doc = item.doc;
    S.laneId = item.laneId;
    S.clipId = item.clipId;
    ensureSelection();
    S.status = `Redo: ${item.summary}`;
    render();
  }

  function nextLaneName(base = "Lane", doc = S.doc) {
    const root = base.replace(/\s+\d+$/, "").replace(/\s+cut$/i, "");
    for (let i = 2; i < 40; i++) {
      const candidate = `${root} ${i}`;
      if (!doc.lanes.some(l => l.name === candidate)) return candidate;
    }
    return `${root} ${doc.lanes.length + 1}`;
  }

  function addLane(doc, name, color) {
    const lane = {
      id: uid("l"),
      name: name || nextLaneName("Lane", doc),
      color: color || PALETTE[doc.lanes.length % PALETTE.length],
    };
    doc.lanes.push(lane);
    return lane;
  }

  function setView(key, a, w) {
    const span = clamp(w, 8, TOTAL_BEATS);
    const start = clamp(a, 0, TOTAL_BEATS - span);
    S[key] = [start, start + span];
  }

  function snapBeat(val, step, clipId, laneId, pxPerBeat, allowMag = true) {
    if (allowMag && pxPerBeat > 0) {
      const tol = 9 / pxPerBeat;
      const targets = [S.playhead];
      if (S.loopOn) targets.push(S.loop[0], S.loop[1]);
      for (const o of S.doc.clips) {
        if (o.id === clipId) continue;
        if (laneId && o.lane !== laneId) continue;
        targets.push(o.at, endOf(o));
      }
      const moving = clipById(clipId);
      const len = moving ? moving.len : 0;
      let best = null;
      let bestGap = tol;
      let guide = null;
      for (const t of targets) {
        for (const cand of [t, len ? t - len : t]) {
          const g = Math.abs(cand - val);
          if (g < bestGap) { bestGap = g; best = cand; guide = t; }
        }
      }
      if (best != null) return { v: clamp(r2(best), 0, TOTAL_BEATS), guide };
    }
    if (!step) return { v: clamp(r2(val), 0, TOTAL_BEATS), guide: null };
    return { v: clamp(r2(Math.round(val / step) * step), 0, TOTAL_BEATS), guide: null };
  }

  // ---- overlap crossfade computation (mirrors src/zpkt/app/static/shell/lane.js) ----
  function computeOverlaps(list) {
    const rs = [...list].sort((a, b) => a.at - b.at || (a.id < b.id ? -1 : 1));
    const xf = new Map(rs.map(r => [r.id, { in: null, out: null }]));
    for (let i = 0; i < rs.length; i++) {
      const a = rs[i];
      for (let j = i + 1; j < rs.length; j++) {
        const b = rs[j];
        const s = b.at;
        const e = Math.min(endOf(a), endOf(b));
        if (e - s <= 1e-4 || endOf(a) > endOf(b) + 1e-4) continue;
        const oa = xf.get(a.id).out;
        if (!oa || e - s > oa[1] - oa[0]) xf.get(a.id).out = [s, e];
        const ob = xf.get(b.id).in;
        if (!ob || e - s > ob[1] - ob[0]) xf.get(b.id).in = [s, e];
      }
    }
    return xf;
  }

  function clipEnv(c, beatOffset, x) {
    const durS = c.len / BPS;
    const u = beatOffset / BPS;
    let g = 1;
    if (c.fi > 0 && u < c.fi) g *= 0.5 - 0.5 * Math.cos(Math.PI * u / c.fi);
    if (c.fo > 0 && u > durS - c.fo) g *= 0.5 + 0.5 * Math.cos(Math.PI * clamp((u - (durS - c.fo)) / c.fo, 0, 1));
    if (x) {
      for (const side of ["in", "out"]) {
        const w = x[side];
        if (!w) continue;
        const b0 = w[0] - c.at;
        const b1 = w[1] - c.at;
        const t = clamp((beatOffset - b0) / Math.max(b1 - b0, 1e-6), 0, 1);
        g *= side === "in" ? Math.sin(Math.PI * 0.5 * t) : Math.cos(Math.PI * 0.5 * t);
      }
    }
    return g;
  }

  function clipSvg(c, cols, x, showLine) {
    const src = SOURCES[c.source] || SOURCES.arp_acid;
    const pk = src.peaks;
    const n = Math.max(12, Math.min(140, Math.round(cols)));
    const gainLin = c.gain <= DB_MIN ? 0 : Math.pow(10, c.gain / 20);
    let wd = "";
    for (let k = 0; k < n; k++) {
      const f = (k + 0.5) / n;
      const bOff = f * c.len;
      const sb = c.rev ? (c.srcIn + c.len - bOff) : (c.srcIn + bOff);
      const wrap = ((sb % src.durBeats) + src.durBeats) % src.durBeats;
      const idx = Math.min(pk.length - 1, Math.floor((wrap / src.durBeats) * pk.length));
      const h = Math.min(46, pk[idx] * 42 * gainLin * clipEnv(c, bOff, x));
      if (h < 0.6) continue;
      wd += `M${k} ${(52 - h).toFixed(1)}h0.88v${(h * 2).toFixed(1)}h-0.88z`;
    }
    let xfRects = "";
    if (x) {
      for (const side of ["in", "out"]) {
        const w = x[side];
        if (!w) continue;
        const x0 = clamp((w[0] - c.at) / c.len, 0, 1) * n;
        const x1 = clamp((w[1] - c.at) / c.len, 0, 1) * n;
        xfRects += `<rect class="xf" x="${x0.toFixed(1)}" y="0" width="${Math.max(0.5, x1 - x0).toFixed(1)}" height="100"/>`;
      }
    }
    let ld = "";
    if (showLine) {
      const top = gainLevel(c.gain);
      const steps = Math.min(n, 72);
      for (let k = 0; k <= steps; k++) {
        const bOff = (k / steps) * c.len;
        const y = 98 - 92 * top * clipEnv(c, bOff, x);
        ld += `${k ? "L" : "M"}${((k / steps) * n).toFixed(1)} ${y.toFixed(1)}`;
      }
    }
    return `<svg viewBox="0 0 ${n} 100" preserveAspectRatio="none" aria-hidden="true">${xfRects}<path class="wv" d="${wd}"/>${ld ? `<path class="gl" d="${ld}"/>` : ""}</svg>`;
  }

  function renderRulerHtml(view, extra = "") {
    const [v0, v1] = view;
    const spanBars = (v1 - v0) / BEATS_PER_BAR;
    const every = spanBars <= 6 ? 1 : spanBars <= 14 ? 2 : 4;
    let html = "";
    for (let bar = Math.floor(v0 / BEATS_PER_BAR); bar * BEATS_PER_BAR <= v1; bar++) {
      if (bar % every !== 0) continue;
      const x = ((bar * BEATS_PER_BAR - v0) / (v1 - v0)) * 100;
      if (x < -1 || x > 99.5) continue;
      html += `<i style="left:${pct(x)}">${bar + 1}</i>`;
    }
    const lx = ((S.loop[0] - v0) / (v1 - v0)) * 100;
    const lw = ((S.loop[1] - S.loop[0]) / (v1 - v0)) * 100;
    html += `<span class="lpbar ${S.loopOn ? "on" : ""}" style="left:${pct(lx)};width:${pct(lw)}"></span>`;
    return html + extra;
  }

  function renderGridHtml(view, showBeats, snapX = null) {
    const [v0, v1] = view;
    let html = "";
    if (S.loopOn) {
      const lx = ((S.loop[0] - v0) / (v1 - v0)) * 100;
      const lw = ((S.loop[1] - S.loop[0]) / (v1 - v0)) * 100;
      html += `<div class="lpshade" style="left:${pct(lx)};width:${pct(lw)}"></div>`;
    }
    for (let b = Math.ceil(v0); b <= v1; b++) {
      const isBar = b % BEATS_PER_BAR === 0;
      if (!isBar && !showBeats) continue;
      const x = ((b - v0) / (v1 - v0)) * 100;
      html += `<i class="gridline ${isBar ? "bar" : "sub"}" style="left:${pct(x)}"></i>`;
    }
    if (snapX != null) {
      const sx = ((snapX - v0) / (v1 - v0)) * 100;
      if (sx >= 0 && sx <= 100) html += `<i class="gridline snap" style="left:${pct(sx)}"></i>`;
    }
    return html;
  }

  function pheadHtml(view) {
    const x = ((S.playhead - view[0]) / (view[1] - view[0])) * 100;
    if (x < 0 || x > 100) return "";
    return `<i class="phead" data-ph="1" style="left:${pct(x)}"></i>`;
  }

  function updatePlayheadsOnly() {
    $("#clock").textContent = `${BPM} · ${barBeat(S.playhead)}`;
    document.querySelectorAll("[data-phwrap]").forEach(el => {
      const v0 = parseFloat(el.dataset.v0);
      const v1 = parseFloat(el.dataset.v1);
      const x = ((S.playhead - v0) / (v1 - v0)) * 100;
      let ph = el.querySelector(":scope > .phead");
      if (x < 0 || x > 100) { if (ph) ph.hidden = true; return; }
      if (!ph) { ph = document.createElement("i"); ph.className = "phead"; el.appendChild(ph); }
      ph.hidden = false;
      ph.style.left = pct(x);
    });
  }

  // ---- core clip edit operations (shared by Wheel & Slide) ----
  function splitAtPlayhead() {
    const laneClips = clipsOn(S.laneId);
    const chosen = clipById(S.clipId);
    const inside = c => S.playhead > c.at + MIN_BEATS && S.playhead < endOf(c) - MIN_BEATS;
    const target = (chosen && inside(chosen)) ? chosen : laneClips.find(inside);
    if (!target) { S.status = "Move playhead inside a clip to split."; render(); return; }
    const before = clone(S.doc);
    const c = clipById(target.id);
    const cut = r2(S.playhead - c.at);
    const rightLen = r2(c.len - cut);
    const leftDur = cut / BPS;
    const rightDur = rightLen / BPS;
    const right = {
      ...clone(c),
      id: uid("c"),
      at: r2(S.playhead),
      len: rightLen,
      srcIn: c.rev ? c.srcIn : r2(c.srcIn + cut),
      fi: 0,
      fo: r2(Math.min(c.fo, rightDur)),
    };
    if (c.rev) c.srcIn = r2(c.srcIn + rightLen);
    c.len = cut;
    c.fi = r2(Math.min(c.fi, leftDur));
    c.fo = 0;
    S.doc.clips.push(right);
    S.clipId = right.id;
    commit(before, `Split ${c.name} at ${barBeat(S.playhead)}`, [
      { cmd: "lane.split", track: laneById(c.lane).name, clip: c.id, at_beat: r2(S.playhead) },
    ]);
  }

  function duplicateClip() {
    const c = clipById(S.clipId);
    if (!c) return;
    const before = clone(S.doc);
    const copy = { ...clone(c), id: uid("c"), at: clamp(r2(endOf(c)), 0, Math.max(0, TOTAL_BEATS - c.len)) };
    S.doc.clips.push(copy);
    S.clipId = copy.id;
    commit(before, `Duplicated ${c.name} → ${barBeat(copy.at)}`, [
      { cmd: "collage.duplicate", track: laneById(c.lane).name, clip: c.id, to_beat: copy.at },
    ]);
  }

  function moveClipToNewLane() {
    const c = clipById(S.clipId);
    if (!c) return;
    const before = clone(S.doc);
    const srcLane = laneById(c.lane);
    const nl = addLane(S.doc, nextLaneName(srcLane.name, S.doc), srcLane.color);
    const live = clipById(c.id);
    live.lane = nl.id;
    S.laneId = nl.id;
    commit(before, `Moved ${c.name} → new lane ${nl.name}`, [
      { cmd: "lane.create", name: nl.name },
      { cmd: "lane.move", clip: c.id, from: srcLane.name, to: nl.name, at_beat: c.at },
    ]);
  }

  function toggleMute() {
    const c = clipById(S.clipId);
    if (!c) return;
    const before = clone(S.doc);
    c.muted = !c.muted;
    commit(before, `${c.muted ? "Muted" : "Unmuted"} ${c.name}`, [
      { cmd: "lane.mute", clip: c.id, muted: c.muted },
    ]);
  }

  function toggleRev() {
    const c = clipById(S.clipId);
    if (!c) return;
    const before = clone(S.doc);
    c.rev = !c.rev;
    commit(before, `${c.rev ? "Reversed" : "Unreversed"} ${c.name}`, [
      { cmd: "collage.edit", clip: c.id, reversed: c.rev },
    ]);
  }

  function deleteClip() {
    const c = clipById(S.clipId);
    if (!c) return;
    const before = clone(S.doc);
    const name = c.name;
    const laneName = laneById(c.lane).name;
    S.doc.clips = S.doc.clips.filter(x => x.id !== c.id);
    S.clipId = (clipsOn(S.laneId)[0] || null)?.id || null;
    commit(before, `Deleted ${name} from ${laneName}`, [
      { cmd: "lane.delete", track: laneName, clip: c.id },
    ]);
  }

  function cycleClip(dir) {
    const list = clipsOn(S.laneId);
    if (!list.length) return;
    const idx = list.findIndex(c => c.id === S.clipId);
    const next = list[(idx + dir + list.length) % list.length];
    S.clipId = next.id;
    // keep view framed around selection in Wheel mode
    const [v0, v1] = S.view;
    if (next.at < v0 || endOf(next) > v1) setView("view", next.at - 4, v1 - v0);
    S.status = `Selected ${next.name} (${barBeat(next.at)}–${barBeat(endOf(next))})`;
    render();
  }

  function cycleSnap() {
    const i = SNAPS.findIndex(s => s.v === S.snap);
    S.snap = SNAPS[(i + 1) % SNAPS.length].v;
    S.status = `Snap: ${snapLabel(S.snap)}`;
    render();
  }

  function zoomView(key, factor) {
    const [v0, v1] = S[key];
    const w = v1 - v0;
    const c = clipById(S.clipId);
    const anchor = c ? c.at + c.len * 0.5 : S.playhead;
    const nw = clamp(w * factor, 8, TOTAL_BEATS);
    setView(key, anchor - (anchor - v0) * (nw / w), nw);
    render();
  }

  function canSplit() {
    const chosen = clipById(S.clipId);
    const inside = c => S.playhead > c.at + MIN_BEATS && S.playhead < endOf(c) - MIN_BEATS;
    return (chosen && inside(chosen)) || clipsOn(S.laneId).some(inside);
  }

  // ---- span slicing helper for Chain mode & Slide range ----
  function sliceSpan(doc, laneId, a, b, removeFromSource) {
    const extracted = [];
    const kept = [];
    for (const c of doc.clips) {
      if (c.lane !== laneId) { kept.push(c); continue; }
      const cs = c.at;
      const ce = endOf(c);
      if (ce <= a + 1e-4 || cs >= b - 1e-4) { kept.push(c); continue; }
      const os = Math.max(cs, a);
      const oe = Math.min(ce, b);
      const oLen = r2(oe - os);
      if (oLen >= MIN_BEATS) {
        const leftTrim = os - cs;
        const rightTrim = ce - oe;
        extracted.push({
          ...clone(c),
          id: uid("c"),
          at: r2(os - a), // offset relative to span start
          len: oLen,
          srcIn: r2(c.srcIn + (c.rev ? rightTrim : leftTrim)),
          fi: leftTrim > 1e-4 ? 0 : r2(Math.min(c.fi, oLen / BPS)),
          fo: rightTrim > 1e-4 ? 0 : r2(Math.min(c.fo, oLen / BPS)),
        });
      }
      if (!removeFromSource) { kept.push(c); continue; }
      if (os - cs >= MIN_BEATS) {
        const lLen = r2(os - cs);
        kept.push({
          ...clone(c),
          id: uid("c"),
          at: r2(cs),
          len: lLen,
          srcIn: r2(c.srcIn + (c.rev ? (ce - os) : 0)),
          fi: r2(Math.min(c.fi, lLen / BPS)),
          fo: 0,
        });
      }
      if (ce - oe >= MIN_BEATS) {
        const rLen = r2(ce - oe);
        kept.push({
          ...clone(c),
          id: uid("c"),
          at: r2(oe),
          len: rLen,
          srcIn: r2(c.srcIn + (c.rev ? 0 : (oe - cs))),
          fi: 0,
          fo: r2(Math.min(c.fo, rLen / BPS)),
        });
      }
    }
    doc.clips = kept;
    return extracted;
  }

  // ================================================================
  // MODE 1: WHEEL
  // ================================================================
  function wheelReadout() {
    const c = clipById(S.clipId);
    if (S.wParam === "head") return `Bar ${barBeat(S.playhead)}`;
    if (!c) return "No clip";
    if (S.wParam === "pos") return `${barBeat(c.at)} → ${barBeat(endOf(c))}`;
    if (S.wParam === "in") return `In ${barBeat(c.at)} (${r2(c.len / 4)}b)`;
    if (S.wParam === "out") return `Out ${barBeat(endOf(c))} (${r2(c.len / 4)}b)`;
    if (S.wParam === "gain") return dbText(c.gain);
    return `${S.wFadeSide === "fi" ? "Fade in" : "Fade out"} ${c[S.wFadeSide].toFixed(2)} s`;
  }

  function gearForOffset(dy) {
    if (dy < -44) return "fine";
    if (dy < -16) return "tight";
    if (dy > 28) return "fast";
    return S.wBaseGear;
  }

  const GEAR_CFG = {
    fine: { label: "FINE", mult: 0.16, beatStep: 0.0625, dbStep: 0.1, fadeStep: 0.01 },
    tight: { label: "1/16", mult: 0.45, beatStep: 0.25, dbStep: 0.2, fadeStep: 0.02 },
    snap: { label: "SNAP", mult: 1.0, beatStep: null, dbStep: 0.5, fadeStep: 0.05 },
    fast: { label: "FAST", mult: 2.35, beatStep: 4, dbStep: 1.5, fadeStep: 0.15 },
  };

  function renderWheel() {
    const root = $("#v-wheel");
    const lane = laneById(S.laneId);
    const list = clipsOn(S.laneId);
    const xf = computeOverlaps(list);
    const [v0, v1] = S.view;
    const wx = (v0 / TOTAL_BEATS) * 100;
    const ww = ((v1 - v0) / TOTAL_BEATS) * 100;

    const mini = S.doc.lanes.map(l => {
      const blks = clipsOn(l.id).map(c =>
        `<span class="w-mblk ${c.muted ? "muted" : ""}" style="--c:${l.color};left:${pct(c.at / TOTAL_BEATS * 100)};width:${pct(c.len / TOTAL_BEATS * 100)}"></span>`
      ).join("");
      return `<div class="w-mrow ${l.id === S.laneId ? "on" : ""}" data-wlane="${esc(l.id)}">`
        + `<span class="w-mlbl"><i class="dot" style="background:${l.color}"></i>${esc(l.name)}</span>`
        + `<div class="w-mtrk">${blks}<span class="w-mwin" style="left:${pct(wx)};width:${pct(ww)}"></span></div>`
        + `</div>`;
    }).join("");

    const clipsHtml = list.map((c, idx) => {
      const a = ((c.at - v0) / (v1 - v0)) * 100;
      const w = (c.len / (v1 - v0)) * 100;
      if (a + w < -2 || a > 102) return "";
      const sel = c.id === S.clipId;
      const edgeHi = sel && S.wParam === "in" ? '<i class="edge-hi l"></i>'
        : sel && S.wParam === "out" ? '<i class="edge-hi r"></i>' : "";
      return `<div class="clip ${sel ? "sel" : ""} ${c.muted ? "muted" : ""} ${w < 9 ? "tiny" : ""}" data-wclip="${esc(c.id)}" style="--c:${lane.color};left:${pct(a)};width:${pct(w)};z-index:${sel ? 30 : idx + 2}">`
        + `<span class="ct">${esc(c.name)}</span>`
        + clipSvg(c, Math.max(18, w * 1.4), xf.get(c.id), true)
        + edgeHi
        + `<small class="cdb">${dbText(c.gain)}</small>`
        + (c.rev ? `<small class="crev">REV</small>` : "")
        + `</div>`;
    }).join("");

    const selClip = clipById(S.clipId);
    const params = [
      ["pos", "Pos"],
      ["in", "In"],
      ["out", "Out"],
      ["gain", "Gain"],
      ["fade", "Fade"],
      ["head", "Head"],
    ].map(([id, lbl]) => `<button type="button" class="${S.wParam === id ? "on" : ""}" data-wparam="${id}">${lbl}</button>`).join("");

    const gKey = S.wActiveGear || S.wBaseGear;
    const gears = ["fine", "tight", "snap", "fast"].map(g =>
      `<button type="button" class="w-gear ${gKey === g ? "on" : ""}" data-wgear="${g}">${g === "snap" ? snapLabel(S.snap) : GEAR_CFG[g].label}</button>`
    ).join("");

    const fadeSub = S.wParam === "fade"
      ? `<span class="w-subtog"><button type="button" class="${S.wFadeSide === "fi" ? "on" : ""}" data-wfside="fi">In</button><button type="button" class="${S.wFadeSide === "fo" ? "on" : ""}" data-wfside="fo">Out</button></span>`
      : "";

    const laneIdx = S.doc.lanes.findIndex(l => l.id === S.laneId);

    root.innerHTML =
      `<div class="card w-mini" aria-label="Lane overview">${mini}</div>`
      + `<div class="card w-focus">`
        + `<div class="w-fbar">`
          + `<b><i class="dot" style="background:${lane.color}"></i>${esc(lane.name)}</b>`
          + `<span style="color:var(--mute)">${selClip ? esc(selClip.name) : `${list.length} clips`}</span>`
          + `<span class="w-read" id="w-read">${wheelReadout()}</span>`
        + `</div>`
        + `<div class="ruler" id="w-ruler">${renderRulerHtml(S.view)}</div>`
        + `<div class="w-plot" id="w-plot" data-phwrap="1" data-v0="${v0}" data-v1="${v1}">`
          + renderGridHtml(S.view, (v1 - v0) <= 48)
          + clipsHtml
          + (list.length ? "" : '<div class="w-empty">Empty lane — roll drum or send a clip here</div>')
          + pheadHtml(S.view)
          + `<div class="w-badge ${S.wDragging || S.wDrumDrag ? "show" : ""}" id="w-badge">${esc(S.wBadge || wheelReadout())}</div>`
        + `</div>`
      + `</div>`
      + `<div class="card w-deck">`
        + `<div class="w-params">${params}</div>`
        + `<div class="w-gearbar"><div class="w-gears">${gears}</div>${fadeSub}<span class="w-val" id="w-val">${wheelReadout()}</span></div>`
        + `<div class="w-wheels">`
          + `<div class="jog ${S.wDragging ? "active" : ""} ${S.wTick ? "tick" : ""}" id="w-jog" style="--wx:${S.wPhaseX.toFixed(1)}px" role="slider" aria-label="Encoder wheel">`
            + `<div class="jog-hint"><span>▲ finer gear</span><span class="jog-gear-cue" id="w-gcue">${S.wParam.toUpperCase()} · ${gKey === "snap" ? snapLabel(S.snap) : GEAR_CFG[gKey].label}</span><span>▼ faster · ◀ scrub ▶</span></div>`
          + `</div>`
          + `<div class="ldrum ${S.wDrumDrag ? "active" : ""}" id="w-drum" style="--ly:${S.wPhaseY.toFixed(1)}px" aria-label="Lane selector wheel">`
            + `<small>Lane ${laneIdx + 1}/${S.doc.lanes.length}</small>`
            + `<b>${esc(lane.name)}</b>`
            + `<em>⇅ roll</em>`
          + `</div>`
        + `</div>`
        + `<div class="w-acts">`
          + `<button type="button" class="sk" data-wa="prev" ${list.length < 2 ? "disabled" : ""}>◀ Clip</button>`
          + `<button type="button" class="sk" data-wa="next" ${list.length < 2 ? "disabled" : ""}>Clip ▶</button>`
          + `<button type="button" class="sk ${canSplit() ? "on" : ""}" data-wa="split" ${canSplit() ? "" : "disabled"}>Split</button>`
          + `<button type="button" class="sk dash" data-wa="newlane" ${selClip ? "" : "disabled"}>→ New</button>`
          + `<button type="button" class="sk" data-wa="dup" ${selClip ? "" : "disabled"}>Dup</button>`
          + `<button type="button" class="sk mono" data-wa="snap">${snapLabel(S.snap)}</button>`
        + `</div>`
        + `<div class="w-utils">`
          + `<button type="button" class="sk mono" data-wa="zout">Zoom −</button>`
          + `<button type="button" class="sk mono" data-wa="zin">Zoom +</button>`
          + `<button type="button" class="sk" data-wa="loopclip" ${selClip ? "" : "disabled"}>Loop clip</button>`
          + `<button type="button" class="sk ${selClip && selClip.rev ? "on" : ""}" data-wa="rev" ${selClip ? "" : "disabled"}>Rev</button>`
          + `<button type="button" class="sk ${selClip && selClip.muted ? "on" : ""}" data-wa="mute" ${selClip ? "" : "disabled"}>Mute</button>`
          + `<button type="button" class="sk bad" data-wa="del" ${selClip ? "" : "disabled"}>Del</button>`
        + `</div>`
      + `</div>`;
  }

  function bindWheelEvents() {
    const root = $("#v-wheel");
    root.addEventListener("click", e => {
      const ml = e.target.closest("[data-wlane]");
      if (ml) {
        S.laneId = ml.dataset.wlane;
        const first = clipsOn(S.laneId)[0] || null;
        S.clipId = first ? first.id : null;
        S.status = `Focused ${laneById(S.laneId).name}`;
        render(); return;
      }
      const cl = e.target.closest("[data-wclip]");
      if (cl) {
        S.clipId = cl.dataset.wclip;
        const c = clipById(S.clipId);
        if (c) S.status = `Selected ${c.name} (${barBeat(c.at)}–${barBeat(endOf(c))})`;
        render(); return;
      }
      const p = e.target.closest("[data-wparam]");
      if (p) { S.wParam = p.dataset.wparam; render(); return; }
      const g = e.target.closest("[data-wgear]");
      if (g) { S.wBaseGear = g.dataset.wgear; render(); return; }
      const fs = e.target.closest("[data-wfside]");
      if (fs) { S.wFadeSide = fs.dataset.wfside; render(); return; }
      const a = e.target.closest("[data-wa]");
      if (a) {
        const k = a.dataset.wa;
        if (k === "prev") cycleClip(-1);
        else if (k === "next") cycleClip(1);
        else if (k === "split") splitAtPlayhead();
        else if (k === "newlane") moveClipToNewLane();
        else if (k === "dup") duplicateClip();
        else if (k === "snap") cycleSnap();
        else if (k === "zout") zoomView("view", 1.7);
        else if (k === "zin") zoomView("view", 0.58);
        else if (k === "rev") toggleRev();
        else if (k === "mute") toggleMute();
        else if (k === "del") deleteClip();
        else if (k === "loopclip") {
          const c = clipById(S.clipId);
          if (c) { S.loop = [c.at, endOf(c)]; S.loopOn = true; S.playhead = c.at; S.status = `Loop set to ${c.name} (${barBeat(c.at)}–${barBeat(endOf(c))})`; render(); }
        }
        return;
      }
      const ruler = e.target.closest("#w-ruler");
      if (ruler) {
        const box = ruler.getBoundingClientRect();
        const raw = S.view[0] + ((e.clientX - box.left) / box.width) * (S.view[1] - S.view[0]);
        S.playhead = snapBeat(raw, S.snap || 0.25, null, null, 0, false).v;
        render();
      }
    });

    // Horizontal encoder jog with vertical gear shift
    let jDrag = null;
    root.addEventListener("pointerdown", e => {
      const jog = e.target.closest("#w-jog");
      if (jog) {
        const c = clipById(S.clipId);
        if (S.wParam !== "head" && !c) return;
        try { root.setPointerCapture(e.pointerId); } catch (_) {}
        jDrag = {
          el: jog, x0: e.clientX, y0: e.clientY, lx: e.clientX,
          acc: 0,
          before: clone(S.doc),
          was: c ? clone(c) : null,
          wasHead: S.playhead,
          lastVal: wheelReadout(),
          changed: false,
        };
        S.wDragging = true;
        S.wActiveGear = S.wBaseGear;
        S.wBadge = wheelReadout();
        render();
        e.preventDefault();
        return;
      }
      const drum = e.target.closest("#w-drum");
      if (drum) {
        try { root.setPointerCapture(e.pointerId); } catch (_) {}
        jDrag = {
          kind: "drum", el: drum, ly: e.clientY, acc: 0,
          startIdx: S.doc.lanes.findIndex(l => l.id === S.laneId),
        };
        S.wDrumDrag = true;
        S.wBadge = laneById(S.laneId).name;
        render();
        e.preventDefault();
      }
    });

    root.addEventListener("pointermove", e => {
      if (!jDrag) return;
      if (jDrag.kind === "drum") {
        const dy = e.clientY - jDrag.ly;
        jDrag.ly = e.clientY;
        jDrag.acc += dy;
        S.wPhaseY += dy;
        const stepPx = 28;
        if (Math.abs(jDrag.acc) >= stepPx) {
          const dir = jDrag.acc > 0 ? 1 : -1;
          jDrag.acc -= dir * stepPx;
          const cur = S.doc.lanes.findIndex(l => l.id === S.laneId);
          const next = clamp(cur + dir, 0, S.doc.lanes.length - 1);
          if (next !== cur) {
            S.laneId = S.doc.lanes[next].id;
            S.clipId = (clipsOn(S.laneId)[0] || null)?.id || null;
            S.wBadge = `${S.doc.lanes[next].name} (${next + 1}/${S.doc.lanes.length})`;
            haptic(5);
            render();
          }
        } else {
          const el = $("#w-drum");
          if (el) el.style.setProperty("--ly", `${S.wPhaseY.toFixed(1)}px`);
        }
        return;
      }
      const dx = e.clientX - jDrag.lx;
      jDrag.lx = e.clientX;
      const gear = gearForOffset(e.clientY - jDrag.y0);
      const cfg = GEAR_CFG[gear];
      S.wActiveGear = gear;
      S.wPhaseX += dx;
      jDrag.acc += dx * cfg.mult;

      const c = clipById(S.clipId);
      const bStep = cfg.beatStep === null ? (S.snap || 0.0625) : cfg.beatStep;
      if (S.wParam === "head") {
        const raw = jDrag.wasHead + (jDrag.acc / 18);
        S.playhead = clamp(r2(Math.round(raw / bStep) * bStep), 0, TOTAL_BEATS);
      } else if (c && jDrag.was) {
        if (S.wParam === "pos") {
          const raw = jDrag.was.at + (jDrag.acc / 16);
          const nv = clamp(r2(Math.round(raw / bStep) * bStep), 0, TOTAL_BEATS - c.len);
          if (nv !== c.at) { c.at = nv; jDrag.changed = true; }
        } else if (S.wParam === "in") {
          const fixedEnd = jDrag.was.at + jDrag.was.len;
          const raw = jDrag.was.at + (jDrag.acc / 16);
          const nv = clamp(r2(Math.round(raw / bStep) * bStep), 0, fixedEnd - MIN_BEATS);
          const delta = nv - jDrag.was.at;
          if (nv !== c.at) {
            c.at = nv;
            c.len = r2(fixedEnd - nv);
            c.srcIn = r2(jDrag.was.srcIn + (c.rev ? 0 : delta));
            c.fi = r2(Math.min(c.fi, c.len / BPS));
            c.fo = r2(Math.min(c.fo, c.len / BPS - c.fi));
            jDrag.changed = true;
          }
        } else if (S.wParam === "out") {
          const rawLen = jDrag.was.len + (jDrag.acc / 16);
          const nLen = clamp(r2(Math.round(rawLen / bStep) * bStep), MIN_BEATS, TOTAL_BEATS - jDrag.was.at);
          if (nLen !== c.len) {
            const delta = nLen - jDrag.was.len;
            c.len = nLen;
            if (c.rev) c.srcIn = r2(jDrag.was.srcIn - delta);
            c.fi = r2(Math.min(c.fi, c.len / BPS));
            c.fo = r2(Math.min(c.fo, c.len / BPS - c.fi));
            jDrag.changed = true;
          }
        } else if (S.wParam === "gain") {
          let db = clamp(jDrag.was.gain + (jDrag.acc / 14), DB_MIN, DB_MAX);
          db = r1(Math.round(db / cfg.dbStep) * cfg.dbStep);
          if (Math.abs(db) < 0.45 && gear !== "fine") db = 0; // unity detent
          if (db !== c.gain) { c.gain = db; jDrag.changed = true; }
        } else if (S.wParam === "fade") {
          const maxS = c.len / BPS - c[S.wFadeSide === "fi" ? "fo" : "fi"];
          let v = clamp(jDrag.was[S.wFadeSide] + (jDrag.acc / 140), 0, Math.max(0, maxS));
          v = r2(Math.round(v / cfg.fadeStep) * cfg.fadeStep);
          if (v !== c[S.wFadeSide]) { c[S.wFadeSide] = v; jDrag.changed = true; }
        }
      }
      const nowTxt = wheelReadout();
      S.wBadge = `${nowTxt}  ·  ${gear === "snap" ? snapLabel(S.snap) : cfg.label}`;
      if (nowTxt !== jDrag.lastVal) {
        jDrag.lastVal = nowTxt;
        S.wTick = true;
        haptic(3);
        clearTimeout(bindWheelEvents._t);
        bindWheelEvents._t = setTimeout(() => { S.wTick = false; const j = $("#w-jog"); if (j) j.classList.remove("tick"); }, 70);
      }
      render();
    });

    const endJog = () => {
      if (!jDrag) return;
      const d = jDrag;
      jDrag = null;
      S.wDragging = false;
      S.wDrumDrag = false;
      S.wActiveGear = null;
      if (d.kind === "drum") { S.status = `Focused ${laneById(S.laneId).name}`; render(); return; }
      const c = clipById(S.clipId);
      if (d.changed && c) {
        const laneName = laneById(c.lane).name;
        const map = {
          pos: [`Moved ${c.name} → ${barBeat(c.at)}`, { cmd: "lane.move", track: laneName, clip: c.id, at_beat: c.at }],
          in: [`Trimmed ${c.name} start → ${barBeat(c.at)}`, { cmd: "lane.trim", track: laneName, clip: c.id, in_beat: c.at, len_beats: c.len }],
          out: [`Trimmed ${c.name} end → ${barBeat(endOf(c))}`, { cmd: "lane.trim", track: laneName, clip: c.id, out_beat: endOf(c), len_beats: c.len }],
          gain: [`${c.name} gain → ${dbText(c.gain)}`, { cmd: "lane.gain", track: laneName, clip: c.id, gain_db: c.gain }],
          fade: [`${c.name} ${S.wFadeSide === "fi" ? "fade in" : "fade out"} → ${c[S.wFadeSide].toFixed(2)} s`, { cmd: "lane.fade", track: laneName, clip: c.id, fade_in: c.fi, fade_out: c.fo }],
        };
        const [msg, op] = map[S.wParam];
        commit(d.before, msg, [op]);
      } else {
        render();
      }
    };
    root.addEventListener("pointerup", endJog);
    root.addEventListener("pointercancel", endJog);
  }

  // ================================================================
  // MODE 2: SLIDE (tap-to-arm accordion lanes + lower relative pad)
  // ================================================================
  const PAD_HINTS = {
    move: "◀ slide beat ▶  ·  ▲ switch lane ▼  (bottom = new lane)",
    trim: "left side = trim In   |   right side = trim Out",
    env: "▲ gain ▼ (0 dB detent)  ·  ◀ fade in | fade out ▶",
    range: "drag across pad to sweep a bar loop / cut span",
  };

  function renderSlide() {
    const root = $("#v-slide");
    const [v0, v1] = S.sView;
    const sel = clipById(S.clipId);
    const dragging = S.sDrag;

    const rangeHtml = S.sRange
      ? `<div class="s-range" style="left:${pct((S.sRange[0] - v0) / (v1 - v0) * 100)};width:${pct((S.sRange[1] - S.sRange[0]) / (v1 - v0) * 100)}"></div>`
      : "";

    const rows = S.doc.lanes.map(l => {
      const focus = l.id === S.laneId;
      const list = clipsOn(l.id);
      const xf = computeOverlaps(list);
      const isDrop = dragging && dragging.targetLane === l.id && dragging.kind === "move";
      const clipsHtml = list.map((c, idx) => {
        const a = ((c.at - v0) / (v1 - v0)) * 100;
        const w = (c.len / (v1 - v0)) * 100;
        if (a + w < -2 || a > 102) return "";
        const isSel = c.id === S.clipId;
        const paddles = isSel && focus
          ? `<b class="paddle l" data-spadle="in" aria-label="Trim start"></b><b class="paddle r" data-spadle="out" aria-label="Trim end"></b>`
          : "";
        return `<div class="clip compact ${isSel ? "sel" : ""} ${c.muted ? "muted" : ""} ${w < 10 ? "tiny" : ""}" data-sclip="${esc(c.id)}" style="--c:${l.color};left:${pct(a)};width:${pct(w)};z-index:${isSel ? 30 : idx + 2}">`
          + `<span class="ct">${esc(c.name)}</span>`
          + clipSvg(c, Math.max(14, w * 1.1), xf.get(c.id), focus)
          + (focus && isSel ? `<small class="cdb">${dbText(c.gain)}</small>` : "")
          + paddles
          + `</div>`;
      }).join("");

      return `<div class="s-row ${focus ? "focus" : ""} ${isDrop ? "drop" : ""}" data-slane="${esc(l.id)}">`
        + `<span class="s-lbl" data-slbl="${esc(l.id)}"><i class="dot" style="background:${l.color}"></i>${esc(l.name)}</span>`
        + `<div class="s-trk" data-phwrap="1" data-v0="${v0}" data-v1="${v1}">`
          + renderGridHtml(S.sView, (v1 - v0) <= 32, S.sSnapX)
          + rangeHtml
          + clipsHtml
          + pheadHtml(S.sView)
        + `</div>`
        + `</div>`;
    }).join("");

    const pmodes = [
      ["move", "Move+Lane"],
      ["trim", "Trim I/O"],
      ["env", "Gain+Fade"],
      ["range", "Loop Span"],
    ].map(([id, lbl]) => `<button type="button" class="${S.sPadMode === id ? "on" : ""}" data-spmode="${id}">${lbl}</button>`).join("");

    const rangeBar = S.sRange
      ? `<button type="button" class="sk on" data-sa="rcut">Extract → New</button>`
        + `<button type="button" class="sk pin" data-sa="rloop">Set Loop</button>`
        + `<button type="button" class="sk" data-sa="rclear">Clear</button>`
      : `<button type="button" class="sk ${canSplit() ? "on" : ""}" data-sa="split" ${canSplit() ? "" : "disabled"}>Split</button>`
        + `<button type="button" class="sk" data-sa="dup" ${sel ? "" : "disabled"}>Dup</button>`
        + `<button type="button" class="sk dash" data-sa="newlane" ${sel ? "" : "disabled"}>→ New</button>`
        + `<button type="button" class="sk bad" data-sa="del" ${sel ? "" : "disabled"}>Del</button>`;

    const puckStyle = dragging && dragging.px != null ? `left:${dragging.px}px;top:${dragging.py}px` : "left:50%;top:50%";
    const loupe = S.sLoupe
      ? `<div class="s-loupe" style="left:${clamp(S.sLoupe.x, 72, 310)}px;top:${Math.max(30, S.sLoupe.y)}px">${esc(S.sLoupe.text)}</div>`
      : `<div class="s-loupe" hidden></div>`;

    root.innerHTML =
      `<div class="s-bar">`
        + `<button type="button" class="sk mono" data-sa="snap">${snapLabel(S.snap)}</button>`
        + `<button type="button" class="sk mono" data-sa="zout">−</button>`
        + `<button type="button" class="sk mono" data-sa="zin">+</button>`
        + `<span class="sp"></span>`
        + rangeBar
      + `</div>`
      + `<div class="card s-tl" id="s-tl">`
        + `<div class="s-head"><span class="s-corner"><span>Bars</span></span><div class="ruler" id="s-ruler">${renderRulerHtml(S.sView)}</div></div>`
        + `<div class="s-lanes" id="s-lanes">${rows}</div>`
        + `<div class="s-newdrop ${S.sNewHot ? "hot" : ""}" id="s-newdrop">+ drag clip or slide down here for new lane</div>`
        + loupe
      + `</div>`
      + `<div class="card s-padwrap">`
        + `<div class="s-pmodes">${pmodes}<button type="button" class="fine ${S.sFine ? "on" : ""}" data-sfine="1" aria-pressed="${S.sFine}">1:4</button></div>`
        + `<div class="s-pad ${dragging && dragging.fromPad ? "active" : ""}" id="s-pad">`
          + (S.sPadMode === "trim" || S.sPadMode === "env" ? '<i class="s-pad-split"></i>' : "")
          + `<span class="s-pad-lbl">${esc(dragging && dragging.hint ? dragging.hint : PAD_HINTS[S.sPadMode])}</span>`
          + `<span class="s-puck" style="${puckStyle}"></span>`
        + `</div>`
        + `<div class="s-meta">`
          + (S.sRange
              ? `<b>Span ${barBeat(S.sRange[0])} → ${barBeat(S.sRange[1])} (${r2((S.sRange[1] - S.sRange[0]) / 4)} bars) on ${esc(laneById(S.laneId).name)}</b><span>tap Extract → New</span>`
              : sel
                ? `<b>${esc(laneById(sel.lane).name)} · ${esc(sel.name)}</b><span>${barBeat(sel.at)}–${barBeat(endOf(sel))} · ${dbText(sel.gain)}</span>`
                : `<b>No clip selected</b><span>tap any region</span>`)
        + `</div>`
      + `</div>`;
  }

  function bindSlideEvents() {
    const root = $("#v-slide");
    root.addEventListener("click", e => {
      const pm = e.target.closest("[data-spmode]");
      if (pm) { S.sPadMode = pm.dataset.spmode; if (S.sPadMode !== "range") S.sRange = null; render(); return; }
      if (e.target.closest("[data-sfine]")) { S.sFine = !S.sFine; render(); return; }
      const lb = e.target.closest("[data-slbl]");
      if (lb) { S.laneId = lb.dataset.slbl; render(); return; }
      const a = e.target.closest("[data-sa]");
      if (a) {
        const k = a.dataset.sa;
        if (k === "snap") cycleSnap();
        else if (k === "zout") zoomView("sView", 1.7);
        else if (k === "zin") zoomView("sView", 0.58);
        else if (k === "split") splitAtPlayhead();
        else if (k === "dup") duplicateClip();
        else if (k === "newlane") moveClipToNewLane();
        else if (k === "del") deleteClip();
        else if (k === "rclear") { S.sRange = null; render(); }
        else if (k === "rloop" && S.sRange) {
          S.loop = [...S.sRange]; S.loopOn = true; S.playhead = S.sRange[0];
          S.status = `Loop set ${barBeat(S.sRange[0])}–${barBeat(S.sRange[1])}`;
          render();
        } else if (k === "rcut" && S.sRange) {
          const [ra, rb] = S.sRange;
          const before = clone(S.doc);
          const srcLane = laneById(S.laneId);
          const pieces = sliceSpan(S.doc, S.laneId, ra, rb, true);
          if (!pieces.length) { S.doc = before; S.status = `No audio on ${srcLane.name} inside ${barBeat(ra)}–${barBeat(rb)}.`; render(); return; }
          const nl = addLane(S.doc, nextLaneName(srcLane.name, S.doc), srcLane.color);
          for (const p of pieces) { p.lane = nl.id; p.at = r2(ra + p.at); S.doc.clips.push(p); }
          S.laneId = nl.id;
          S.clipId = pieces[0].id;
          S.sRange = null;
          S.sPadMode = "move";
          commit(before, `Extracted ${barBeat(ra)}–${barBeat(rb)} → ${nl.name}`, [
            { cmd: "lane.extract", from: srcLane.name, span_beats: [ra, rb], mode: "cut" },
            { cmd: "lane.create", name: nl.name },
          ]);
        }
        return;
      }
      const ruler = e.target.closest("#s-ruler");
      if (ruler) {
        const box = ruler.getBoundingClientRect();
        const raw = S.sView[0] + ((e.clientX - box.left) / box.width) * (S.sView[1] - S.sView[0]);
        S.playhead = snapBeat(raw, S.snap || 0.25, null, null, 0, false).v;
        render();
      }
    });

    const trkWidth = () => {
      const t = $("#s-lanes .s-trk");
      return t ? t.clientWidth : 280;
    };

    root.addEventListener("pointerdown", e => {
      // Lower relative slide pad
      const pad = e.target.closest("#s-pad");
      if (pad) {
        const box = pad.getBoundingClientRect();
        const relX = e.clientX - box.left;
        const relY = e.clientY - box.top;
        const rightHalf = relX >= box.width * 0.5;
        const c = clipById(S.clipId);
        if (S.sPadMode !== "range" && !c) { S.status = "Tap a clip above first."; render(); return; }
        try { root.setPointerCapture(e.pointerId); } catch (_) {}
        const anchor = snapBeat(S.sView[0] + (relX / box.width) * (S.sView[1] - S.sView[0]), S.snap || 1, null, null, 0, false).v;
        S.sDrag = {
          fromPad: true,
          kind: S.sPadMode,
          side: rightHalf ? "right" : "left",
          x0: e.clientX, y0: e.clientY,
          px: relX, py: relY,
          padW: box.width,
          before: clone(S.doc),
          was: c ? clone(c) : null,
          startLaneIdx: c ? S.doc.lanes.findIndex(l => l.id === c.lane) : 0,
          targetLane: c ? c.lane : S.laneId,
          anchor,
          changed: false,
          hint: "",
        };
        if (S.sPadMode === "range") S.sRange = [anchor, Math.min(TOTAL_BEATS, anchor + (S.snap || 4))];
        render();
        e.preventDefault();
        return;
      }

      // Direct timeline drag: trim paddle, clip body, or empty space pan
      const paddle = e.target.closest("[data-spadle]");
      const clipEl = e.target.closest("[data-sclip]");
      if (e.target.closest("[data-slbl]")) return;
      const lanesEl = e.target.closest("#s-lanes");
      if (!lanesEl) return;
      try { root.setPointerCapture(e.pointerId); } catch (_) {}

      if (paddle && clipById(S.clipId)) {
        const c = clipById(S.clipId);
        S.sDrag = {
          fromPad: false, kind: "trim", side: paddle.dataset.spadle === "in" ? "left" : "right",
          x0: e.clientX, y0: e.clientY, before: clone(S.doc), was: clone(c), moved: false, changed: false,
        };
        e.preventDefault(); return;
      }
      if (clipEl) {
        const id = clipEl.dataset.sclip;
        const already = id === S.clipId;
        const c = clipById(id);
        if (!c) return;
        S.clipId = id;
        S.laneId = c.lane;
        S.sDrag = {
          fromPad: false, kind: "move", already,
          x0: e.clientX, y0: e.clientY,
          before: clone(S.doc), was: clone(c),
          targetLane: c.lane, moved: false, changed: false,
        };
        if (!already) render();
        e.preventDefault(); return;
      }
      S.sDrag = {
        fromPad: false, kind: "pan",
        x0: e.clientX, y0: e.clientY,
        wasView: [...S.sView], moved: false,
      };
      e.preventDefault();
    });

    root.addEventListener("pointermove", e => {
      const d = S.sDrag;
      if (!d) return;
      const dx = e.clientX - d.x0;
      const dy = e.clientY - d.y0;
      if (!d.fromPad && !d.moved && Math.hypot(dx, dy) < 6) return;
      d.moved = true;

      const [v0, v1] = S.sView;
      const ppb = trkWidth() / (v1 - v0);
      const scale = d.fromPad && S.sFine ? 0.25 : 1;
      const step = S.sFine ? (S.snap ? S.snap / 4 : 0.0625) : S.snap;
      const c = clipById(S.clipId);
      const tlBox = $("#s-tl")?.getBoundingClientRect();

      if (d.fromPad) {
        const padBox = $("#s-pad")?.getBoundingClientRect();
        if (padBox) {
          d.px = clamp(e.clientX - padBox.left, 10, padBox.width - 10);
          d.py = clamp(e.clientY - padBox.top, 10, padBox.height - 10);
        }
      }

      if (d.kind === "pan") {
        setView("sView", d.wasView[0] - dx / ppb, v1 - v0);
        render(); return;
      }

      if (d.kind === "range") {
        const raw = d.anchor + (dx / (d.padW || 280)) * (v1 - v0) * scale;
        const snapped = snapBeat(raw, step || 1, null, null, 0, false).v;
        const a = Math.min(d.anchor, snapped);
        const b = Math.max(d.anchor, snapped);
        S.sRange = b - a >= MIN_BEATS ? [a, b] : [a, Math.min(TOTAL_BEATS, a + (step || 4))];
        d.hint = `Span ${barBeat(S.sRange[0])} → ${barBeat(S.sRange[1])} (${r2((S.sRange[1] - S.sRange[0]) / 4)} bars)`;
        render(); return;
      }

      if (!c || !d.was) return;

      if (d.kind === "move") {
        const rawAt = clamp(d.was.at + (dx * scale) / ppb, 0, TOTAL_BEATS - c.len);
        let newHot = false;
        let targetLane = c.lane;
        if (d.fromPad) {
          const hop = Math.round(dy / 28);
          const idx = d.startLaneIdx + hop;
          if (idx >= S.doc.lanes.length) { newHot = true; targetLane = S.doc.lanes[S.doc.lanes.length - 1].id; }
          else targetLane = S.doc.lanes[clamp(idx, 0, S.doc.lanes.length - 1)].id;
        } else {
          const nd = $("#s-newdrop")?.getBoundingClientRect();
          if (nd && e.clientY >= nd.top - 4) newHot = true;
          else {
            const rowEls = [...document.querySelectorAll("#s-lanes .s-row")];
            for (const row of rowEls) {
              const rb = row.getBoundingClientRect();
              if (e.clientY >= rb.top && e.clientY <= rb.bottom) { targetLane = row.dataset.slane; break; }
            }
          }
        }
        const snapped = snapBeat(rawAt, step, c.id, newHot ? null : targetLane, S.sFine ? 0 : ppb, !S.sFine);
        c.at = clamp(snapped.v, 0, TOTAL_BEATS - c.len);
        c.lane = targetLane;
        S.laneId = targetLane;
        d.targetLane = targetLane;
        S.sNewHot = newHot;
        S.sSnapX = snapped.guide;
        d.changed = c.at !== d.was.at || c.lane !== d.was.lane || newHot;
        const destTxt = newHot ? "+ NEW LANE" : laneById(targetLane).name;
        const lbl = `${barBeat(c.at)} · ${destTxt}${snapped.guide != null ? " ⟂" : ""}`;
        d.hint = lbl;
        if (!d.fromPad && tlBox) S.sLoupe = { x: e.clientX - tlBox.left, y: e.clientY - tlBox.top - 22, text: lbl };
      } else if (d.kind === "trim") {
        if (d.side === "left") {
          const fixedEnd = d.was.at + d.was.len;
          const raw = clamp(d.was.at + (dx * scale) / ppb, 0, fixedEnd - MIN_BEATS);
          const sn = snapBeat(raw, step || 0.25, c.id, c.lane, S.sFine ? 0 : ppb, !S.sFine);
          const nv = clamp(sn.v, 0, fixedEnd - MIN_BEATS);
          c.at = nv;
          c.len = r2(fixedEnd - nv);
          c.srcIn = r2(d.was.srcIn + (c.rev ? 0 : nv - d.was.at));
          S.sSnapX = sn.guide;
          d.changed = c.at !== d.was.at;
          d.hint = `In ${barBeat(c.at)} (${r2(c.len / 4)}b)`;
        } else {
          const rawEnd = clamp(d.was.at + d.was.len + (dx * scale) / ppb, d.was.at + MIN_BEATS, TOTAL_BEATS);
          const sn = snapBeat(rawEnd, step || 0.25, c.id, c.lane, S.sFine ? 0 : ppb, !S.sFine);
          const nLen = clamp(r2(sn.v - d.was.at), MIN_BEATS, TOTAL_BEATS - d.was.at);
          if (c.rev) c.srcIn = r2(d.was.srcIn - (nLen - d.was.len));
          c.len = nLen;
          S.sSnapX = sn.guide;
          d.changed = c.len !== d.was.len;
          d.hint = `Out ${barBeat(endOf(c))} (${r2(c.len / 4)}b)`;
        }
        c.fi = r2(Math.min(c.fi, c.len / BPS));
        c.fo = r2(Math.min(c.fo, c.len / BPS - c.fi));
        if (!d.fromPad && tlBox) S.sLoupe = { x: e.clientX - tlBox.left, y: e.clientY - tlBox.top - 22, text: d.hint };
      } else if (d.kind === "env") {
        let db = clamp(r1(d.was.gain - (dy * scale) / 4.2), DB_MIN, DB_MAX);
        if (Math.abs(db) < 0.7 && !S.sFine) db = 0;
        c.gain = db;
        const field = d.side === "left" ? "fi" : "fo";
        const other = d.side === "left" ? "fo" : "fi";
        const maxS = Math.max(0, c.len / BPS - c[other]);
        const dir = d.side === "left" ? 1 : -1;
        c[field] = clamp(r2(d.was[field] + (dx * dir * scale) / 140), 0, maxS);
        d.changed = c.gain !== d.was.gain || c[field] !== d.was[field];
        d.hint = `${dbText(c.gain)} · ${field === "fi" ? "Fade in" : "Fade out"} ${c[field].toFixed(2)} s`;
      }
      render();
    });

    const endSlide = e => {
      const d = S.sDrag;
      if (!d) return;
      const makeNew = S.sNewHot;
      S.sDrag = null;
      S.sSnapX = null;
      S.sLoupe = null;
      S.sNewHot = false;

      if (!d.fromPad && !d.moved) {
        if (d.kind === "pan") {
          const trk = $("#s-lanes .s-trk");
          if (trk) {
            const box = trk.getBoundingClientRect();
            if (e.clientX >= box.left) {
              const raw = S.sView[0] + ((e.clientX - box.left) / box.width) * (S.sView[1] - S.sView[0]);
              S.playhead = snapBeat(raw, S.snap || 0.25, null, null, 0, false).v;
            }
          }
        }
        render(); return;
      }

      const c = clipById(S.clipId);
      if (d.changed && c) {
        const ops = [];
        let msg = "";
        if (d.kind === "move") {
          if (makeNew) {
            const origLane = laneById(d.was.lane, d.before);
            const nl = addLane(S.doc, nextLaneName(origLane.name, S.doc), origLane.color);
            c.lane = nl.id;
            S.laneId = nl.id;
            ops.push({ cmd: "lane.create", name: nl.name });
          }
          const toName = laneById(c.lane).name;
          ops.push({ cmd: "lane.move", clip: c.id, to: toName, at_beat: c.at });
          msg = `${c.name} → ${toName} @ ${barBeat(c.at)}`;
        } else if (d.kind === "trim") {
          ops.push({ cmd: "lane.trim", track: laneById(c.lane).name, clip: c.id, at_beat: c.at, len_beats: c.len });
          msg = `Trimmed ${c.name} (${barBeat(c.at)}–${barBeat(endOf(c))})`;
        } else if (d.kind === "env") {
          ops.push({ cmd: "lane.gain", track: laneById(c.lane).name, clip: c.id, gain_db: c.gain, fade_in: c.fi, fade_out: c.fo });
          msg = `${c.name}: ${dbText(c.gain)}, fades ${c.fi.toFixed(2)}/${c.fo.toFixed(2)} s`;
        }
        commit(d.before, msg, ops);
      } else {
        render();
      }
    };
    root.addEventListener("pointerup", endSlide);
    root.addEventListener("pointercancel", endSlide);
  }

  // ================================================================
  // MODE 3: CHAIN (staged multi-step action sequences + ghost diff)
  // ================================================================
  function startFlow(kind) {
    const baseSpan = S.loopOn ? [...S.loop] : [16, 32];
    if (kind === "extract") {
      S.cFlow = {
        kind, step: 0,
        steps: ["Source", "Span", "Lane", "Place", "Apply"],
        srcLane: S.laneId,
        span: baseSpan,
        cut: true,
        dest: "__new__",
        destAt: clamp(baseSpan[0] + 16, 0, TOTAL_BEATS - (baseSpan[1] - baseSpan[0])),
      };
    } else if (kind === "stamp") {
      const len = clamp(baseSpan[1] - baseSpan[0], 4, 32);
      const start = baseSpan[0];
      const nextSlot = start + len;
      S.cFlow = {
        kind, step: 0,
        steps: ["Source", "Span", "Lane", "Slots", "Apply"],
        srcLane: S.laneId,
        span: [start, start + len],
        dest: "__new__",
        slots: nextSlot + len <= TOTAL_BEATS ? [nextSlot, ...(nextSlot + len * 2 <= TOTAL_BEATS ? [nextSlot + len * 2] : [])] : [],
      };
    } else if (kind === "break") {
      S.cFlow = {
        kind, step: 0,
        steps: ["Span", "Lanes", "Style", "Apply"],
        span: [16, 32],
        lanes: S.doc.lanes.slice(0, 2).map(l => l.id),
        style: "cut", // cut | mute | split
      };
    } else {
      // Custom composable pipeline
      S.cFlow = {
        kind: "custom",
        activeIdx: 0,
        srcLane: S.laneId,
        span: baseSpan,
        ops: [
          { type: "mode", cut: true },
          { type: "lane", dest: "__new__" },
          { type: "shift", bars: 4 },
        ],
      };
    }
    S.status = `Staging ${kind} sequence — nothing changed until Apply.`;
    render();
  }

  // Pure preview simulation of any active Chain flow: returns { ghosts, cuts, newLaneName, ops, summary, applyDoc }
  function evaluateFlow(f) {
    const out = clone(S.doc);
    const ghosts = []; // { laneId, at, len, label }
    const cuts = [];   // { laneId, a, b, style }
    const arcs = [];   // { fromLane, fromBeat, toLane, toBeat }
    const ops = [];
    let newLane = null;
    let summary = "";

    const ensureNew = (baseLane) => {
      if (!newLane) newLane = addLane(out, nextLaneName(baseLane.name, out), baseLane.color);
      return newLane;
    };

    if (f.kind === "extract") {
      const src = laneById(f.srcLane, out);
      const [a, b] = f.span;
      const pieces = sliceSpan(out, src.id, a, b, f.cut);
      const dest = f.dest === "__new__" ? ensureNew(src) : laneById(f.dest, out);
      if (f.cut) cuts.push({ laneId: src.id, a, b, style: "cut" });
      for (const p of pieces) {
        const placed = { ...p, lane: dest.id, at: clamp(r2(f.destAt + p.at), 0, Math.max(0, TOTAL_BEATS - p.len)) };
        out.clips.push(placed);
        ghosts.push({ laneId: dest.id, at: placed.at, len: placed.len, label: placed.name });
      }
      if (!pieces.length) ghosts.push({ laneId: dest.id, at: f.destAt, len: b - a, label: "(empty span)" });
      arcs.push({ fromLane: src.id, fromBeat: (a + b) / 2, toLane: dest.id, toBeat: f.destAt + (b - a) / 2 });
      ops.push({ cmd: "lane.extract", from: src.name, span_beats: [a, b], mode: f.cut ? "cut" : "copy" });
      if (f.dest === "__new__") ops.push({ cmd: "lane.create", name: dest.name });
      ops.push({ cmd: "lane.move", to: dest.name, at_beat: f.destAt, clips: pieces.length });
      summary = `${f.cut ? "Cut" : "Copy"} ${src.name} ${barBeat(a)}–${barBeat(b)} → ${dest.name} @ ${barBeat(f.destAt)}`;
    } else if (f.kind === "stamp") {
      const src = laneById(f.srcLane, out);
      const [a, b] = f.span;
      const basePieces = sliceSpan(clone(S.doc), src.id, a, b, false);
      const dest = f.dest === "__new__" ? ensureNew(src) : laneById(f.dest, out);
      if (f.dest === "__new__") ops.push({ cmd: "lane.create", name: dest.name });
      for (const slot of f.slots) {
        for (const p of basePieces) {
          const placed = { ...clone(p), id: uid("c"), lane: dest.id, at: r2(slot + p.at) };
          out.clips.push(placed);
          ghosts.push({ laneId: dest.id, at: placed.at, len: placed.len, label: placed.name });
        }
        arcs.push({ fromLane: src.id, fromBeat: (a + b) / 2, toLane: dest.id, toBeat: slot + (b - a) / 2 });
      }
      ops.push({ cmd: "lane.stamp", from: src.name, span_beats: [a, b], to: dest.name, targets: f.slots });
      summary = `Stamped ${src.name} (${r2((b - a) / 4)}b) ×${f.slots.length} → ${dest.name}`;
    } else if (f.kind === "break") {
      const [a, b] = f.span;
      const names = [];
      for (const lid of f.lanes) {
        const l = laneById(lid, out);
        if (!l) continue;
        names.push(l.name);
        cuts.push({ laneId: l.id, a, b, style: f.style });
        if (f.style === "cut") sliceSpan(out, l.id, a, b, true);
        else {
          const mid = sliceSpan(out, l.id, a, b, true);
          for (const p of mid) {
            p.at = r2(a + p.at);
            if (f.style === "mute") p.muted = true;
            out.clips.push(p);
          }
        }
      }
      ops.push({ cmd: `lane.${f.style}_span`, lanes: names, span_beats: [a, b] });
      summary = `${f.style[0].toUpperCase() + f.style.slice(1)} ${barBeat(a)}–${barBeat(b)} on ${names.join(", ") || "no lanes"}`;
    } else if (f.kind === "custom") {
      const src = laneById(f.srcLane, out);
      const [a, b] = f.span;
      const modeOp = f.ops.find(o => o.type === "mode");
      const cut = modeOp ? modeOp.cut : true;
      let working = sliceSpan(out, src.id, a, b, cut);
      if (cut) cuts.push({ laneId: src.id, a, b, style: "cut" });
      let dest = src;
      let offsetBeats = a;
      let reps = 1;
      ops.push({ cmd: "lane.extract", from: src.name, span_beats: [a, b], mode: cut ? "cut" : "copy" });
      for (const st of f.ops) {
        if (st.type === "lane") {
          dest = st.dest === "__new__" ? ensureNew(src) : laneById(st.dest, out);
          if (st.dest === "__new__") ops.push({ cmd: "lane.create", name: dest.name });
        } else if (st.type === "shift") {
          offsetBeats = clamp(offsetBeats + st.bars * BEATS_PER_BAR, 0, Math.max(0, TOTAL_BEATS - (b - a)));
          ops.push({ cmd: "lane.shift", bars: st.bars, at_beat: offsetBeats });
        } else if (st.type === "repeat") {
          reps = st.count;
          ops.push({ cmd: "lane.repeat", count: reps });
        } else if (st.type === "fade") {
          working.forEach(p => { p.fi = st.sec; p.fo = st.sec; });
          ops.push({ cmd: "lane.fade", fade_in: st.sec, fade_out: st.sec });
        } else if (st.type === "gain") {
          working.forEach(p => { p.gain = clamp(r1(p.gain + st.db), DB_MIN, DB_MAX); });
          ops.push({ cmd: "lane.gain_delta", db: st.db });
        } else if (st.type === "rev") {
          working.forEach(p => { p.rev = !p.rev; });
          ops.push({ cmd: "collage.edit", reversed: true });
        }
      }
      const spanLen = b - a;
      for (let r = 0; r < reps; r++) {
        const base = offsetBeats + r * spanLen;
        if (base >= TOTAL_BEATS) break;
        for (const p of working) {
          const placed = { ...clone(p), id: uid("c"), lane: dest.id, at: r2(base + p.at) };
          if (placed.at >= TOTAL_BEATS) continue;
          placed.len = Math.min(placed.len, TOTAL_BEATS - placed.at);
          out.clips.push(placed);
          ghosts.push({ laneId: dest.id, at: placed.at, len: placed.len, label: `${placed.name}${placed.rev ? " ⟲" : ""}` });
        }
        arcs.push({ fromLane: src.id, fromBeat: (a + b) / 2, toLane: dest.id, toBeat: base + spanLen / 2 });
      }
      summary = `Chain: ${src.name} ${barBeat(a)}–${barBeat(b)} → ${dest.name} @ ${barBeat(offsetBeats)}${reps > 1 ? ` ×${reps}` : ""}`;
    }

    return { out, ghosts, cuts, arcs, newLane, ops, summary };
  }

  function stepLabel(st) {
    if (st.type === "mode") return st.cut ? "Cut" : "Copy";
    if (st.type === "lane") return st.dest === "__new__" ? "+New lane" : laneById(st.dest).name;
    if (st.type === "shift") return `${st.bars >= 0 ? "+" : ""}${st.bars}b`;
    if (st.type === "repeat") return `×${st.count}`;
    if (st.type === "fade") return `Fade ${st.sec}s`;
    if (st.type === "gain") return `${st.db >= 0 ? "+" : ""}${st.db}dB`;
    if (st.type === "rev") return "Reverse";
    return st.type;
  }

  function renderChain() {
    const root = $("#v-chain");
    const f = S.cFlow;
    const sim = f ? evaluateFlow(f) : null;
    const lanesToShow = sim ? sim.out.lanes : S.doc.lanes;
    const view = [0, TOTAL_BEATS];

    const showHandles = f && ((f.kind === "extract" && f.step === 1) || (f.kind === "stamp" && f.step === 1) || (f.kind === "break" && f.step === 0));
    const handlesHtml = showHandles
      ? `<b class="c-rhandle" data-crh="0" style="left:${pct(f.span[0] / TOTAL_BEATS * 100)}" aria-label="Span start"></b>`
        + `<b class="c-rhandle" data-crh="1" style="left:${pct(f.span[1] / TOTAL_BEATS * 100)}" aria-label="Span end"></b>`
      : "";

    const rowsHtml = lanesToShow.map(l => {
      const isNew = sim && sim.newLane && l.id === sim.newLane.id;
      const origClips = clipsOn(l.id, S.doc);
      const laneCuts = sim ? sim.cuts.filter(x => x.laneId === l.id) : [];
      const laneGhosts = sim ? sim.ghosts.filter(x => x.laneId === l.id) : [];
      const isSrc = f && (f.srcLane === l.id || (f.lanes && f.lanes.includes(l.id)));

      const spanHi = f && isSrc
        ? `<div class="c-span ${laneCuts.length ? "cut" : ""}" style="left:${pct(f.span[0] / TOTAL_BEATS * 100)};width:${pct((f.span[1] - f.span[0]) / TOTAL_BEATS * 100)}"></div>`
        : "";

      const clipsHtml = origClips.map((c, idx) => {
        const a = (c.at / TOTAL_BEATS) * 100;
        const w = (c.len / TOTAL_BEATS) * 100;
        const touched = laneCuts.some(ct => endOf(c) > ct.a && c.at < ct.b);
        return `<div class="clip compact ${c.muted ? "muted" : ""} ${touched ? "dim" : ""} ${w < 10 ? "tiny" : ""}" style="--c:${l.color};left:${pct(a)};width:${pct(w)};z-index:${idx + 2}">`
          + `<span class="ct">${esc(c.name)}</span>`
          + clipSvg(c, Math.max(12, w * 0.9), null, false)
          + `</div>`;
      }).join("");

      const ghostHtml = laneGhosts.map(g => {
        const a = (g.at / TOTAL_BEATS) * 100;
        const w = (g.len / TOTAL_BEATS) * 100;
        return `<div class="c-ghost" style="left:${pct(a)};width:${pct(w)}">${w > 7 ? esc(g.label) : ""}</div>`;
      }).join("");

      // Tappable bar slots directly on destination lane during Stamp step 3
      let stampHtml = "";
      if (f && f.kind === "stamp" && f.step === 3 && ((f.dest === "__new__" && isNew) || f.dest === l.id)) {
        const stepLen = f.span[1] - f.span[0];
        for (let b = 0; b + stepLen <= TOTAL_BEATS; b += stepLen) {
          const on = f.slots.includes(b);
          const srcMark = l.id === f.srcLane && b === f.span[0];
          stampHtml += `<div class="c-stamp-cell ${on ? "on" : ""} ${srcMark ? "src" : ""}" data-cslot="${b}" style="left:${pct(b / TOTAL_BEATS * 100)};width:${pct(stepLen / TOTAL_BEATS * 100)}"></div>`;
        }
      }

      return `<div class="s-row ${isSrc ? "focus" : ""} ${isNew ? "c-row-new" : ""}" data-clane="${esc(l.id)}">`
        + `<span class="s-lbl"><i class="dot" style="background:${l.color}"></i>${isNew ? "+ " : ""}${esc(l.name)}</span>`
        + `<div class="s-trk" data-phwrap="1" data-v0="0" data-v1="${TOTAL_BEATS}">`
          + renderGridHtml(view, false)
          + spanHi
          + clipsHtml
          + ghostHtml
          + stampHtml
          + pheadHtml(view)
        + `</div>`
        + `</div>`;
    }).join("");

    // SVG dotted connector curves between source and staged ghosts
    let arcSvg = "";
    if (sim && sim.arcs.length) {
      const rowCount = lanesToShow.length;
      const yOf = lid => ((lanesToShow.findIndex(l => l.id === lid) + 0.5) / rowCount) * 100;
      const paths = sim.arcs.slice(0, 6).map(a => {
        const x1 = (a.fromBeat / TOTAL_BEATS) * 100;
        const y1 = yOf(a.fromLane);
        const x2 = (a.toBeat / TOTAL_BEATS) * 100;
        const y2 = yOf(a.toLane);
        const mx = (x1 + x2) / 2;
        const my = Math.min(y1, y2) - (y1 === y2 ? 18 : 8);
        return `<path d="M${x1.toFixed(1)} ${y1.toFixed(1)} Q${mx.toFixed(1)} ${Math.max(3, my).toFixed(1)} ${x2.toFixed(1)} ${y2.toFixed(1)}" vector-effect="non-scaling-stroke"/>`;
      }).join("");
      arcSvg = `<svg class="c-arc" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true">${paths}</svg>`;
    }

    // Bottom sequence card body
    let cardHtml = "";
    if (!f) {
      const replay = S.cLast
        ? `<div class="c-replay"><b>Last: ${esc(S.cLast.summary)}</b><button type="button" class="sk on" data-ca="replay">Stage again</button></div>`
        : `<div class="c-replay"><span>Changes preview as lime ghosts before applying.</span></div>`;
      cardHtml =
        `<div class="c-ask"><b>Action sequences</b><small>staged · 1 undo</small></div>`
        + `<div class="c-grid">`
          + `<button type="button" class="recipe" data-cstart="extract"><em>4 steps</em><b>Extract loop → lane</b><span>pick lane · span · new lane · place</span></button>`
          + `<button type="button" class="recipe" data-cstart="stamp"><em>4 steps</em><b>Stamp loop across</b><span>grab 1–8 bars · tap target bar slots</span></button>`
          + `<button type="button" class="recipe" data-cstart="break"><em>3 steps</em><b>Carve breakdown</b><span>pick span · check lanes · cut or mute</span></button>`
          + `<button type="button" class="recipe" data-cstart="custom"><em>composable</em><b>Build custom chain</b><span>stack cut, lane, shift, repeat, fade</span></button>`
        + `</div>`
        + replay;
    } else if (f.kind === "custom") {
      cardHtml = renderCustomChainCard(f, sim);
    } else {
      cardHtml = renderWizardCard(f, sim);
    }

    root.innerHTML =
      `<div class="card c-tl" id="c-tl">`
        + `<div class="s-head"><span class="s-corner"><span>${f ? "Preview" : "Song"}</span></span><div class="ruler" id="c-ruler">${renderRulerHtml(view, handlesHtml)}</div></div>`
        + `<div class="s-lanes" id="c-lanes">${rowsHtml}</div>`
        + arcSvg
      + `</div>`
      + `<div class="card c-card">${cardHtml}</div>`;
  }

  function spanControlsHtml(span) {
    const lenBars = r2((span[1] - span[0]) / BEATS_PER_BAR);
    const lens = [1, 2, 4, 8].map(b =>
      `<button type="button" class="sk mono ${lenBars === b ? "on" : ""}" data-clen="${b}">${b}b</button>`
    ).join("");
    return `<div class="chips row">`
        + `<button type="button" class="sk mono" data-cnudge="-4">◀ 1b</button>`
        + `<button type="button" class="sk mono" data-cnudge="-16">◀ 4b</button>`
        + lens
        + `<button type="button" class="sk mono" data-cnudge="16">4b ▶</button>`
        + `<button type="button" class="sk mono" data-cnudge="4">1b ▶</button>`
      + `</div>`
      + `<div class="jog minijog" data-cjog="span" style="--wx:${S.cJogPhase.toFixed(1)}px">`
        + `<div class="jog-hint"><span class="jog-gear-cue">◀ scrub span start: bar ${barBeat(span[0])} – ${barBeat(span[1])} ▶</span><span>or drag handles on ruler</span></div>`
      + `</div>`;
  }

  function laneChipsHtml(selected, includeNew, newBaseName) {
    const items = S.doc.lanes.map(l =>
      `<button type="button" class="sk ${selected === l.id ? "on" : ""}" data-cpicklane="${esc(l.id)}"><i class="dot" style="background:${l.color}"></i>${esc(l.name)}</button>`
    ).join("");
    const add = includeNew
      ? `<button type="button" class="sk dash ${selected === "__new__" ? "on" : ""}" data-cpicklane="__new__">+ New (${esc(nextLaneName(newBaseName))})</button>`
      : "";
    return `<div class="chips">${add}${items}</div>`;
  }

  function renderWizardCard(f, sim) {
    const crumbs = f.steps.map((lbl, i) =>
      `<button type="button" class="c-crumb ${i === f.step ? "on" : i < f.step ? "done" : ""}" data-cstep="${i}">${i + 1} ${lbl}</button>`
    ).join("");
    const isLast = f.step === f.steps.length - 1;
    let ask = "";
    let val = "";
    let body = "";

    if (f.kind === "extract") {
      const src = laneById(f.srcLane);
      if (f.step === 0) {
        ask = "1. Which lane are we pulling from?";
        val = src.name;
        body = laneChipsHtml(f.srcLane, false, src.name)
          + `<div class="chips tight">`
            + `<button type="button" class="sk ${f.cut ? "on" : ""}" data-ccut="1">Cut (leave gap)</button>`
            + `<button type="button" class="sk ${!f.cut ? "on" : ""}" data-ccut="0">Copy (keep original)</button>`
          + `</div>`;
      } else if (f.step === 1) {
        ask = `2. Select loop span on ${src.name}`;
        val = `${barBeat(f.span[0])}–${barBeat(f.span[1])}`;
        body = spanControlsHtml(f.span);
      } else if (f.step === 2) {
        ask = "3. Send the loop to which lane?";
        val = f.dest === "__new__" ? nextLaneName(src.name) : laneById(f.dest).name;
        body = laneChipsHtml(f.dest, true, src.name);
      } else if (f.step === 3) {
        ask = "4. Position the loop on the lane";
        val = `Bar ${barBeat(f.destAt)}`;
        const jumps = [
          ["Keep", f.span[0]],
          ["−4b", f.destAt - 16],
          ["+4b", f.destAt + 16],
          ["+8b", f.destAt + 32],
          ["Head", S.playhead],
        ].map(([lbl, target]) => `<button type="button" class="sk mono" data-cdestat="${clamp(r2(target), 0, TOTAL_BEATS - (f.span[1] - f.span[0]))}">${lbl}</button>`).join("");
        body = `<div class="chips row">${jumps}</div>`
          + `<div class="jog minijog" data-cjog="dest" style="--wx:${S.cJogPhase.toFixed(1)}px">`
            + `<div class="jog-hint"><span class="jog-gear-cue">◀ slide placement: bar ${barBeat(f.destAt)} ▶</span><span>snap: ${snapLabel(S.snap)}</span></div>`
          + `</div>`;
      } else {
        ask = "5. Review staged sequence";
        val = `${sim.ops.length} ops`;
        body = `<div class="c-summary">`
          + `<div><span>Action</span><b>${f.cut ? "Cut & extract" : "Copy loop"}</b></div>`
          + `<div><span>From</span><b>${esc(src.name)} · ${barBeat(f.span[0])} → ${barBeat(f.span[1])}</b></div>`
          + `<div><span>To</span><b>${esc(f.dest === "__new__" ? `+ ${nextLaneName(src.name)}` : laneById(f.dest).name)} @ bar ${barBeat(f.destAt)}</b></div>`
          + `<div><span>History</span><b>1 atomic undo entry</b></div>`
          + `</div>`;
      }
    } else if (f.kind === "stamp") {
      const src = laneById(f.srcLane);
      if (f.step === 0) {
        ask = "1. Pick lane to sample loop from";
        val = src.name;
        body = laneChipsHtml(f.srcLane, false, src.name);
      } else if (f.step === 1) {
        ask = "2. Choose source loop span";
        val = `${r2((f.span[1] - f.span[0]) / 4)} bars`;
        body = spanControlsHtml(f.span);
      } else if (f.step === 2) {
        ask = "3. Stamp copies onto which lane?";
        val = f.dest === "__new__" ? nextLaneName(src.name) : laneById(f.dest).name;
        body = laneChipsHtml(f.dest, true, src.name);
      } else if (f.step === 3) {
        const stepLen = f.span[1] - f.span[0];
        const allStarts = [];
        for (let b = 0; b + stepLen <= TOTAL_BEATS; b += stepLen) allStarts.push(b);
        const perPage = 16;
        const pages = Math.max(1, Math.ceil(allStarts.length / perPage));
        const page = clamp(f.slotPage || 0, 0, pages - 1);
        const slice = allStarts.slice(page * perPage, (page + 1) * perPage);
        const pager = pages > 1
          ? `<div class="chips tight">${Array.from({ length: pages }, (_, i) => {
              const s0 = allStarts[i * perPage] / 4 + 1;
              const s1 = allStarts[Math.min(allStarts.length, (i + 1) * perPage) - 1] / 4 + 1;
              return `<button type="button" class="sk mono ${i === page ? "on" : ""}" data-cslotpage="${i}">Bars ${r2(s0)}–${r2(s1)}</button>`;
            }).join("")}</div>`
          : "";
        const btns = slice.map(b =>
          `<button type="button" class="sk mono ${f.slots.includes(b) ? "on" : ""}" data-cslot="${b}">b${r2(b / 4 + 1)}</button>`
        );
        ask = "4. Toggle destination bars (or tap lane)";
        val = `${f.slots.length} placed`;
        body = pager + `<div class="chips tight">${btns.join("")}</div>`;
      } else {
        ask = "5. Ready to stamp";
        val = `×${f.slots.length}`;
        body = `<div class="c-summary">`
          + `<div><span>Loop</span><b>${esc(src.name)} · ${barBeat(f.span[0])}–${barBeat(f.span[1])}</b></div>`
          + `<div><span>Lane</span><b>${esc(f.dest === "__new__" ? `+ ${nextLaneName(src.name)}` : laneById(f.dest).name)}</b></div>`
          + `<div><span>Bars</span><b>${f.slots.length ? f.slots.map(b => b / 4 + 1).join(", ") : "none selected"}</b></div>`
          + `</div>`;
      }
    } else if (f.kind === "break") {
      if (f.step === 0) {
        ask = "1. Span to carve";
        val = `${barBeat(f.span[0])}–${barBeat(f.span[1])}`;
        body = spanControlsHtml(f.span);
      } else if (f.step === 1) {
        ask = "2. Toggle lanes dropping out";
        val = `${f.lanes.length} lanes`;
        body = `<div class="chips">`
          + S.doc.lanes.map(l => `<button type="button" class="sk ${f.lanes.includes(l.id) ? "on" : ""}" data-cblane="${esc(l.id)}"><i class="dot" style="background:${l.color}"></i>${esc(l.name)}</button>`).join("")
          + `</div>`;
      } else if (f.step === 2) {
        ask = "3. How should the break leave clips?";
        val = f.style;
        body = `<div class="chips">`
          + [["cut", "Cut gap"], ["mute", "Mute slices"], ["split", "Split only"]].map(([id, lbl]) =>
            `<button type="button" class="sk ${f.style === id ? "on" : ""}" data-cbstyle="${id}">${lbl}</button>`
          ).join("")
          + `</div>`;
      } else {
        ask = "4. Review breakdown edit";
        val = f.style;
        body = `<div class="c-summary">`
          + `<div><span>Span</span><b>${barBeat(f.span[0])} → ${barBeat(f.span[1])} (${r2((f.span[1] - f.span[0]) / 4)} bars)</b></div>`
          + `<div><span>Lanes</span><b>${esc(f.lanes.map(id => laneById(id).name).join(", ") || "none")}</b></div>`
          + `<div><span>Mode</span><b>${esc(f.style)}</b></div>`
          + `</div>`;
      }
    }

    const canApply = f.kind === "stamp" ? f.slots.length > 0 : f.kind === "break" ? f.lanes.length > 0 : true;
    return `<div class="c-crumbs">${crumbs}</div>`
      + `<div class="c-ask"><b>${esc(ask)}</b><small>${esc(val)}</small></div>`
      + `<div class="c-body">${body}</div>`
      + `<div class="c-foot">`
        + `<button type="button" class="sk" data-ca="${f.step === 0 ? "cancel" : "back"}">${f.step === 0 ? "Cancel" : "Back"}</button>`
        + `<button type="button" class="sk on grow" data-ca="${isLast ? "apply" : "next"}" ${isLast && !canApply ? "disabled" : ""}>${isLast ? "Apply sequence" : "Next →"}</button>`
      + `</div>`;
  }

  function renderCustomChainCard(f, sim) {
    const src = laneById(f.srcLane);
    const pipeBtns = [
      `<button type="button" class="sk mono ${f.activeIdx === -1 ? "on" : ""}" data-cpidx="-1">${esc(src.name.slice(0, 5))} ${barBeat(f.span[0])}–${barBeat(f.span[1])}</button>`,
      ...f.ops.map((st, i) => `<button type="button" class="sk mono ${f.activeIdx === i ? "on" : ""}" data-cpidx="${i}">${esc(stepLabel(st))}</button>`),
    ].join("");

    let editor = "";
    if (f.activeIdx === -1) {
      editor = `<div class="chips tight">${S.doc.lanes.map(l => `<button type="button" class="sk ${f.srcLane === l.id ? "on" : ""}" data-cpicklane="${esc(l.id)}"><i class="dot" style="background:${l.color}"></i>${esc(l.name)}</button>`).join("")}</div>`
        + spanControlsHtml(f.span);
    } else {
      const st = f.ops[f.activeIdx];
      if (!st) editor = "";
      else if (st.type === "mode") {
        editor = `<div class="chips"><button type="button" class="sk ${st.cut ? "on" : ""}" data-ccval="1">Cut source</button><button type="button" class="sk ${!st.cut ? "on" : ""}" data-ccval="0">Copy source</button></div>`;
      } else if (st.type === "lane") {
        editor = laneChipsHtml(st.dest, true, src.name);
      } else if (st.type === "shift") {
        editor = `<div class="chips row">${[-8, -4, -1, 0, 1, 4, 8, 12].map(b => `<button type="button" class="sk mono ${st.bars === b ? "on" : ""}" data-ccval="${b}">${b >= 0 ? "+" : ""}${b}b</button>`).join("")}</div>`;
      } else if (st.type === "repeat") {
        editor = `<div class="chips row">${[1, 2, 3, 4].map(n => `<button type="button" class="sk mono ${st.count === n ? "on" : ""}" data-ccval="${n}">×${n}</button>`).join("")}</div>`;
      } else if (st.type === "fade") {
        editor = `<div class="chips row">${[0, 0.05, 0.15, 0.35, 0.8].map(s => `<button type="button" class="sk mono ${st.sec === s ? "on" : ""}" data-ccval="${s}">${s} s</button>`).join("")}</div>`;
      } else if (st.type === "gain") {
        editor = `<div class="chips row">${[-6, -3, -1, 0, 1, 3, 6].map(d => `<button type="button" class="sk mono ${st.db === d ? "on" : ""}" data-ccval="${d}">${d >= 0 ? "+" : ""}${d} dB</button>`).join("")}</div>`;
      } else if (st.type === "rev") {
        editor = `<div class="chips"><span class="mono" style="font-size:11px;color:var(--mute)">Reverses each sliced clip in the chain.</span><button type="button" class="sk bad" data-cremop="${f.activeIdx}">Remove</button></div>`;
      }
      if (st && st.type !== "mode" && st.type !== "rev") {
        editor += `<div><button type="button" class="sk bad" style="height:22px;font-size:9.5px" data-cremop="${f.activeIdx}">Remove step</button></div>`;
      }
    }

    const adders = f.ops.length < 6
      ? `<div class="chips tight row">`
        + [["repeat", "+Repeat"], ["fade", "+Fade"], ["gain", "+Gain"], ["rev", "+Rev"], ["shift", "+Shift"]].map(([t, l]) =>
          `<button type="button" class="sk dash" data-caddop="${t}">${l}</button>`
        ).join("")
        + `</div>`
      : "";

    return `<div class="c-pipe">${pipeBtns}</div>`
      + `<div class="c-body">${editor}${adders}</div>`
      + `<div class="c-foot">`
        + `<button type="button" class="sk" data-ca="cancel">Cancel</button>`
        + `<button type="button" class="sk on grow" data-ca="apply">Apply (${sim.ops.length} ops)</button>`
      + `</div>`;
  }

  function bindChainEvents() {
    const root = $("#v-chain");
    root.addEventListener("click", e => {
      const start = e.target.closest("[data-cstart]");
      if (start) { startFlow(start.dataset.cstart); return; }
      const f = S.cFlow;
      const a = e.target.closest("[data-ca]");
      if (a) {
        const k = a.dataset.ca;
        if (k === "replay" && S.cLast) {
          S.cFlow = clone(S.cLast.flow);
          if (S.cFlow.kind !== "custom") S.cFlow.step = S.cFlow.steps.length - 1;
          render(); return;
        }
        if (!f) return;
        if (k === "cancel") { S.cFlow = null; S.status = "Sequence cancelled."; render(); return; }
        if (k === "back") { f.step = Math.max(0, f.step - 1); render(); return; }
        if (k === "next") { f.step = Math.min(f.steps.length - 1, f.step + 1); render(); return; }
        if (k === "apply") {
          const before = clone(S.doc);
          const sim = evaluateFlow(f);
          S.cLast = { flow: clone(f), summary: sim.summary };
          S.doc = sim.out;
          if (sim.newLane) S.laneId = sim.newLane.id;
          else if (f.dest && f.dest !== "__new__") S.laneId = f.dest;
          ensureSelection();
          S.cFlow = null;
          commit(before, sim.summary, sim.ops);
          return;
        }
      }
      if (!f) {
        const row = e.target.closest("[data-clane]");
        if (row) { S.laneId = row.dataset.clane; render(); }
        return;
      }
      const cr = e.target.closest("[data-cstep]");
      if (cr) { f.step = parseInt(cr.dataset.cstep, 10); render(); return; }
      const pi = e.target.closest("[data-cpidx]");
      if (pi) { f.activeIdx = parseInt(pi.dataset.cpidx, 10); render(); return; }
      const pl = e.target.closest("[data-cpicklane]");
      if (pl) {
        const val = pl.dataset.cpicklane;
        if (f.kind === "custom") {
          if (f.activeIdx === -1) f.srcLane = val;
          else if (f.ops[f.activeIdx]?.type === "lane") f.ops[f.activeIdx].dest = val;
        } else if (f.step === 0) f.srcLane = val;
        else f.dest = val;
        render(); return;
      }
      const cut = e.target.closest("[data-ccut]");
      if (cut) { f.cut = cut.dataset.ccut === "1"; render(); return; }
      const len = e.target.closest("[data-clen]");
      if (len) {
        const beats = parseInt(len.dataset.clen, 10) * BEATS_PER_BAR;
        const s = clamp(f.span[0], 0, TOTAL_BEATS - beats);
        f.span = [s, s + beats];
        if (f.kind === "extract") f.destAt = clamp(f.destAt, 0, TOTAL_BEATS - beats);
        if (f.kind === "stamp") { f.slots = f.slots.filter(x => x + beats <= TOTAL_BEATS); f.slotPage = 0; }
        render(); return;
      }
      const nd = e.target.closest("[data-cnudge]");
      if (nd) {
        const delta = parseInt(nd.dataset.cnudge, 10);
        const w = f.span[1] - f.span[0];
        const s = clamp(f.span[0] + delta, 0, TOTAL_BEATS - w);
        f.span = [s, s + w];
        render(); return;
      }
      const da = e.target.closest("[data-cdestat]");
      if (da) { f.destAt = parseFloat(da.dataset.cdestat); render(); return; }
      const sp = e.target.closest("[data-cslotpage]");
      if (sp && f.kind === "stamp") { f.slotPage = parseInt(sp.dataset.cslotpage, 10) || 0; render(); return; }
      const slot = e.target.closest("[data-cslot]");
      if (slot && f.kind === "stamp") {
        const b = parseFloat(slot.dataset.cslot);
        f.slots = f.slots.includes(b) ? f.slots.filter(x => x !== b) : [...f.slots, b].sort((x, y) => x - y);
        render(); return;
      }
      const bl = e.target.closest("[data-cblane]");
      if (bl && f.kind === "break") {
        const id = bl.dataset.cblane;
        f.lanes = f.lanes.includes(id) ? f.lanes.filter(x => x !== id) : [...f.lanes, id];
        render(); return;
      }
      const bs = e.target.closest("[data-cbstyle]");
      if (bs && f.kind === "break") { f.style = bs.dataset.cbstyle; render(); return; }
      const cv = e.target.closest("[data-ccval]");
      if (cv && f.kind === "custom") {
        const st = f.ops[f.activeIdx];
        const v = parseFloat(cv.dataset.ccval);
        if (st.type === "mode") st.cut = v === 1;
        else if (st.type === "shift") st.bars = v;
        else if (st.type === "repeat") st.count = v;
        else if (st.type === "fade") st.sec = v;
        else if (st.type === "gain") st.db = v;
        render(); return;
      }
      const addOp = e.target.closest("[data-caddop]");
      if (addOp && f.kind === "custom" && f.ops.length < 6) {
        const t = addOp.dataset.caddop;
        const defaults = { repeat: { type: "repeat", count: 2 }, fade: { type: "fade", sec: 0.15 }, gain: { type: "gain", db: -3 }, rev: { type: "rev" }, shift: { type: "shift", bars: 4 } };
        f.ops.push(defaults[t]);
        f.activeIdx = f.ops.length - 1;
        render(); return;
      }
      const remOp = e.target.closest("[data-cremop]");
      if (remOp && f.kind === "custom") {
        const i = parseInt(remOp.dataset.cremop, 10);
        f.ops.splice(i, 1);
        f.activeIdx = Math.min(f.activeIdx, f.ops.length - 1);
        render();
      }
    });

    // Inline mini-jog & ruler drag handles inside Chain mode
    let cDrag = null;
    root.addEventListener("pointerdown", e => {
      const f = S.cFlow;
      if (!f) return;
      const jog = e.target.closest("[data-cjog]");
      if (jog) {
        try { root.setPointerCapture(e.pointerId); } catch (_) {}
        cDrag = { kind: jog.dataset.cjog, x0: e.clientX, lx: e.clientX, wasSpan: [...f.span], wasDest: f.destAt || 0 };
        e.preventDefault(); return;
      }
      const rh = e.target.closest("[data-crh]");
      if (rh) {
        try { root.setPointerCapture(e.pointerId); } catch (_) {}
        cDrag = { kind: "handle", side: parseInt(rh.dataset.crh, 10), wasSpan: [...f.span] };
        e.preventDefault();
      }
    });
    root.addEventListener("pointermove", e => {
      const f = S.cFlow;
      if (!cDrag || !f) return;
      if (cDrag.kind === "handle") {
        const r = $("#c-ruler")?.getBoundingClientRect();
        if (!r) return;
        const raw = ((e.clientX - r.left) / r.width) * TOTAL_BEATS;
        const b = Math.round(clamp(raw, 0, TOTAL_BEATS) / 4) * 4;
        if (cDrag.side === 0) f.span = [Math.min(b, cDrag.wasSpan[1] - 4), cDrag.wasSpan[1]];
        else f.span = [cDrag.wasSpan[0], Math.max(b, cDrag.wasSpan[0] + 4)];
        if (f.kind === "extract") f.destAt = clamp(f.destAt, 0, TOTAL_BEATS - (f.span[1] - f.span[0]));
        render(); return;
      }
      const dx = e.clientX - cDrag.lx;
      cDrag.lx = e.clientX;
      S.cJogPhase += dx;
      const totalDx = e.clientX - cDrag.x0;
      const step = cDrag.kind === "dest" ? (S.snap || 1) : 4;
      const delta = Math.round((totalDx / 10) / step) * step;
      if (cDrag.kind === "span") {
        const w = cDrag.wasSpan[1] - cDrag.wasSpan[0];
        const s = clamp(cDrag.wasSpan[0] + delta, 0, TOTAL_BEATS - w);
        if (s !== f.span[0]) { f.span = [s, s + w]; haptic(3); }
      } else if (cDrag.kind === "dest") {
        const w = f.span[1] - f.span[0];
        const dAt = clamp(cDrag.wasDest + delta, 0, TOTAL_BEATS - w);
        if (dAt !== f.destAt) { f.destAt = dAt; haptic(3); }
      }
      render();
    });
    const endC = () => { cDrag = null; };
    root.addEventListener("pointerup", endC);
    root.addEventListener("pointercancel", endC);
  }

  // ---- op log sheet (paged, zero scroll) ----
  const LOG_PER_PAGE = 6;
  function renderSheet() {
    const sh = $("#sheet");
    if (sh.hidden) return;
    const total = S.log.length;
    const pages = Math.max(1, Math.ceil(total / LOG_PER_PAGE));
    S.logPage = clamp(S.logPage, 0, pages - 1);
    $("#sh-meta").textContent = `${total} ${total === 1 ? "commit" : "commits"}`;
    $("#sh-page").textContent = `${total ? S.logPage + 1 : 0} / ${total ? pages : 0}`;
    $("#sh-prev").disabled = S.logPage <= 0;
    $("#sh-next").disabled = S.logPage >= pages - 1;
    const slice = S.log.slice(S.logPage * LOG_PER_PAGE, (S.logPage + 1) * LOG_PER_PAGE);
    $("#sh-list").innerHTML = slice.length
      ? slice.map(it =>
          `<div class="sh-item"><header><b>${esc(it.summary)}</b><small>${esc(it.mode)} · #${it.n}</small></header>`
          + `<code>${esc(JSON.stringify(it.ops))}</code></div>`
        ).join("")
      : `<div class="sh-empty">Make an edit in any tab to record structured commands.</div>`;
  }

  // ---- top-level render ----
  function render() {
    ensureSelection();
    $("#lab").dataset.mode = S.mode;
    $("#clock").textContent = `${BPM} · ${barBeat(S.playhead)}`;
    $("#k-play").setAttribute("aria-pressed", String(S.playing));
    $("#play-ico").setAttribute("d", S.playing ? "M6 5h4v14H6zm8 0h4v14h-4z" : "M7 5v14l12-7z");
    $("#k-loop").setAttribute("aria-pressed", String(S.loopOn));
    $("#k-undo").disabled = S.undo.length === 0;
    $("#k-redo").disabled = S.redo.length === 0;
    $("#k-log").textContent = String(S.log.length);
    $("#st-msg").textContent = S.status;

    for (const m of ["wheel", "slide", "chain"]) {
      $(`#v-${m}`).hidden = S.mode !== m;
      const btn = $(`#tabs [data-mode="${m}"]`);
      btn.classList.toggle("on", S.mode === m);
      btn.setAttribute("aria-pressed", String(S.mode === m));
    }

    if (S.mode === "wheel") renderWheel();
    else if (S.mode === "slide") renderSlide();
    else renderChain();
    renderSheet();
  }

  // ---- silent visual transport loop ----
  let lastTs = 0;
  function tick(ts) {
    if (S.playing) {
      if (lastTs) {
        const dt = Math.min(0.1, (ts - lastTs) / 1000);
        S.playhead += dt * BPS;
        if (S.loopOn && S.playhead >= S.loop[1]) S.playhead = S.loop[0];
        else if (S.playhead >= TOTAL_BEATS) S.playhead = 0;
        updatePlayheadsOnly();
      }
      lastTs = ts;
      requestAnimationFrame(tick);
    } else {
      lastTs = 0;
    }
  }

  // ---- global chrome listeners ----
  $("#tabs").addEventListener("click", e => {
    const b = e.target.closest("[data-mode]");
    if (!b || b.dataset.mode === S.mode) return;
    S.mode = b.dataset.mode;
    const hints = {
      wheel: "Drag the wheel horizontally; slide up for fine gear, down for fast.",
      slide: "Tap a clip to arm it, drag directly or use the lower slide pad.",
      chain: "Pick a sequence — edits preview as lime ghosts until Apply.",
    };
    S.status = hints[S.mode];
    render();
  });

  $("#k-play").addEventListener("click", () => {
    S.playing = !S.playing;
    if (S.playing) requestAnimationFrame(tick);
    render();
  });
  $("#k-loop").addEventListener("click", () => { S.loopOn = !S.loopOn; render(); });
  $("#k-undo").addEventListener("click", doUndo);
  $("#k-redo").addEventListener("click", doRedo);
  $("#k-reset").addEventListener("click", () => {
    S.doc = initialDoc();
    S.undo = []; S.redo = []; S.log = []; S.cFlow = null; S.sRange = null;
    S.laneId = "l-syn"; S.clipId = "c5"; S.playhead = 24; S.loop = [16, 32];
    S.status = "Reset fixture to starting 32-bar arrangement.";
    render();
  });
  $("#k-log").addEventListener("click", () => {
    const sh = $("#sheet");
    sh.hidden = !sh.hidden;
    $("#k-log").setAttribute("aria-expanded", String(!sh.hidden));
    renderSheet();
  });
  $("#sh-close").addEventListener("click", () => { $("#sheet").hidden = true; $("#k-log").setAttribute("aria-expanded", "false"); });
  $("#sh-prev").addEventListener("click", () => { S.logPage--; renderSheet(); });
  $("#sh-next").addEventListener("click", () => { S.logPage++; renderSheet(); });
  $("#sh-copy").addEventListener("click", async () => {
    const txt = JSON.stringify(S.log, null, 2);
    try { await navigator.clipboard.writeText(txt); $("#sh-copy").textContent = "Copied"; }
    catch (_) { $("#sh-copy").textContent = "Select blocked"; }
    setTimeout(() => { $("#sh-copy").textContent = "Copy JSON"; }, 1200);
  });

  document.addEventListener("keydown", e => {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "z") {
      e.preventDefault();
      if (e.shiftKey) doRedo(); else doUndo();
    } else if (e.key === " ") {
      e.preventDefault();
      S.playing = !S.playing;
      if (S.playing) requestAnimationFrame(tick);
      render();
    } else if (e.key === "Escape") {
      if (!$("#sheet").hidden) $("#sheet").hidden = true;
      else if (S.cFlow) { S.cFlow = null; render(); }
    }
  });

  const mqWide = window.matchMedia("(min-width:700px)");
  const syncTabsAt = () => $("#tabs").setAttribute("data-at", mqWide.matches ? "top" : "bottom");
  mqWide.addEventListener("change", syncTabsAt);
  syncTabsAt();

  bindWheelEvents();
  bindSlideEvents();
  bindChainEvents();
  render();
})();
