// Collage: sounds on lanes by role, the bed of a Short, on the Song tab. Served at /app/shell/collage.js; the styles
// are collage.css. A classic script, loaded after the app's own: it uses window.zpkt (the app's state, command() and
// Song) and gives window.zpktCollage back. The page makes no sound: every edit is a command that changes Live, Live
// plays, and the Hear bar's Listen streams it.
//
//   key()         the Song strip's key into Collage, when the set has a Collage group
//   open()        Collage takes the lanes' place; close(): back to the lanes, the loop as it was
//   render()      draw it again (the app's renderSong calls it while Collage shows)
//   click(button) a press on one of this file's keys (data-cg; the app's one click listener hands it over)
//   changed()     the song was read again (a clip moved in Live, another set): the collage reads its lanes again
//   live()        Live's playhead or loop moved
//   load()        read the lanes again, and wait for them (shell/moves.js settles its piece against them)
//
// The chosen clip's sheet (its strip's Edit key, or a second tap on the clip) has two parts. Clip: the clip's source
// as a waveform with the part that plays lit, and five things to grab: where it starts and ends in the source, the
// fade in and the fade out (the corners of the drawn envelope) and the volume (the envelope's top). The one in hand
// also has two step keys. Split, Duplicate, Reverse and Delete are keys. One collage.edit goes out when the hand
// lets go, never while it moves. Effects: the lane's moves (collage.fx), a row each: its character keys and one
// slider. Live cannot automate an effect per clip, so an effect is the lane's: the sheet says which lane, lights the
// clips that share it, and "Own lane" moves the clip to an empty lane of its role.
//
// Warp, the sheet's third part: Live's own warping of the clip. The strip shows the clip's sound over the song's beats
// (bars and beats as lines); its right edge is a grip: dragging it stretches the sound, snapped as the snap switch
// says, and one collage.warp goes out when the hand lets go. Auto asks the app for the sound's own tempo; the
// halve and double keys put right an estimate an octave off; the step keys stretch by the snap unit. The head's
// metronome key switches Live's click (collage.metronome), heard through Listen.
//
// The lanes are the audio tracks in the set's Collage group, as rows grouped by role ("Synths 1", "Synths 2": the
// role Synths, two thin sub-lanes), with time across. Clips are blocks with their waveform (collage.peaks) and name.
// The snap switch (bar, beat, smooth; kept in localStorage) says where a dragged clip lands. A drag moves a clip in
// time and to another lane; a tap chooses it, and its strip nudges it by the unit or deletes it. A tap on a tray
// sound, then on a lane, places the sound there. Every change shows at once; Live's answer settles it, and a
// refusal puts it back (the toast says why) and offers the role's other sub-lanes where the clip is free.
(function () {
  "use strict";
  const $ = (s) => document.querySelector(s);
  const app = () => window.zpkt;
  const ZOOMS = [4, 8, 16, 32, 0];  // bars in view; 0: the whole song
  const SNAPS = ["bar", "beat", "smooth"];
  const ALL_SNAPS = ["bar", "beat", "16th", "smooth"];
  const LEN_PRESETS = [16, 32, 64, 128];
  const SMOOTH_S = 0.01;  // seconds: a smooth nudge
  const DRAG_PX = 6;  // a hand that moves less than this is a tap
  const MIN_S = 0.02;  // seconds: the shortest clip an edit leaves
  const DB = [-24, 12];  // decibels the sheet's volume line offers (Live's clip gain goes from -inf to +24)
  const VOL_Y = [12, 80];  // percent of the waveform's height: where +12 dB and -24 dB are drawn
  const GRAB_PX = 30;  // a hand this near a grip takes it
  const HANDS = [["start", "Start"], ["end", "End"], ["fin", "Fade in"], ["fout", "Fade out"], ["vol", "Volume"]];
  const svg = (inner, size = 18) => `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${inner}</svg>`;
  const ICON = {
    edit: svg('<path d="M4 7h9M17 7h3M4 17h3M11 17h9"/><circle cx="15" cy="7" r="2"/><circle cx="9" cy="17" r="2"/>'),
    split: svg('<path d="M12 3v18"/><path d="M4 8h5v8H4zM15 8h5v8h-5z"/>'),
    dup: svg('<rect x="4" y="4" width="11" height="11" rx="2"/><path d="M9 20h9a2 2 0 0 0 2-2V9"/>'),
    rev: svg('<path d="M20 12H5M11 6l-6 6 6 6"/>'),
    own: svg('<path d="M4 6h16M4 18h16"/><rect x="8" y="10" width="8" height="4" rx="1" fill="currentColor" stroke="none"/>'),
    start: svg('<path d="M6 4v16"/><path d="M10 12h10M15 8l5 4-5 4"/>'),
    end: svg('<path d="M18 4v16"/><path d="M14 12H4M9 8l-5 4 5 4"/>'),
    fin: svg('<path d="M3 19c7 0 9-14 18-14"/>'),
    fout: svg('<path d="M3 5c9 0 11 14 18 14"/>'),
    click: svg('<path d="M8 21h8l-2.5-17h-3z"/><path d="M12 15l6-8"/>'),
    vol: svg('<path d="M4 12h16"/><path d="M12 3v5M9.5 5.5L12 3l2.5 2.5M12 21v-5M9.5 18.5L12 21l2.5-2.5"/>'),
    pad: svg('<rect x="3" y="4" width="18" height="16" rx="3"/><path d="M12 8v8M8 12h8"/>'),
  };
  const store = (k, v) => { try { if (v === undefined) return localStorage.getItem(k); localStorage.setItem(k, v); } catch (err) { return null; } return null; };
  const CG = {open: false, has: false, data: null, tray: [], peaks: {}, asked: new Set(), sel: null, pick: null, offer: null, sheet: null, chars: {},
              pad: false, padMode: "move", padFine: false, jogK: 0,
              snap: ALL_SNAPS.includes(store("zpkt.collage.snap")) ? store("zpkt.collage.snap") : "beat",
              zoom: store("zpkt.collage.zoom") !== null && ZOOMS.includes(+store("zpkt.collage.zoom")) ? +store("zpkt.collage.zoom") : 16,
              from: 1, trayAt: 0, busy: 0, stale: false, seq: 0, loopWas: null, looping: false, html: ""};
  const icon = (n, size = 18) => `<svg width="${size}" height="${size}" aria-hidden="true"><use href="#i-${n}"/></svg>`;
  const esc = (t) => app().esc(t);
  const per = () => (CG.data && CG.data.beats_per_bar) || app().songOf().beats_per_bar || 4;
  const tempo = () => (CG.data && CG.data.tempo) || app().songOf().tempo || 120;
  const lanes = () => (CG.data ? CG.data.lanes : []);
  const laneOf = (index) => lanes().find((l) => l.index === index) || null;
  const clipAt = (index, start) => { const l = laneOf(index); return l ? l.clips.find((c) => Math.abs(c.start - start) < 1e-6) || null : null; };
  const soundOf = (id) => CG.tray.find((s) => s.id === id) || null;
  const total = () => (CG.data && CG.data.target_bars != null
    ? Math.max(4, CG.data.bars || CG.data.target_bars)
    : Math.max(4, (CG.data && CG.data.bars) || 0, app().songOf().bars || 0, (app().S.song.view && app().S.song.view.bars) || 0));
  const minClipBars = () => {
    let end = 0;
    for (const l of lanes()) for (const c of l.clips) if (c.end > end) end = c.end;
    return Math.max(4, Math.ceil(end / per()));
  };
  const viewBars = () => CG.zoom || total();
  const v0 = () => (CG.from - 1) * per();
  const vb = () => viewBars() * per();
  const pct = (b) => ((b - v0()) / vb() * 100).toFixed(3);
  const unit = () => (CG.snap === "bar" ? per() : CG.snap === "beat" ? 1 : CG.snap === "16th" ? 0.25 : 0);
  const snapStep = (b, step) => Math.max(0, step ? Math.round(b / step) * step : Math.round(b * 1e6) / 1e6);
  const snapTo = (b) => snapStep(b, unit());
  function snapMagnet(raw, len, skip, step) {
    raw = Math.max(0, raw);
    const u = step === undefined ? unit() : step;
    if (!u) return {at: Math.round(raw * 1e6) / 1e6, guide: null};
    const grid = snapStep(raw, u);
    const box = trackBox(), r = box && box.getBoundingClientRect();
    const thresh = r && r.width > 0 ? Math.min(u * 0.35, (8 / r.width) * vb()) : 0;
    if (thresh <= 1e-6) return {at: grid, guide: null};
    const pts = [], st = app().S.state;
    if (st && typeof st.pos === "number" && st.pos >= 0) pts.push(st.pos);
    for (const l of lanes()) for (const c of l.clips) if (c !== skip) pts.push(c.start, c.end);
    let best = grid, bestDist = thresh, guide = null;
    for (const p of pts) {
      const ds = Math.abs(raw - p);
      if (ds < bestDist && p >= 0) { bestDist = ds; best = p; guide = p; }
      if (len > 0) {
        const cand = p - len, de = Math.abs(raw - cand);
        if (de < bestDist && cand >= 0) { bestDist = de; best = cand; guide = p; }
      }
    }
    return {at: r6(best), guide};
  }
  function showGuide(beat) {
    const g = $("#cg-sguide");
    if (!g) return;
    if (beat === null || beat === undefined) { g.hidden = true; return; }
    const frac = (beat - v0()) / vb();
    g.hidden = !(frac >= 0 && frac <= 1);
    if (!g.hidden) g.style.left = `calc(var(--lnw) + (100% - var(--lnw)) * ${frac.toFixed(4)})`;
  }
  function setDropLane(track) {
    for (const el of document.querySelectorAll("#cg-roles .cg-lane.drop")) el.classList.remove("drop");
    if (track === null || track === undefined) return;
    const el = document.querySelector(`#cg-roles .cg-lane[data-track="${track}"]`);
    if (el) el.classList.add("drop");
  }
  function where(b) {
    const bar = Math.floor(b / per() + 1e-9), beat = b - bar * per() + 1;
    return `bar ${bar + 1} beat ${+beat.toFixed(2)}`;
  }
  const lengthText = (secs) => { const bars = secs * tempo() / 60 / per(); return bars >= 1 ? `${+bars.toFixed(1)} bar${Math.abs(bars - 1) < 0.05 ? "" : "s"}` : `${+(bars * per()).toFixed(1)} beats`; };
  // A role's colour: its first lane's, else the ink.
  function roleColour(role) { const l = lanes().find((x) => x.role === role && x.color); return l ? l.color : ""; }

  // ---- reading -----------------------------------------------------------------------------------------------------
  async function load() {
    const mine = ++CG.seq, r = await app().command("collage.read", {}, undefined, true);
    if (mine !== CG.seq || !r.ok) return;
    if (CG.busy) { CG.stale = true; return; }  // a change of this page is in the air: its answer settles first
    const had = CG.has;
    CG.data = r.body; CG.has = !!r.body.has_collage;
    if (CG.sel && !clipAt(CG.sel.track, CG.sel.start)) { CG.sel = null; CG.sheet = null; CG.pad = false; }
    if (CG.sheet) CG.sheet.draft = null;
    if (CG.open) { if (!CG.has) return close(); render(); askPeaks(); }
    else if (had !== CG.has) app().renderSong();  // the key comes or goes
  }
  async function loadTray() {
    const r = await app().command("collage.tray", {}, undefined, true);
    CG.tray = r.ok ? r.body.sounds : [];
    if (CG.open) render();
    askPeaks();
  }
  // The waveforms of the clips in view and of the tray: each file once.
  async function askPeaks() {
    const files = [...new Set([...lanes().flatMap((l) => l.clips.map((c) => sourceOf(c)))])].filter((f) => f && !CG.asked.has(f));
    for (const file of files) {
      CG.asked.add(file);
      const r = await app().command("collage.peaks", {file, n: 256}, undefined, true);
      if (r.ok) { CG.peaks[file] = r.body; if (CG.open) render(); }
    }
  }
  function changed() { load(); }

  // ---- drawing -----------------------------------------------------------------------------------------------------
  // The file a clip's sound is cut from (an edited clip plays a prepared file; its sidecar names the source).
  const sourceOf = (c) => (c.edit && c.edit.source) || c.file;
  // A clip's waveform: the part of its source that plays (backwards when reversed), as one filled path.
  function wave(c) {
    const p = CG.peaks[sourceOf(c)];
    if (!p || !p.peaks || !p.peaks.length) return "";
    let list = p.peaks;
    const e = c.edit;
    if (e && p.seconds > 0 && e.out > e.in) {
      const a = Math.max(0, Math.floor(e.in / p.seconds * list.length)), b = Math.min(list.length, Math.ceil(e.out / p.seconds * list.length));
      if (b - a >= 2) list = list.slice(a, b);
      if (e.reversed) list = [...list].reverse();
    }
    const n = list.length, top = list.map((x, i) => `${i},${(-x[1]).toFixed(3)}`), bot = list.map((x, i) => `${n - 1 - i},${(-list[n - 1 - i][0]).toFixed(3)}`);
    return `<svg class="wv" viewBox="0 -1 ${n - 1} 2" preserveAspectRatio="none" aria-hidden="true"><path d="M${top.join("L")}L${bot.join("L")}Z"/></svg>`;
  }
  function clipHtml(lane, c) {
    const end = v0() + vb();
    if (c.end <= v0() || c.start >= end) return "";
    const sel = CG.sel && CG.sel.track === lane.index && Math.abs(CG.sel.start - c.start) < 1e-6;
    const colour = c.color || lane.color || roleColour(lane.role);
    const share = !sel && sheetOn() && CG.sheet.tab === "fx" && CG.sel.track === lane.index;  // the effects are this clip's too
    return `<div class="cg-clip ${sel ? "sel" : ""} ${share ? "share" : ""} ${c.muted ? "muted" : ""} ${c.pending ? "pend" : ""}" role="button" tabindex="0" aria-pressed="${!!sel}" aria-label="${esc(c.name || "Clip")}, ${where(c.start)}"
      data-track="${lane.index}" data-start="${c.start}" style="left:${pct(c.start)}%;width:${((c.end - c.start) / vb() * 100).toFixed(3)}%;${colour ? `--c:${esc(colour)}` : ""}">${wave(c)}<span>${esc(c.name)}</span></div>`;
  }
  function rulerHtml() {
    const bars = viewBars(), every = bars <= 8 ? 1 : bars <= 16 ? 2 : bars <= 32 ? 4 : bars <= 64 ? 8 : 16;
    let nums = "";
    for (let b = CG.from; b < CG.from + bars; b++) if ((b - 1) % every === 0) nums += `<i class="bn" style="left:${pct((b - 1) * per())}%">${b}</i>`;
    return `<div class="ruler" id="cg-ruler"><span class="ln"></span><div class="rt" id="cg-rt" role="img" aria-label="Bars ${CG.from} to ${CG.from + bars - 1}">${nums}<span id="cg-loop"></span></div></div>`;
  }
  function headHtml() {
    const z = (n) => `<button class="key sm ${CG.zoom === n ? "on" : ""}" type="button" data-cg="zoom" data-v="${n}" aria-pressed="${CG.zoom === n}" aria-label="${n ? n + " bars" : "The whole song"}">${n || "All"}</button>`;
    const s = (n) => `<button class="key sm ${CG.snap === n ? "on" : ""}" type="button" data-cg="snap" data-v="${n}" aria-pressed="${CG.snap === n}">${n[0].toUpperCase() + n.slice(1)}</button>`;
    return `<div class="cg-head"><div class="cg-row cg-r1"><span class="sn">${icon("collage")}<b>Collage</b></span>
        <div class="seg" id="cg-snap" role="group" aria-label="Snap">${SNAPS.map(s).join("")}</div><span class="sp"></span>
        ${window.zpktMoves ? '<button class="key sm" type="button" data-mv="open" aria-label="Moves: one move at a time"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><rect x="9" y="9" width="6" height="6" rx="1.5"/><path d="M12 2v4M12 18v4M2 12h4M18 12h4"/></svg></button>' : ""}
        <button class="key sm ${CG.data.metronome ? "on" : ""}" type="button" data-cg="click" id="cg-click" aria-pressed="${!!CG.data.metronome}" aria-label="Metronome">${ICON.click}</button>
        <button class="key sm" type="button" data-cg="loop" id="cg-loopkey" aria-pressed="false" aria-label="Loop the bars in view">${icon("loop")}</button>
        <button class="key sm" type="button" data-cg="close" aria-label="Close Collage">${icon("x")}</button></div>
      <div class="cg-row cg-r2"><button class="key sm" type="button" data-cg="pan" data-by="-1" aria-label="Earlier bars" ${CG.from <= 1 || !CG.zoom ? "disabled" : ""}><svg class="back" width="18" height="18" aria-hidden="true"><use href="#i-more"/></svg></button>
        <div class="seg" id="cg-zoom" role="group" aria-label="Bars in view">${ZOOMS.map(z).join("")}</div>
        <button class="key sm" type="button" data-cg="pan" data-by="1" aria-label="Later bars" ${!CG.zoom || CG.from + viewBars() > total() ? "disabled" : ""}>${icon("more")}</button></div></div>`;
  }
  function rolesHtml() {
    const roles = [];
    for (const l of lanes()) { let r = roles.find((x) => x.role === l.role); if (!r) roles.push(r = {role: l.role, lanes: []}); r.lanes.push(l); }
    const sound = CG.pick ? soundOf(CG.pick) : null;
    const focusTrack = CG.sel && !CG.offer && clipAt(CG.sel.track, CG.sel.start) ? CG.sel.track : null;
    return roles.map((r) => {
      const hasFocus = focusTrack !== null && r.lanes.some((l) => l.index === focusTrack);
      return `<div class="cg-role ${sound && sound.role && sound.role === r.role ? "fit" : ""} ${hasFocus ? "focus" : ""}" style="flex-grow:${hasFocus ? r.lanes.length + 0.9 : r.lanes.length}" data-role="${esc(r.role)}">
      <span class="cg-rn" title="${esc(r.role)}">${roleColour(r.role) ? `<i class="cd" style="background:${esc(roleColour(r.role))}"></i>` : ""}${esc(r.role)}</span>
      <div class="cg-subs">${r.lanes.map((l) => `<div class="cg-lane ${l.index === focusTrack ? "focus" : ""}" data-track="${l.index}" data-name="${esc(l.name)}"><div class="cg-tr">${l.clips.map((c) => clipHtml(l, c)).join("")}</div></div>`).join("")}</div></div>`;
    }).join("");
  }
  // The strip under the lanes: the chosen clip (its name, where it is, nudge, Pad, Edit, Delete), the lanes a refused
  // clip would fit on, or (when nothing is chosen) the 1/16 snap toggle and song length control.
  function selHtml() {
    if (CG.offer) {
      return `<span class="sn"><b>In the way</b></span>${CG.offer.lanes.map((l) => `<button class="key sm" type="button" data-cg="offer" data-track="${l.index}">${icon("to")}${esc(l.name)}</button>`).join("")}
        <span class="sp"></span><button class="key sm" type="button" data-cg="unoffer" aria-label="Let it be">${icon("x")}</button>`;
    }
    const c = CG.sel && clipAt(CG.sel.track, CG.sel.start), lane = c && laneOf(CG.sel.track);
    if (!c) {
      const bars = total();
      return `<button class="key sm cg-16 ${CG.snap === "16th" ? "on" : ""}" type="button" data-cg="snap" data-v="16th" aria-pressed="${CG.snap === "16th"}" aria-label="Snap to sixteenths">1/16</button>
        <span class="sp"></span>
        <div class="seg" id="cg-len" role="group" aria-label="Song length">
          <button class="key sm" type="button" data-cg="len" data-by="-1" aria-label="Shorter song" ${bars <= minClipBars() ? "disabled" : ""}>−</button>
          <button class="key sm cg-lb" type="button" data-cg="lencycle" aria-label="Song length ${bars} bars; tap to cycle">${bars}b</button>
          <button class="key sm" type="button" data-cg="len" data-by="1" aria-label="Longer song" ${bars >= 512 ? "disabled" : ""}>+</button></div>`;
    }
    return `<span class="sn">${lane && (c.color || lane.color) ? `<i class="cd" style="background:${esc(c.color || lane.color)}"></i>` : ""}<b>${esc(c.name || "Clip")}</b><span class="cg-pos" id="cg-pos">${where(c.start)}</span></span>
      <button class="key sm" type="button" data-cg="nudge" data-by="-1" aria-label="Nudge earlier"><svg class="back" width="18" height="18" aria-hidden="true"><use href="#i-more"/></svg></button>
      <button class="key sm" type="button" data-cg="nudge" data-by="1" aria-label="Nudge later">${icon("more")}</button>
      <span class="cg-later" id="cg-later"></span>
      <button class="key sm ${CG.pad ? "on" : ""}" type="button" data-cg="pad" aria-pressed="${!!CG.pad}" aria-label="Slide pad">${ICON.pad}<span class="kt">Pad</span></button>
      <button class="key sm" type="button" data-cg="edit" aria-label="Edit this clip">${ICON.edit}<span class="kt">Edit</span></button>
      <button class="key sm" type="button" data-cg="delete" aria-label="Delete this clip">${icon("erase")}<span class="kt">Delete</span></button>`;
  }

  // ---- the sheet ---------------------------------------------------------------------------------------------------
  const selClip = () => (CG.sel ? clipAt(CG.sel.track, CG.sel.start) : null);
  const sheetOn = () => !!(CG.sheet && !CG.offer && selClip());
  // beats in a second of a clip's file: the song's tempo, or a warped clip's own (the chosen clip when none is given)
  const bps = (c) => { c = c || selClip(); return (c && c.warping && c.bpm ? c.bpm : tempo()) / 60; };
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
  const r6 = (v) => Math.round(v * 1e6) / 1e6;
  // How a clip is cut, as the sheet works on it: seconds into its source, and its gain (-Infinity: silent).
  function editOf(c) {
    const e = c.edit || {}, secs = e.source_seconds || (c.end - c.start) / bps(c);
    return {in: e.in || 0, out: e.out || secs, fade_in: e.fade_in || 0, fade_out: e.fade_out || 0, reversed: !!e.reversed, secs,
            gain_db: c.gain_db === null ? -Infinity : (c.gain_db === undefined ? 0 : c.gain_db)};
  }
  const cur = () => (CG.sheet && CG.sheet.draft) || editOf(selClip());
  // Where the clip's two edges are on the timeline when it is cut as `d` (the sound stays where it is).
  function edges(c, d) {
    const e0 = editOf(c), left = c.start + (d.reversed ? e0.out - d.out : d.in - e0.in) * bps(c);
    return [left, left + (d.out - d.in) * bps(c)];
  }
  // Move the start (which: "in") or the end ("out") of the cut to `t` seconds of the source: the edge it moves on the
  // timeline lands on the snap unit; the fades shrink when the clip gets shorter than them.
  function setEdge(c, d, which, t) {
    const e0 = editOf(c), u = bps(c);
    if (which === "in") {
      t = d.reversed ? e0.in + (c.end - snapTo(c.end - (t - e0.in) * u)) / u : e0.in + (snapTo(c.start + (t - e0.in) * u) - c.start) / u;
      d.in = r6(clamp(t, 0, d.out - MIN_S));
    } else {
      t = d.reversed ? e0.out - (snapTo(c.start - (t - e0.out) * u) - c.start) / u : e0.out + (snapTo(c.end + (t - e0.out) * u) - c.end) / u;
      d.out = r6(clamp(t, d.in + MIN_S, d.secs));
    }
    const len = d.out - d.in, fades = d.fade_in + d.fade_out;
    if (fades > len) { d.fade_in = Math.floor(d.fade_in * len / fades * 1000) / 1000; d.fade_out = Math.floor(d.fade_out * len / fades * 1000) / 1000; }
    return d;
  }
  const dbText = (db) => (db === -Infinity ? "-inf dB" : `${db > 0 ? "+" : ""}${db.toFixed(1)} dB`);
  const volY = (db) => VOL_Y[0] + (DB[1] - clamp(db, DB[0], DB[1])) / (DB[1] - DB[0]) * (VOL_Y[1] - VOL_Y[0]);
  // Where the five grips are, in seconds of the source and percent of the height.
  function grips(d) {
    const y = volY(d.gain_db), fi = d.reversed ? d.out - d.fade_in : d.in + d.fade_in, fo = d.reversed ? d.in + d.fade_out : d.out - d.fade_out;
    return {start: [d.in, 100], end: [d.out, 100], fin: [fi, y], fout: [fo, y], vol: [(fi + fo) / 2, y]};
  }
  function handText(c, d, hand) {
    const [left, right] = edges(c, d);
    if (hand === "start") return `Start  ${where(d.reversed ? right : left)}`;
    if (hand === "end") return `End  ${where(d.reversed ? left : right)}`;
    if (hand === "fin") return `Fade in  fade ${d.fade_in.toFixed(2)} s`;
    if (hand === "fout") return `Fade out  fade ${d.fade_out.toFixed(2)} s`;
    return `Volume  ${dbText(d.gain_db)}`;
  }
  // The split point in beats: the tapped point, else Live's playhead when it is inside the clip, else the middle.
  function splitAt(c) {
    const d = editOf(c), st = app().S.state, cut = CG.sheet && CG.sheet.cut;
    let at = (c.start + c.end) / 2;
    if (cut !== null && cut !== undefined) at = snapInside(c, c.start + (d.reversed ? d.out - cut : cut - d.in) * bps());
    else if (st && st.pos > c.start && st.pos < c.end) at = st.pos;
    const least = MIN_S * bps();
    return at > c.start + least && at < c.end - least ? r6(at) : null;
  }
  function snapInside(c, beat) { const s = snapTo(beat); return s > c.start + 1e-3 && s < c.end - 1e-3 ? s : beat; }
  // Put the picture where the cut `d` is: the lit part, the envelope (fades and volume), the grips, the words.
  function placeSheet() {
    const box = $("#cs-wave"), c = selClip();
    if (!box || !c) return;
    const d = cur(), X = (t) => t / d.secs * 100, g = grips(d), y = g.vol[1];
    const lit = box.querySelector("#cs-lit"), env = box.querySelector("#cs-env");
    lit.setAttribute("x", (X(d.in) * 10).toFixed(2)); lit.setAttribute("width", Math.max(0, (X(d.out) - X(d.in)) * 10).toFixed(2));
    const xa = X(d.in) * 10, xb = X(d.out) * 10, L = (d.reversed ? d.fade_out : d.fade_in) / d.secs * 1000, R = (d.reversed ? d.fade_in : d.fade_out) / d.secs * 1000;
    const pts = [];
    for (let k = 0; k <= 8; k++) pts.push(`${(xa + L * k / 8).toFixed(1)},${(100 - (100 - y) * (0.5 - 0.5 * Math.cos(Math.PI * k / 8))).toFixed(1)}`);
    for (let k = 8; k >= 0; k--) pts.push(`${(xb - R * k / 8).toFixed(1)},${(100 - (100 - y) * (0.5 - 0.5 * Math.cos(Math.PI * k / 8))).toFixed(1)}`);
    env.setAttribute("d", "M" + pts.join("L"));
    box.querySelector("#cs-sl").style.width = `${X(d.in).toFixed(3)}%`;
    box.querySelector("#cs-sr").style.left = `${X(d.out).toFixed(3)}%`;
    for (const el of box.querySelectorAll(".cs-g")) {
      const at = g[el.dataset.h];
      el.style.left = `${X(at[0]).toFixed(3)}%`; el.style.top = `${at[1].toFixed(2)}%`;
      el.classList.toggle("on", CG.sheet.hand === el.dataset.h);
    }
    const cut = box.querySelector("#cs-cut"), at = CG.sheet.cut;
    cut.hidden = at === null || at === undefined || at <= d.in || at >= d.out;
    if (!cut.hidden) cut.style.left = `${X(at).toFixed(3)}%`;
    const val = $("#cs-val");
    if (val) val.textContent = handText(c, d, CG.sheet.hand);
    const len = $("#cs-len");
    if (len) len.textContent = `${(d.out - d.in).toFixed(2)} s${d.reversed ? " reversed" : ""}`;
  }
  function sheetWaveHtml(c) {
    const p = CG.peaks[sourceOf(c)], list = p && p.peaks && p.peaks.length ? p.peaks : null;
    let path = "";
    if (list) {
      const n = list.length, sx = 1000 / (n - 1 || 1);
      const top = list.map((x, i) => `${(i * sx).toFixed(1)},${(50 - x[1] * 46).toFixed(1)}`), bot = list.map((x, i) => `${((n - 1 - i) * sx).toFixed(1)},${(50 - list[n - 1 - i][0] * 46).toFixed(1)}`);
      path = `M${top.join("L")}L${bot.join("L")}Z`;
    }
    const grip = ([h, name]) => `<i class="cs-g ${h === "start" || h === "end" ? "edge" : h === "vol" ? "vol" : "fade"}" data-h="${h}" title="${name}"></i>`;
    return `<div id="cs-wave" role="group" aria-label="The clip's sound: drag its start, end, fades and volume">
      <svg viewBox="0 0 1000 100" preserveAspectRatio="none" aria-hidden="true"><defs><clipPath id="cs-clip"><rect id="cs-lit" x="0" y="0" width="1000" height="100"/></clipPath></defs>
        <path class="all" d="${path}"/><path class="lit" d="${path}" clip-path="url(#cs-clip)"/><path id="cs-env" d="" vector-effect="non-scaling-stroke"/></svg>
      <i id="cs-sl" class="cs-shade"></i><i id="cs-sr" class="cs-shade"></i><i id="cs-cut" hidden></i>${HANDS.map(grip).join("")}</div>`;
  }
  function clipTabHtml(c) {
    const d = editOf(c), hand = CG.sheet.hand;
    const hk = ([h, name]) => `<button class="key sm ${hand === h ? "on" : ""}" type="button" data-cg="hand" data-v="${h}" aria-pressed="${hand === h}" aria-label="${name}">${ICON[h]}</button>`;
    return `${sheetWaveHtml(c)}<div class="cs-line"><span id="cs-val" role="status"></span><span id="cs-len"></span></div>
      <div id="cs-jog" role="slider" aria-label="Scrub active edit handle; slide up for finer steps" aria-valuetext="${esc(handText(c, d, hand))}"><i id="cs-jog-k" style="background-position:${Math.round(CG.jogK)}px 0"></i><span id="cs-jog-cue">slide · ↑ fine · ↓ fast</span></div>
      <div class="cs-low"><div class="cg-row"><div class="seg" id="cs-hands" role="group" aria-label="What the step keys move">${HANDS.map(hk).join("")}</div>
          <button class="key sm" type="button" data-cg="step" data-by="-1" aria-label="A step less"><svg class="back" width="18" height="18" aria-hidden="true"><use href="#i-more"/></svg></button>
          <button class="key sm" type="button" data-cg="step" data-by="1" aria-label="A step more">${icon("more")}</button></div>
        <div class="cg-row cs-keys"><button class="key sm" type="button" data-cg="split" aria-label="Split the clip" ${splitAt(c) === null ? "disabled" : ""}>${ICON.split}<span class="kt">Split</span></button>
          <button class="key sm" type="button" data-cg="dup" aria-label="Duplicate the clip">${ICON.dup}<span class="kt">Copy</span></button>
          <button class="key sm ${d.reversed ? "on" : ""}" type="button" data-cg="reverse" aria-pressed="${d.reversed}" aria-label="Reverse the clip">${ICON.rev}<span class="kt">Reverse</span></button>
          <button class="key sm" type="button" data-cg="delete" aria-label="Delete this clip">${icon("erase")}<span class="kt">Delete</span></button></div></div>`;
  }
  const moves = () => (CG.data && CG.data.moves) || [];
  const fxPer = () => (window.innerHeight >= 780 && $("#song").clientWidth >= 560 ? 4 : 3);  // effect rows on a page of the sheet
  const fxOf = (lane, m) => (lane.fx && lane.fx[m.id]) || {amount: m.off, character: null, on: false};
  const charOf = (lane, m) => { const f = fxOf(lane, m), kept = CG.chars[`${lane.index}/${m.id}`]; return (f.on && f.character) || kept || f.character || (m.characters[0] && m.characters[0].id) || null; };
  const amountText = (m, a) => (Math.abs(a - m.off) < 1e-9 ? "off" : m.bipolar ? `${a > 50 ? "+" : ""}${Math.round((a - 50) * 2)}%` : `${Math.round(a)}%`);
  function fxTabHtml(c, lane) {
    const others = lane.clips.length - 1, role = lane.role;
    const free = lanes().some((l) => l.role === role && !l.clips.length);
    const why = !others ? "only this clip" : `with ${others} more clip${others === 1 ? "" : "s"}${free ? "" : `, no empty ${role} lane`}`;
    const per = fxPer(), pages = Math.max(1, Math.ceil(moves().length / per));
    CG.sheet.page = clamp(CG.sheet.page || 0, 0, pages - 1);
    const rows = moves().slice(CG.sheet.page * per, CG.sheet.page * per + per).map((m) => {
      const f = fxOf(lane, m), ch = charOf(lane, m), quiet = !f.on || Math.abs(f.amount - m.off) < 1e-9;
      const keys = m.characters.map((k) => `<button class="key sm ${ch === k.id ? "on" : ""}" type="button" data-cg="char" data-move="${m.id}" data-v="${k.id}" aria-pressed="${ch === k.id}" aria-label="${esc(m.name)} ${esc(k.name)}">${esc(k.name)}</button>`).join("");
      return `<div class="fx-row ${quiet ? "quiet" : ""}" data-move="${m.id}"><span class="fx-n">${esc(m.name)}</span>${keys ? `<div class="seg" role="group" aria-label="${esc(m.name)} character">${keys}</div>` : ""}
        <input type="range" min="0" max="100" step="1" value="${Math.round(quiet ? m.off : f.amount)}" data-move="${m.id}" aria-label="${esc(m.name)} amount"><span class="fx-v">${amountText(m, quiet ? m.off : f.amount)}</span></div>`;
    }).join("");
    const pager = pages > 1 ? `<button class="key sm" type="button" data-cg="fxpage" data-by="-1" aria-label="Effects before" ${CG.sheet.page <= 0 ? "disabled" : ""}><svg class="back" width="18" height="18" aria-hidden="true"><use href="#i-more"/></svg></button>
      <button class="key sm" type="button" data-cg="fxpage" data-by="1" aria-label="Effects after" ${CG.sheet.page >= pages - 1 ? "disabled" : ""}>${icon("more")}</button>` : "";
    return `<div class="cg-row cs-lane"><span class="sn"><b id="cs-lanename">${esc(lane.name)}</b><span class="cg-pos" id="cs-share">${why}</span></span><span class="sp"></span>
        <button class="key sm" type="button" data-cg="own" aria-label="Move the clip to a lane of its own" ${others && free ? "" : "disabled"}>${ICON.own}<span class="kt">Own lane</span></button>${pager}</div>
      <div id="cs-fx" data-page="${CG.sheet.page}">${rows}</div>`;
  }
  // ---- warp ---------------------------------------------------------------------------------------------------------
  const WARP_MODES = [["beats", "Beats"], ["tones", "Tones"], ["complex", "Complex"], ["repitch", "Re-pitch"]];
  const MIN_BEATS = 0.25;  // the shortest a stretch leaves a clip
  const lenText = (beats) => { const bars = Math.floor(beats / per() + 1e-9), rest = +(beats - bars * per()).toFixed(2); return `${bars ? `${bars} bar${bars === 1 ? "" : "s"}` : ""}${bars && rest ? " " : ""}${rest || !bars ? `${rest} beat${rest === 1 ? "" : "s"}` : ""}`; };
  // The file the clip plays, in seconds (Live says; else by its length at its rate).
  const fileSecs = (c) => c.seconds || (c.end - c.start) / bps(c);
  // The beats the strip shows: half as much again as the clip, in whole bars; it stays while a hand stretches.
  function warpSpan(c) {
    const key = `${CG.sel.track}@${c.start}`, len = c.end - c.start;
    if (!CG.sheet.span || CG.sheet.span.key !== key || len > CG.sheet.span.beats || len < CG.sheet.span.beats / 4)
      CG.sheet.span = {key, beats: Math.max(per(), Math.ceil(len * 1.5 / per()) * per())};
    return CG.sheet.span.beats;
  }
  function warpText(c, beats) {
    const bpm = beats * 60 / fileSecs(c);
    return [c.warping || CG.sheet.stretch ? `Sound ${bpm.toFixed(1)} BPM` : "Not warped", lenText(beats)];
  }
  function warpTabHtml(c) {
    const span = warpSpan(c), len = c.end - c.start, w = (len / span * 100).toFixed(3), [a, b] = warpText(c, len);
    const mk = ([v, name]) => `<button class="key sm ${c.warping && c.warp_mode === v ? "on" : ""}" type="button" data-cg="wmode" data-v="${v}" aria-pressed="${c.warping && c.warp_mode === v}">${name}</button>`;
    const back = `<svg class="back" width="18" height="18" aria-hidden="true"><use href="#i-more"/></svg>`;
    return `<div id="cw-strip" class="${c.warping ? "on" : ""}" role="group" aria-label="The clip's sound over the song's beats: drag its end to stretch it" style="--beat:${(100 / span).toFixed(4)}%;--bar:${(100 * per() / span).toFixed(4)}%">
        <div id="cw-wave" style="width:${w}%;${c.color ? `--c:${esc(c.color)}` : ""}">${wave(c)}</div><i id="cw-grip" style="left:${w}%"></i></div>
      <div class="cs-line"><span id="cw-bpm" role="status">${a}</span><span id="cw-len">${b}</span></div>
      <div class="cs-low"><div class="cg-row cw-keys">
          <button class="key sm ${c.warping ? "on" : ""}" type="button" data-cg="warp" aria-pressed="${!!c.warping}" aria-label="Warp">${icon("power")}</button>
          <button class="key sm" type="button" data-cg="wauto" aria-label="Find the sound's tempo">Auto</button>
          <button class="key sm" type="button" data-cg="wtimes" data-v="0.5" aria-label="Half the sound's tempo: half as long">÷2</button>
          <button class="key sm" type="button" data-cg="wtimes" data-v="2" aria-label="Double the sound's tempo: twice as long">×2</button>
          <button class="key sm" type="button" data-cg="wstep" data-by="-1" aria-label="A step shorter">${back}</button>
          <button class="key sm" type="button" data-cg="wstep" data-by="1" aria-label="A step longer">${icon("more")}</button></div>
        <div class="cg-row"><div class="seg" id="cw-modes" role="group" aria-label="Warp mode">${WARP_MODES.map(mk).join("")}</div></div></div>`;
  }
  // One collage.warp of the chosen clip, shown at once where its new length is known.
  async function warp(args, beats) {
    const c = selClip(), track = CG.sel && CG.sel.track;
    if (!c) return;
    CG.offer = null; CG.busy++;
    if (beats) Object.assign(c, {end: c.start + beats, bpm: beats * 60 / fileSecs(c), warping: true, pending: true});
    else c.pending = true;
    CG.html = ""; render();
    let r;
    try { r = await app().command("collage.warp", {track, start: c.start, ...args}); } finally { CG.busy--; }
    if (r.ok && r.body.auto && !r.body.auto.sure) app().toast(`No clear beat: ${r.body.auto.bpm.toFixed(1)} BPM is a guess`);
    CG.stale = false;
    await load();
  }
  function warpStep(by) {
    const c = selClip();
    if (!c) return;
    const step = unit() || 0.05, end = unit() ? Math.round((c.end + by * step) / step) * step : c.end + by * step;
    const beats = r6(Math.max(MIN_BEATS, end - c.start));
    if (Math.abs(beats - (c.end - c.start)) > 1e-6 || !c.warping) warp({beats}, beats);
  }
  function warpTimes(times) {
    const c = selClip();
    if (c) warp(c.warping ? {times} : {beats: r6((c.end - c.start) * times)}, (c.end - c.start) * times);
  }
  async function clickKey() {
    const on = !CG.data.metronome;
    CG.data.metronome = on; CG.html = ""; render();
    CG.busy++;  // a read in the air would put the key back as it was: it is dropped, and the lanes are read again
    try { await app().command("collage.metronome", {on}); } finally { CG.busy--; }
    CG.stale = false;
    await load();
  }

  function sheetHtml() {
    const c = selClip(), lane = laneOf(CG.sel.track), tab = CG.sheet.tab;
    const tk = (v, name) => `<button class="key sm ${tab === v ? "on" : ""}" type="button" data-cg="tab" data-v="${v}" aria-pressed="${tab === v}">${name}</button>`;
    return `<div id="cg-sheet" role="group" aria-label="The chosen clip" data-tab="${tab}"><div class="cg-row cs-top"><div class="seg" id="cs-tabs" role="group" aria-label="The sheet's part">${tk("clip", "Clip")}${tk("warp", "Warp")}${tk("fx", "Effects")}</div>
        <span class="sn">${c.color || lane.color ? `<i class="cd" style="background:${esc(c.color || lane.color)}"></i>` : ""}<b>${esc(c.name || "Clip")}</b></span><span class="sp"></span>
        <button class="key sm" type="button" data-cg="sheet-close" aria-label="Close the sheet">${icon("x")}</button></div>
      ${tab === "fx" ? fxTabHtml(c, lane) : tab === "warp" ? warpTabHtml(c) : clipTabHtml(c)}</div>`;
  }
  function trayHtml() {
    const chips = CG.tray.map((s) => {
      const colour = roleColour(s.role);
      return `<button class="key sm cg-chip ${CG.pick === s.id ? "on" : ""}" type="button" data-cg="sound" data-id="${esc(s.id)}" aria-pressed="${CG.pick === s.id}" aria-label="${esc(s.name)}${s.role ? ", " + esc(s.role) : ""}">${colour ? `<i class="cd" style="background:${esc(colour)}"></i>` : `<i class="cd none"></i>`}<span class="nm">${esc(s.name)}</span>${s.seconds ? `<span class="ln">${lengthText(s.seconds)}</span>` : ""}</button>`;
    }).join("");
    return `<div class="cg-tray" id="cg-tray" role="group" aria-label="Tray"><button class="key sm" type="button" data-cg="tray" data-by="-1" aria-label="Sounds before"><svg class="back" width="18" height="18" aria-hidden="true"><use href="#i-more"/></svg></button><div class="cg-chips" id="cg-chips">${chips}</div><button class="key sm" type="button" data-cg="tray" data-by="1" aria-label="Sounds after">${icon("more")}</button></div>`;
  }
  const padOn = () => !!(CG.pad && !CG.offer && !sheetOn() && selClip());
  function padReadout(c, lane, d) {
    if (CG.padMode === "move") return [`${lane ? lane.name : "Lane"} · ${where(c.start)}`, "drag x: time · y: lane"];
    if (CG.padMode === "trim") return [`${(d.out - d.in).toFixed(2)} s · ${where(c.start)}`, "left half: start · right half: end"];
    return [`${dbText(d.gain_db)} · fade ${d.fade_in.toFixed(2)} / ${d.fade_out.toFixed(2)} s`, "y: volume · x left/right: fades"];
  }
  function padHtml() {
    const c = selClip(), lane = laneOf(CG.sel.track), d = editOf(c), [val, hint] = padReadout(c, lane, d);
    const pm = (v, label) => `<button class="key sm ${CG.padMode === v ? "on" : ""}" type="button" data-cg="pmode" data-v="${v}" aria-pressed="${CG.padMode === v}">${label}</button>`;
    return `<div id="cg-padbox" role="group" aria-label="Slide pad">
      <div class="cg-row cg-prow"><div class="seg" id="cg-pmodes" role="group" aria-label="Pad mode">${pm("move", "Move")}${pm("trim", "Trim")}${pm("env", "Env")}</div><span class="sp"></span>
        <button class="key sm cg-16 ${CG.snap === "16th" ? "on" : ""}" type="button" data-cg="snap" data-v="16th" aria-pressed="${CG.snap === "16th"}" aria-label="Snap to sixteenths">1/16</button>
        <button class="key sm cg-16 ${CG.padFine ? "on" : ""}" type="button" data-cg="pfine" aria-pressed="${!!CG.padFine}" aria-label="Quarter-speed precision">1:4</button>
        <button class="key sm" type="button" data-cg="pad" aria-label="Close slide pad">${icon("x")}</button></div>
      <div id="cg-pad" role="application" aria-label="Relative drag pad for the chosen clip"><i id="cg-pdot" hidden></i><span id="cg-pval" role="status">${esc(val)}</span><span id="cg-phint">${hint}</span></div></div>`;
  }
  function render() {
    if (!CG.open) return;
    if (window.zpktMoves && window.zpktMoves.shown()) return window.zpktMoves.render();  // Moves is in the collage's place (shell/moves.js)
    const box = $("#song");
    if (!CG.data) { if (!$("#collage")) box.innerHTML = '<div id="collage"><div class="tag">Reading the collage…</div></div>'; return; }
    CG.from = Math.max(1, Math.min(CG.from, total() - viewBars() + 1));
    const chosen = !!(CG.offer || (CG.sel && clipAt(CG.sel.track, CG.sel.start))), sheet = sheetOn(), pad = padOn();
    const html = `<div id="collage" class="${chosen ? "chosen" : ""} ${sheet ? "cs-open" : ""} ${pad ? "cg-pad-open" : ""}" data-snap="${CG.snap}" data-zoom="${CG.zoom}">${headHtml()}<div id="cg-grid" class="${CG.pick ? "placing" : ""}">${rulerHtml()}<div id="cg-roles">${rolesHtml()}</div><div id="cg-sguide" hidden></div><div id="cg-head" hidden></div></div>
      ${sheet ? sheetHtml() : `<div id="cg-sel" class="${CG.offer ? "offer" : ""}" role="group" aria-label="The chosen clip">${selHtml()}</div>${pad ? padHtml() : trayHtml()}`}</div>`;
    if (html !== CG.html || !$("#collage")) { box.innerHTML = html; CG.html = html; box.__song = null; box.__st = null; }
    fitTray(); placeSheet(); live();
  }
  // As many tray sounds as the width holds; the rest are a page away.
  function fitTray() {
    const box = $("#cg-chips"), tray = $("#cg-tray");
    if (!box || !tray) return;
    const chips = [...box.children], back = tray.querySelector('[data-by="-1"]'), on = tray.querySelector('[data-by="1"]');
    chips.forEach((c) => { c.hidden = false; });
    const width = box.clientWidth, pages = [[]];
    let used = 0;
    for (const c of chips) {
      const w = c.offsetWidth + 6;
      if (used + w > width + 6 && pages[pages.length - 1].length) { pages.push([]); used = 0; }
      pages[pages.length - 1].push(c); used += w;
    }
    CG.trayAt = Math.max(0, Math.min(pages.length - 1, CG.trayAt));
    pages.forEach((p, k) => p.forEach((c) => { c.hidden = k !== CG.trayAt; }));
    back.disabled = CG.trayAt === 0; on.disabled = CG.trayAt >= pages.length - 1;
    back.hidden = on.hidden = pages.length < 2;
  }
  // Is Live looping exactly the bars in view?
  function looped() {
    const st = app().S.state, sp = st && st.loop_span;
    return !!(st && st.loop && st.loop !== "off" && sp && Math.abs(sp[0] - v0()) < 1e-6 && Math.abs(sp[1] - vb()) < 1e-6);
  }
  // Live's playhead and loop over the bars in view.
  function live() {
    const box = $("#collage");
    if (window.zpktMoves) window.zpktMoves.live();
    if (!box || !CG.open) return;
    const st = app().S.state, head = $("#cg-head"), lp = $("#cg-loop"), key = $("#cg-loopkey");
    if (head && st) {
      const frac = (st.pos - v0()) / vb();
      head.hidden = !(frac >= 0 && frac <= 1);
      head.style.left = `calc(var(--lnw) + (100% - var(--lnw)) * ${Math.max(0, Math.min(1, frac)).toFixed(4)})`;
    }
    if (lp) {
      const lb = app().loopBars(), a = lb ? Math.max(lb[0], CG.from) : 0, b = lb ? Math.min(lb[1], CG.from + viewBars() - 1) : -1;
      const text = lb && a <= b ? `<i class="lp" style="left:${pct((a - 1) * per())}%;width:${((b - a + 1) * per() / vb() * 100).toFixed(3)}%"></i>` : "";
      if (lp.innerHTML !== text) lp.innerHTML = text;
    }
    if (key) { const on = looped(); key.classList.toggle("on", on); key.setAttribute("aria-pressed", String(on)); }
  }

  // ---- changes -----------------------------------------------------------------------------------------------------
  // One change: shown at once (`show` changes CG.data), sent, then Live's answer is taken; a refusal reads the lanes
  // again, which puts the clip back. A 409 offers the role's other sub-lanes where the clip would be free.
  async function change(kind, args, show, offer) {
    CG.offer = null;
    show(); render();
    CG.busy++;
    let r;
    try { r = await app().command(kind, args); } finally { CG.busy--; }
    if (r.ok && r.body.clip && kind !== "collage.delete") CG.sel = {track: laneIndexOf(r.body.clip.id), start: r.body.clip.start};
    if (!r.ok && offer && r.body && r.body.blocked) CG.offer = offerFor(offer);
    if (CG.sheet) CG.sheet.draft = null;
    CG.stale = false;
    await load();
  }
  const laneIndexOf = (id) => +String(id).split("@")[0];
  // The other sub-lanes of the role where [start, start + length) is free.
  function offerFor(o) {
    const role = laneOf(o.track) ? laneOf(o.track).role : null;
    const free = lanes().filter((l) => l.role === role && l.index !== o.track && !l.clips.some((c) => !(o.skip && c === o.skip) && c.start < o.at + o.length - 1e-4 && c.end > o.at + 1e-4));
    return free.length ? {lanes: free.map((l) => ({index: l.index, name: l.name})), kind: o.kind, args: o.args} : null;
  }
  function moveClip(track, start, to, toTrack) {
    const c = clipAt(track, start);
    if (!c) return;
    to = Math.max(0, to);
    if (Math.abs(to - start) < 1e-9 && toTrack === track) return render();
    const len = c.end - c.start, args = {track, start, to, ...(toTrack !== track ? {to_track: toTrack} : {})};
    change("collage.move", args, () => {
      laneOf(track).clips = laneOf(track).clips.filter((x) => x !== c);
      const moved = {...c, start: to, end: to + len, pending: true};
      laneOf(toTrack).clips.push(moved);
      CG.sel = {track: toTrack, start: to};
    }, {kind: "move", track: toTrack, at: to, length: len, args});
  }
  function place(track, at) {
    const s = soundOf(CG.pick);
    if (!s) return;
    const len = (s.seconds || 0) * tempo() / 60, args = {track, sound: s.id, at};
    change("collage.add", args, () => {
      laneOf(track).clips.push({start: at, end: at + len, name: s.name, file: s.file, warping: false, loop_start: 0, loop_end: s.seconds || 0, color: "", muted: false, pending: true});
    }, {kind: "add", track, at, length: len, args});
  }
  function nudge(by) {
    const c = CG.sel && clipAt(CG.sel.track, CG.sel.start);
    if (!c) return;
    const step = unit() || SMOOTH_S * tempo() / 60;
    moveClip(CG.sel.track, c.start, Math.round((c.start + by * step) * 1e6) / 1e6, CG.sel.track);
  }
  function remove() {
    const c = CG.sel && clipAt(CG.sel.track, CG.sel.start), track = CG.sel && CG.sel.track;
    if (!c) return;
    change("collage.delete", {track, start: c.start}, () => { laneOf(track).clips = laneOf(track).clips.filter((x) => x !== c); CG.sel = null; CG.sheet = null; CG.pad = false; });
  }
  function takeOffer(track) {
    const o = CG.offer;
    if (!o) return;
    CG.offer = null;
    if (o.kind === "add") { CG.pick = o.args.sound; return place(track, o.args.at); }
    if (o.kind === "duplicate") return duplicate(track, o.args);
    moveClip(o.args.track, o.args.start, o.args.to, track);
  }

  // ---- the sheet's changes -------------------------------------------------------------------------------------------
  // Send the cut `d` of the chosen clip: one collage.edit with what changed, shown at once.
  function commit(d) {
    const c = selClip(), track = CG.sel.track;
    if (!c) return;
    const e0 = editOf(c), args = {track, start: c.start};
    for (const k of ["in", "out", "fade_in", "fade_out"]) if (Math.abs(d[k] - e0[k]) > 1e-6) args[k] = r6(d[k]);
    if (d.reversed !== e0.reversed) args.reversed = d.reversed;
    if (d.gain_db !== e0.gain_db && d.gain_db !== -Infinity) args.gain_db = Math.round(d.gain_db * 10) / 10;
    if (CG.sheet) CG.sheet.draft = null;
    if (Object.keys(args).length === 2) return render();
    const [left, right] = edges(c, d);
    change("collage.edit", args, () => {
      Object.assign(c, {start: Math.max(0, left), end: right, gain_db: d.gain_db === -Infinity ? null : d.gain_db, pending: true,
                        edit: {...(c.edit || {}), source: sourceOf(c), in: d.in, out: d.out, fade_in: d.fade_in, fade_out: d.fade_out, reversed: d.reversed, source_seconds: d.secs}});
      CG.sel = {track, start: c.start};
    });
  }
  // A step of the handle in hand: the snap unit for the start and the end (10 ms when smooth), 10 ms for a fade,
  // half a decibel for the volume.
  function stepHand(by) {
    const c = selClip();
    if (!c) return;
    const d = {...editOf(c)}, hand = CG.sheet.hand, len = d.out - d.in;
    const dt = unit() ? unit() / bps() : SMOOTH_S;
    if (hand === "start") setEdge(c, d, "in", d.in + by * dt);
    else if (hand === "end") setEdge(c, d, "out", d.out + by * dt);
    else if (hand === "fin") d.fade_in = r6(clamp(Math.round((d.fade_in + by * SMOOTH_S) * 100) / 100, 0, len - d.fade_out));
    else if (hand === "fout") d.fade_out = r6(clamp(Math.round((d.fade_out + by * SMOOTH_S) * 100) / 100, 0, len - d.fade_in));
    else d.gain_db = d.gain_db === -Infinity ? DB[0] : clamp(Math.round((d.gain_db + by * 0.5) * 2) / 2, DB[0], DB[1]);
    commit(d);
  }
  function split() {
    const c = selClip(), track = CG.sel && CG.sel.track, at = c && splitAt(c);
    if (!c || at === null) return;
    const d = editOf(c), t = (at - c.start) / bps(c);
    CG.sheet.cut = null;
    change("collage.split", {track, start: c.start, at}, () => {
      const one = d.reversed ? {in: d.out - t} : {out: d.in + t}, two = d.reversed ? {out: d.out - t} : {in: d.in + t};
      const right = {...c, start: at, pending: true, edit: {...c.edit, ...two, fade_in: 0}};
      Object.assign(c, {end: at, pending: true, edit: {...c.edit, ...one, fade_out: 0}});
      laneOf(track).clips.push(right);
    });
  }
  function duplicate(toTrack, was) {
    const c = was ? clipAt(was.track, was.start) : selClip(), track = was ? was.track : CG.sel && CG.sel.track;
    if (!c) return;
    const dest = toTrack === undefined ? track : toTrack, len = c.end - c.start, args = {track, start: c.start, ...(dest !== track ? {to_track: dest} : {})};
    change("collage.duplicate", args, () => { laneOf(dest).clips.push({...c, start: c.end, end: c.end + len, pending: true}); },
           {kind: "duplicate", track: dest, at: c.end, length: len, args: {track, start: c.start}});
  }
  function reverse() { const c = selClip(); if (c) commit({...editOf(c), reversed: !editOf(c).reversed}); }
  function ownLane() {
    const c = selClip(), track = CG.sel && CG.sel.track, from = c && laneOf(track);
    const free = from && lanes().find((l) => l.role === from.role && !l.clips.length);
    if (!c || !free) return;
    change("collage.own_lane", {track, start: c.start}, () => {
      from.clips = from.clips.filter((x) => x !== c);
      free.clips.push({...c, pending: true});
      CG.sel = {track: free.index, start: c.start};
    });
  }
  // One move of the chosen clip's lane: its amount and its character, as one collage.fx.
  function setFx(id, amount, character) {
    const lane = CG.sel && laneOf(CG.sel.track), m = moves().find((x) => x.id === id);
    if (!lane || !m) return;
    const ch = character || charOf(lane, m);
    if (ch) CG.chars[`${lane.index}/${m.id}`] = ch;
    change("collage.fx", {track: lane.index, move: id, amount, ...(ch ? {character: ch} : {})}, () => {
      lane.fx = {...(lane.fx || {}), [id]: {amount, character: ch, on: Math.abs(amount - m.off) > 1e-9}};
    });
  }
  document.addEventListener("input", (e) => {
    const t = e.target;
    if (!t.matches || !t.matches("#cs-fx input[type=range]")) return;
    const m = moves().find((x) => x.id === t.dataset.move), row = t.closest(".fx-row");
    if (m && row) { row.querySelector(".fx-v").textContent = amountText(m, +t.value); row.classList.toggle("quiet", Math.abs(+t.value - m.off) < 1e-9); }
  });
  document.addEventListener("change", (e) => {
    const t = e.target;
    if (t.matches && t.matches("#cs-fx input[type=range]")) setFx(t.dataset.move, +t.value);
  });

  // ---- the loop ----------------------------------------------------------------------------------------------------
  async function loopKey() {
    const st = app().S.state;
    if (looped()) {
      const was = CG.loopWas || {on: false, start: st.loop_span[0], length: st.loop_span[1]};
      CG.loopWas = null; CG.looping = false;
      return app().command("steps.loop", {was});
    }
    CG.looping = true;
    const r = await app().command("steps.loop", {bar: CG.from, bars: viewBars()});
    if (r.ok && !CG.loopWas) CG.loopWas = r.body.was;
    else if (!r.ok) CG.looping = false;
  }
  function viewMoved() {
    CG.html = ""; render();
    if (CG.looping) app().command("steps.loop", {bar: CG.from, bars: viewBars()}, undefined, true);  // the loop follows the view
  }

  // ---- in and out --------------------------------------------------------------------------------------------------
  function key() {
    return CG.has && !CG.open ? `<button class="key sm" type="button" data-cg="open" aria-label="Collage">${icon("collage")}Collage</button>` : "";
  }
  function startBar() {
    // where the collage is: its first clip, else bar 1 (Live's loop and playhead may be anywhere in a new set)
    const starts = (CG.data ? CG.data.lanes : []).flatMap(l => l.clips.map(c => c.start));
    const bar = starts.length ? Math.floor(Math.min(...starts) / per()) + 1 : 1;
    return CG.zoom ? Math.max(1, Math.floor((bar - 1) / CG.zoom) * CG.zoom + 1) : 1;
  }
  async function setLength(bars) {
    bars = Math.round(clamp(bars, minClipBars(), 512));
    if (CG.data && CG.data.bars === bars && CG.data.target_bars === bars) return;
    CG.busy++;
    if (CG.data) { CG.data.bars = bars; CG.data.target_bars = bars; }
    CG.html = ""; render();
    try { await app().command("collage.length", {bars}); } finally { CG.busy--; }
    CG.stale = false;
    await load();
  }
  function stepLength(by) {
    const curBars = total(), step = curBars >= 64 ? 16 : curBars >= 16 ? 8 : 4;
    const next = by > 0 ? Math.floor(curBars / step) * step + step : Math.ceil(curBars / step) * step - step;
    setLength(Math.max(minClipBars(), next));
  }
  function cycleLength() {
    const curBars = total(), next = LEN_PRESETS.find((n) => n > curBars);
    setLength(next || Math.max(minClipBars(), LEN_PRESETS[0]));
  }
  function open() {
    if (window.zpktSteps && window.zpktSteps.shown()) window.zpktSteps.close();
    Object.assign(CG, {open: true, sel: null, offer: null, sheet: null, pad: false, html: "", looping: false, loopWas: null, from: startBar()});
    render(); load(); loadTray();
  }
  function close() {
    if (CG.loopWas) app().command("steps.loop", {was: CG.loopWas}, undefined, true);
    Object.assign(CG, {open: false, sel: null, pick: null, offer: null, sheet: null, pad: false, loopWas: null, looping: false, html: ""});
    $("#song").innerHTML = ""; $("#song").__song = null;
    if (app().S.song.stale) { app().S.song.stale = false; app().readSong(); }  // clips changed while Collage showed
    else app().renderSong();
  }
  function click(t) {
    const what = t.dataset.cg;
    if (!what) return false;
    if (what === "open") open();
    else if (what === "close") close();
    else if (what === "snap") { CG.snap = t.dataset.v === "16th" && CG.snap === "16th" ? "beat" : t.dataset.v; store("zpkt.collage.snap", CG.snap); render(); }
    else if (what === "zoom") { CG.zoom = +t.dataset.v; store("zpkt.collage.zoom", String(CG.zoom)); CG.from = CG.zoom ? Math.floor((CG.from - 1) / CG.zoom) * CG.zoom + 1 : 1; viewMoved(); }
    else if (what === "pan") { CG.from = Math.max(1, CG.from + (+t.dataset.by) * Math.max(1, viewBars() / 2)); viewMoved(); }
    else if (what === "loop") loopKey();
    else if (what === "sound") { CG.pick = CG.pick === t.dataset.id ? null : t.dataset.id; CG.sel = null; CG.offer = null; CG.sheet = null; CG.pad = false; render(); }
    else if (what === "pad") { if (selClip()) { CG.pad = !CG.pad; CG.sheet = null; CG.pick = null; render(); } }
    else if (what === "pmode") { CG.padMode = t.dataset.v; render(); }
    else if (what === "pfine") { CG.padFine = !CG.padFine; render(); }
    else if (what === "len") stepLength(+t.dataset.by);
    else if (what === "lencycle") cycleLength();
    else if (what === "edit") openSheet();
    else if (what === "sheet-close") { CG.sheet = null; render(); }
    else if (what === "tab") { CG.sheet.tab = t.dataset.v; CG.sheet.draft = null; render(); }
    else if (what === "hand") { CG.sheet.hand = t.dataset.v; render(); }
    else if (what === "step") stepHand(+t.dataset.by);
    else if (what === "split") split();
    else if (what === "dup") duplicate();
    else if (what === "reverse") reverse();
    else if (what === "own") ownLane();
    else if (what === "click") clickKey();
    else if (what === "warp") { const c = selClip(); if (c) warp({on: !c.warping}); }
    else if (what === "wauto") warp({bpm: "auto"});
    else if (what === "wtimes") warpTimes(+t.dataset.v);
    else if (what === "wstep") warpStep(+t.dataset.by);
    else if (what === "wmode") warp({mode: t.dataset.v, ...(selClip() && !selClip().warping ? {on: true} : {})});
    else if (what === "char") { const lane = laneOf(CG.sel.track), m = moves().find((x) => x.id === t.dataset.move); setFx(m.id, fxOf(lane, m).on ? fxOf(lane, m).amount : m.off, t.dataset.v); }
    else if (what === "fxpage") { CG.sheet.page = (CG.sheet.page || 0) + (+t.dataset.by); render(); }
    else if (what === "tray") { CG.trayAt += +t.dataset.by; fitTray(); }
    else if (what === "nudge") nudge(+t.dataset.by);
    else if (what === "delete") remove();
    else if (what === "offer") takeOffer(+t.dataset.track);
    else if (what === "unoffer") { CG.offer = null; render(); }
    return true;
  }

  function openSheet() {
    if (!selClip()) return;
    CG.sheet = {tab: (CG.sheet && CG.sheet.tab) || "clip", hand: "start", cut: null, draft: null, page: 0};
    CG.pad = false; CG.pick = null;
    render(); askPeaks();
  }

  // ---- hands on the lanes ------------------------------------------------------------------------------------------
  // A hand on a clip: a tap chooses it, a drag moves it (snapped, and to the lane under the hand). A hand on a lane:
  // a tap places the tray sound in hand there, else lets the chosen clip go. A hand on the ruler pans the view.
  let hand = null;
  const trackBox = () => $("#cg-roles .cg-tr");
  const beatAt = (x) => { const r = trackBox().getBoundingClientRect(); return v0() + (x - r.left) / r.width * vb(); };
  function trimTo(c, d, which, rawT, step, magnet) {
    const e0 = editOf(c), u = bps(c);
    const rawBeat = which === "in"
      ? (d.reversed ? c.end - (rawT - e0.in) * u : c.start + (rawT - e0.in) * u)
      : (d.reversed ? c.start + (e0.out - rawT) * u : c.end + (rawT - e0.out) * u);
    const res = magnet ? snapMagnet(rawBeat, 0, c, step) : {at: snapStep(rawBeat, step), guide: null};
    const t = which === "in"
      ? (d.reversed ? e0.in + (c.end - res.at) / u : e0.in + (res.at - c.start) / u)
      : (d.reversed ? e0.out - (res.at - c.start) / u : e0.out + (res.at - c.end) / u);
    let clamped;
    if (which === "in") { clamped = clamp(t, 0, d.out - MIN_S); d.in = r6(clamped); }
    else { clamped = clamp(t, d.in + MIN_S, d.secs); d.out = r6(clamped); }
    const len = d.out - d.in, fades = d.fade_in + d.fade_out;
    if (fades > len) { d.fade_in = Math.floor(d.fade_in * len / fades * 1000) / 1000; d.fade_out = Math.floor(d.fade_out * len / fades * 1000) / 1000; }
    return Math.abs(clamped - t) < 1e-4 ? res.guide : null;
  }
  const jogGear = (dy) => (dy < -44 ? {label: "fine", mult: 0.15, step: 0} : dy < -16 ? {label: "1/16", mult: 0.4, step: 0.25} : dy > 28 ? {label: "fast", mult: 2.5, step: unit()} : {label: "1×", mult: 1, step: unit()});
  const previewClip = (el, c, d) => {
    if (!el) return;
    const [left, right] = edges(c, d);
    el.style.left = `${pct(left)}%`;
    el.style.width = `${((right - left) / vb() * 100).toFixed(3)}%`;
  };
  document.addEventListener("pointerdown", (e) => {
    if (!CG.open || e.button > 0 || !e.target.closest) return;
    const clip = e.target.closest("#collage .cg-clip"), lane = e.target.closest("#collage .cg-lane"), rt = e.target.closest("#cg-rt");
    const wv = e.target.closest("#cs-wave"), ws = e.target.closest("#cw-strip"), jog = e.target.closest("#cs-jog"), pad = e.target.closest("#cg-pad");
    if (jog && sheetOn() && selClip()) {
      const c = selClip(), d = {...cur()}, h = CG.sheet.hand;
      const raw = h === "start" ? d.in : h === "end" ? d.out : h === "fin" ? d.fade_in : h === "fout" ? d.fade_out : (d.gain_db === -Infinity ? DB[0] : d.gain_db);
      hand = {kind: "cjog", el: jog, clipEl: $("#collage .cg-clip.sel"), h, c, d, raw, x: e.clientX, y: e.clientY, lastX: e.clientX, moved: false};
      try { jog.setPointerCapture(e.pointerId); } catch (_) {}
    } else if (pad && padOn() && selClip()) {
      const c = selClip(), r = pad.getBoundingClientRect(), tr = trackBox(), d = {...editOf(c)};
      const leftHalf = (e.clientX - r.left) < r.width / 2;
      const edge = (d.reversed ? !leftHalf : leftHalf) ? "in" : "out";
      const all = lanes(), laneIdx = all.findIndex((l) => l.index === CG.sel.track);
      hand = {kind: "pad", el: pad, clipEl: $("#collage .cg-clip.sel"), mode: CG.padMode, c, track: CG.sel.track, to: c.start, toTrack: CG.sel.track,
              laneIdx, r, trW: (tr && tr.getBoundingClientRect().width) || 300, d, leftHalf, edge,
              t0: edge === "in" ? d.in : d.out, db0: d.gain_db === -Infinity ? DB[0] : d.gain_db,
              f0: leftHalf ? d.fade_in : d.fade_out, x: e.clientX, y: e.clientY, moved: false};
      try { pad.setPointerCapture(e.pointerId); } catch (_) {}
    } else if (ws && selClip()) {
      // a hand on the warp strip: near the sound's right edge it takes the stretch grip
      const r = ws.getBoundingClientRect(), c = selClip(), span = warpSpan(c), edge = r.left + (c.end - c.start) / span * r.width;
      if (Math.abs(e.clientX - edge) > GRAB_PX * 1.5) return;
      hand = {kind: "warp", x: e.clientX, y: e.clientY, moved: false, r, c, span, beats: c.end - c.start};
    } else if (wv && selClip()) {
      // a hand on the sheet's waveform: the nearest grip within reach, else the volume line, else a tap (the split point)
      const r = wv.getBoundingClientRect(), d = {...cur()}, g = grips(d);
      let best = null, near = GRAB_PX;
      for (const [h] of HANDS) {
        const dist = Math.hypot(e.clientX - (r.left + g[h][0] / d.secs * r.width), e.clientY - (r.top + g[h][1] / 100 * r.height));
        if (dist < near) { near = dist; best = h; }
      }
      const x = (e.clientX - r.left) / r.width * d.secs, yv = r.top + g.vol[1] / 100 * r.height;
      if (!best && x > d.in && x < d.out && Math.abs(e.clientY - yv) <= 18) best = "vol";
      hand = {kind: "sheet", h: best, x: e.clientX, y: e.clientY, moved: false, d, r, c: selClip()};
    } else if (clip) {
      const c = clipAt(+clip.dataset.track, +clip.dataset.start);
      if (!c) return;
      hand = {kind: "clip", el: clip, c, track: +clip.dataset.track, x: e.clientX, y: e.clientY, moved: false, to: c.start, toTrack: +clip.dataset.track};
    } else if (lane) hand = {kind: "lane", track: +lane.dataset.track, x: e.clientX, y: e.clientY, moved: false};
    else if (rt && CG.zoom) hand = {kind: "pan", x: e.clientX, from: CG.from, moved: false};
    else return;
    e.preventDefault();
  });
  document.addEventListener("pointermove", (e) => {
    if (!hand) return;
    if (!hand.moved && Math.hypot(e.clientX - hand.x, (e.clientY - (hand.y || e.clientY))) < DRAG_PX) return;
    hand.moved = true;
    if (hand.kind === "cjog") {
      const g = jogGear(e.clientY - hand.y), dx = e.clientX - hand.lastX;
      hand.lastX = e.clientX;
      const d = hand.d, len = d.out - d.in, u = unit();
      if (hand.h === "start" || hand.h === "end") {
        const rate = (u ? (u / bps(hand.c)) / 28 : 0.004) * g.mult;
        hand.raw = clamp(hand.raw + dx * rate, 0, d.secs);
        trimTo(hand.c, d, hand.h === "start" ? "in" : "out", hand.raw, g.step, false);
        previewClip(hand.clipEl, hand.c, d);
      } else if (hand.h === "fin" || hand.h === "fout") {
        const lim = len - (hand.h === "fin" ? d.fade_out : d.fade_in);
        hand.raw = clamp(hand.raw + dx * 0.006 * g.mult, 0, lim);
        d[hand.h === "fin" ? "fade_in" : "fade_out"] = Math.round(hand.raw * 1000) / 1000;
      } else {
        hand.raw = clamp(hand.raw + dx * 0.12 * g.mult, DB[0], DB[1]);
        d.gain_db = g.label !== "fine" && Math.abs(hand.raw) < 0.45 ? 0 : Math.round(hand.raw * 10) / 10;
      }
      CG.jogK += dx * (g.mult < 1 ? 0.6 : 1);
      const k = $("#cs-jog-k"), cue = $("#cs-jog-cue");
      hand.el.classList.add("drag");
      if (k) k.style.backgroundPosition = `${Math.round(CG.jogK)}px 0`;
      if (cue) cue.textContent = `${g.label} · ↑ fine · ↓ fast`;
      CG.sheet.draft = d;
      placeSheet();
      return;
    }
    if (hand.kind === "pad") {
      const dx = e.clientX - hand.x, dy = e.clientY - hand.y, scale = CG.padFine ? 0.25 : 1;
      hand.el.classList.add("drag");
      const dot = $("#cg-pdot"), val = $("#cg-pval");
      if (dot) {
        dot.hidden = false;
        dot.style.left = `${clamp(e.clientX - hand.r.left, 9, hand.r.width - 9).toFixed(1)}px`;
        dot.style.top = `${clamp(e.clientY - hand.r.top, 9, hand.r.height - 9).toFixed(1)}px`;
      }
      if (hand.mode === "move") {
        const raw = hand.c.start + dx / hand.trW * vb() * scale;
        const step = CG.padFine && unit() > 0.25 ? 0.25 : unit();
        const res = snapMagnet(raw, hand.c.end - hand.c.start, hand.c, step);
        hand.to = res.at;
        showGuide(res.guide);
        const all = lanes();
        if (all.length && hand.laneIdx >= 0) {
          const next = all[clamp(hand.laneIdx + Math.round(dy / 28), 0, all.length - 1)];
          if (next && next.index !== hand.toTrack) {
            hand.toTrack = next.index;
            const tr = document.querySelector(`#cg-roles .cg-lane[data-track="${next.index}"] .cg-tr`);
            if (tr && hand.clipEl) tr.appendChild(hand.clipEl);
          }
        }
        setDropLane(hand.toTrack !== hand.track ? hand.toTrack : null);
        if (hand.clipEl) { hand.clipEl.classList.add("drag"); hand.clipEl.style.left = `${pct(hand.to)}%`; }
        const lane = laneOf(hand.toTrack), pos = $("#cg-pos");
        if (pos) pos.textContent = where(hand.to);
        if (val) val.textContent = `${lane ? lane.name : "Lane"} · ${where(hand.to)}${res.guide !== null ? " · snap" : ""}`;
      } else if (hand.mode === "trim") {
        const dir = hand.d.reversed ? -1 : 1;
        const rawT = hand.t0 + dir * (dx / hand.trW * vb() * scale) / bps(hand.c);
        const step = CG.padFine && unit() > 0.25 ? 0.25 : unit();
        const guide = trimTo(hand.c, hand.d, hand.edge, rawT, step, true);
        showGuide(guide);
        previewClip(hand.clipEl, hand.c, hand.d);
        const [left, right] = edges(hand.c, hand.d);
        if (val) val.textContent = `${hand.leftHalf ? "Start" : "End"} ${where(hand.leftHalf ? left : right)} · ${(hand.d.out - hand.d.in).toFixed(2)} s`;
      } else {
        const d = hand.d, len = d.out - d.in, rawDb = clamp(hand.db0 - dy * 0.14 * scale, DB[0], DB[1]);
        d.gain_db = !CG.padFine && Math.abs(rawDb) < 0.45 ? 0 : Math.round(rawDb * 10) / 10;
        const sign = hand.leftHalf ? 1 : -1, lim = len - (hand.leftHalf ? d.fade_out : d.fade_in);
        const f = clamp(Math.round((hand.f0 + sign * dx * 0.008 * scale) * 100) / 100, 0, Math.floor(lim * 1000) / 1000);
        d[hand.leftHalf ? "fade_in" : "fade_out"] = f;
        if (val) val.textContent = `${dbText(d.gain_db)} · fade ${hand.leftHalf ? "in" : "out"} ${f.toFixed(2)} s`;
      }
      return;
    }
    if (hand.kind === "pan") {
      const r = $("#cg-rt").getBoundingClientRect(), by = Math.round(-(e.clientX - hand.x) / r.width * viewBars());
      const from = Math.max(1, Math.min(total() - viewBars() + 1, hand.from + by));
      if (from !== CG.from) { CG.from = from; viewMoved(); }
      return;
    }
    if (hand.kind === "warp") {
      const c = hand.c, at = c.start + clamp((e.clientX - hand.r.left) / hand.r.width, 0, 1) * hand.span;
      hand.beats = r6(clamp(snapTo(at) - c.start, unit() || MIN_BEATS, hand.span));
      const w = `${(hand.beats / hand.span * 100).toFixed(3)}%`, [a, b] = (CG.sheet.stretch = true, warpText(c, hand.beats));
      $("#cw-wave").style.width = w; $("#cw-grip").style.left = w; $("#cw-grip").classList.add("on");
      $("#cw-bpm").textContent = a; $("#cw-len").textContent = b;
      return;
    }
    if (hand.kind === "sheet") {
      if (!hand.h) return;
      const d = hand.d, r = hand.r, t = clamp((e.clientX - r.left) / r.width, 0, 1) * d.secs, len = d.out - d.in;
      if (hand.h === "start") setEdge(hand.c, d, "in", t);
      else if (hand.h === "end") setEdge(hand.c, d, "out", t);
      else if (hand.h === "fin") d.fade_in = clamp(Math.round((d.reversed ? d.out - t : t - d.in) * 100) / 100, 0, Math.floor((len - d.fade_out) * 1000) / 1000);
      else if (hand.h === "fout") d.fade_out = clamp(Math.round((d.reversed ? t - d.in : d.out - t) * 100) / 100, 0, Math.floor((len - d.fade_in) * 1000) / 1000);
      else d.gain_db = Math.round(clamp(DB[1] - ((e.clientY - r.top) / r.height * 100 - VOL_Y[0]) / (VOL_Y[1] - VOL_Y[0]) * (DB[1] - DB[0]), DB[0], DB[1]) * 10) / 10;
      CG.sheet.hand = hand.h; CG.sheet.draft = d;
      placeSheet();
      for (const k of document.querySelectorAll("#cs-hands .key")) { k.classList.toggle("on", k.dataset.v === hand.h); k.setAttribute("aria-pressed", String(k.dataset.v === hand.h)); }
      return;
    }
    if (hand.kind !== "clip") return;
    const r = trackBox().getBoundingClientRect();
    const under = document.elementFromPoint(e.clientX, e.clientY), lane = under && under.closest && under.closest("#collage .cg-lane");
    if (lane && +lane.dataset.track !== hand.toTrack) { hand.toTrack = +lane.dataset.track; lane.querySelector(".cg-tr").appendChild(hand.el); }
    setDropLane(hand.toTrack !== hand.track ? hand.toTrack : null);
    const res = snapMagnet(hand.c.start + (e.clientX - hand.x) / r.width * vb(), hand.c.end - hand.c.start, hand.c);
    hand.to = res.at;
    showGuide(res.guide);
    hand.el.classList.add("drag");
    hand.el.style.left = `${pct(hand.to)}%`;
    const pos = $("#cg-pos");
    if (pos && CG.sel && CG.sel.track === hand.track && Math.abs(CG.sel.start - hand.c.start) < 1e-6) pos.textContent = where(hand.to);
  });
  document.addEventListener("pointercancel", () => { if (hand) { hand = null; showGuide(null); setDropLane(null); if (CG.sheet) { CG.sheet.draft = null; CG.sheet.stretch = false; } CG.html = ""; render(); } });
  document.addEventListener("pointerup", (e) => {
    const h = hand;
    hand = null;
    showGuide(null); setDropLane(null);
    if (!h || h.kind === "pan") return;
    if (h.kind === "cjog") {
      if (h.el) h.el.classList.remove("drag");
      if (h.moved) return commit(h.d);
      CG.sheet.draft = null; CG.html = "";
      return render();
    }
    if (h.kind === "pad") {
      if (h.el) h.el.classList.remove("drag");
      const dot = $("#cg-pdot"); if (dot) dot.hidden = true;
      if (h.moved) return h.mode === "move" ? moveClip(h.track, h.c.start, h.to, h.toTrack) : commit(h.d);
      return;
    }
    if (h.kind === "warp") {
      CG.sheet.stretch = false;
      if (h.moved && Math.abs(h.beats - (h.c.end - h.c.start)) > 1e-6) return warp({beats: h.beats}, h.beats);
      CG.html = "";
      return render();
    }
    if (h.kind === "sheet") {
      if (h.moved && h.h) return commit(h.d);
      if (h.h) CG.sheet.hand = h.h;  // a tap on a grip takes it in hand for the step keys
      else { const t = (h.x - h.r.left) / h.r.width * h.d.secs; CG.sheet.cut = t > h.d.in && t < h.d.out ? t : null; }  // a tap on the sound: where Split cuts
      CG.sheet.draft = null; CG.html = "";
      return render();
    }
    if (h.kind === "clip") {
      if (h.moved) return moveClip(h.track, h.c.start, h.to, h.toTrack);
      const same = CG.sel && CG.sel.track === h.track && Math.abs(CG.sel.start - h.c.start) < 1e-6;
      CG.offer = null;
      if (same && !CG.sheet) return openSheet();  // a second tap on the chosen clip opens its sheet
      if (!same) { CG.sel = {track: h.track, start: h.c.start}; if (CG.sheet) { CG.sheet.draft = null; CG.sheet.cut = null; } askPeaks(); }
      return render();
    }
    if (h.moved) return;
    if (CG.pick) return place(h.track, snapTo(beatAt(e.clientX)));
    if (CG.sel || CG.offer) { CG.sel = null; CG.offer = null; CG.sheet = null; CG.pad = false; render(); }
  });
  // The arrow keys nudge the chosen clip, as its strip's keys do.
  document.addEventListener("keydown", (e) => {
    const clip = e.target.closest && e.target.closest("#collage .cg-clip");
    if (!clip || !CG.open) return;
    const by = {ArrowLeft: -1, ArrowRight: 1}[e.key];
    if (e.key === "Enter" || e.key === " ") { e.preventDefault(); CG.sel = {track: +clip.dataset.track, start: +clip.dataset.start}; render(); }
    else if (by) { e.preventDefault(); CG.sel = {track: +clip.dataset.track, start: +clip.dataset.start}; nudge(by); }
  });
  if (window.ResizeObserver) new ResizeObserver(() => { if (CG.open) fitTray(); }).observe($("#song")); else window.addEventListener("resize", () => { if (CG.open) fitTray(); });
  window.addEventListener("resize", () => { if (CG.open && CG.sheet) render(); });  // the effects' rows on a page follow the width

  window.zpktCollage = {key, open, close, render, click, changed, live, load, shown: () => CG.open, state: CG};
  if (app() && app().S.song.loaded) changed();  // the Song was read before this file arrived
})();
