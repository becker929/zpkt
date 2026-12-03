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
  const SMOOTH_S = 0.01;  // seconds: a smooth nudge
  const DRAG_PX = 6;  // a hand that moves less than this is a tap
  const store = (k, v) => { try { if (v === undefined) return localStorage.getItem(k); localStorage.setItem(k, v); } catch (err) { return null; } return null; };
  const CG = {open: false, has: false, data: null, tray: [], peaks: {}, asked: new Set(), sel: null, pick: null, offer: null,
              snap: SNAPS.includes(store("zpkt.collage.snap")) ? store("zpkt.collage.snap") : "beat",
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
  const total = () => Math.max(4, (CG.data && CG.data.bars) || 0, app().songOf().bars || 0, (app().S.song.view && app().S.song.view.bars) || 0);
  const viewBars = () => CG.zoom || total();
  const v0 = () => (CG.from - 1) * per();
  const vb = () => viewBars() * per();
  const pct = (b) => ((b - v0()) / vb() * 100).toFixed(3);
  const unit = () => (CG.snap === "bar" ? per() : CG.snap === "beat" ? 1 : 0);
  const snapTo = (b) => Math.max(0, unit() ? Math.round(b / unit()) * unit() : Math.round(b * 1e6) / 1e6);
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
    if (CG.sel && !clipAt(CG.sel.track, CG.sel.start)) CG.sel = null;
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
    const files = [...new Set([...lanes().flatMap((l) => l.clips.map((c) => c.file))])].filter((f) => f && !CG.asked.has(f));
    for (const file of files) {
      CG.asked.add(file);
      const r = await app().command("collage.peaks", {file, n: 256}, undefined, true);
      if (r.ok) { CG.peaks[file] = r.body; if (CG.open) render(); }
    }
  }
  function changed() { load(); }

  // ---- drawing -----------------------------------------------------------------------------------------------------
  // A clip's waveform: the part of its file that plays (an unwarped clip's loop is in seconds), as one filled path.
  function wave(c) {
    const p = CG.peaks[c.file];
    if (!p || !p.peaks || !p.peaks.length) return "";
    let list = p.peaks;
    if (!c.warping && p.seconds > 0 && c.loop_end > c.loop_start) {
      const a = Math.max(0, Math.floor(c.loop_start / p.seconds * list.length)), b = Math.min(list.length, Math.ceil(c.loop_end / p.seconds * list.length));
      if (b - a >= 2) list = list.slice(a, b);
    }
    const n = list.length, top = list.map((x, i) => `${i},${(-x[1]).toFixed(3)}`), bot = list.map((x, i) => `${n - 1 - i},${(-list[n - 1 - i][0]).toFixed(3)}`);
    return `<svg class="wv" viewBox="0 -1 ${n - 1} 2" preserveAspectRatio="none" aria-hidden="true"><path d="M${top.join("L")}L${bot.join("L")}Z"/></svg>`;
  }
  function clipHtml(lane, c) {
    const end = v0() + vb();
    if (c.end <= v0() || c.start >= end) return "";
    const sel = CG.sel && CG.sel.track === lane.index && Math.abs(CG.sel.start - c.start) < 1e-6;
    const colour = c.color || lane.color || roleColour(lane.role);
    return `<div class="cg-clip ${sel ? "sel" : ""} ${c.muted ? "muted" : ""} ${c.pending ? "pend" : ""}" role="button" tabindex="0" aria-pressed="${!!sel}" aria-label="${esc(c.name || "Clip")}, ${where(c.start)}"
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
    return roles.map((r) => `<div class="cg-role ${sound && sound.role && sound.role === r.role ? "fit" : ""}" style="flex-grow:${r.lanes.length}" data-role="${esc(r.role)}">
      <span class="cg-rn" title="${esc(r.role)}">${roleColour(r.role) ? `<i class="cd" style="background:${esc(roleColour(r.role))}"></i>` : ""}${esc(r.role)}</span>
      <div class="cg-subs">${r.lanes.map((l) => `<div class="cg-lane" data-track="${l.index}" data-name="${esc(l.name)}"><div class="cg-tr">${l.clips.map((c) => clipHtml(l, c)).join("")}</div></div>`).join("")}</div></div>`).join("");
  }
  // The strip under the lanes: the chosen clip (its name, where it is, nudge, Delete, and room for what comes later),
  // or the lanes a refused clip would fit on.
  function selHtml() {
    if (CG.offer) {
      return `<span class="sn"><b>In the way</b></span>${CG.offer.lanes.map((l) => `<button class="key sm" type="button" data-cg="offer" data-track="${l.index}">${icon("to")}${esc(l.name)}</button>`).join("")}
        <span class="sp"></span><button class="key sm" type="button" data-cg="unoffer" aria-label="Let it be">${icon("x")}</button>`;
    }
    const c = CG.sel && clipAt(CG.sel.track, CG.sel.start), lane = c && laneOf(CG.sel.track);
    if (!c) return "";
    return `<span class="sn">${lane && (c.color || lane.color) ? `<i class="cd" style="background:${esc(c.color || lane.color)}"></i>` : ""}<b>${esc(c.name || "Clip")}</b><span class="cg-pos" id="cg-pos">${where(c.start)}</span></span>
      <button class="key sm" type="button" data-cg="nudge" data-by="-1" aria-label="Nudge earlier"><svg class="back" width="18" height="18" aria-hidden="true"><use href="#i-more"/></svg></button>
      <button class="key sm" type="button" data-cg="nudge" data-by="1" aria-label="Nudge later">${icon("more")}</button>
      <span class="cg-later" id="cg-later"></span>
      <button class="key sm" type="button" data-cg="delete" aria-label="Delete this clip">${icon("erase")}Delete</button>`;
  }
  function trayHtml() {
    const chips = CG.tray.map((s) => {
      const colour = roleColour(s.role);
      return `<button class="key sm cg-chip ${CG.pick === s.id ? "on" : ""}" type="button" data-cg="sound" data-id="${esc(s.id)}" aria-pressed="${CG.pick === s.id}" aria-label="${esc(s.name)}${s.role ? ", " + esc(s.role) : ""}">${colour ? `<i class="cd" style="background:${esc(colour)}"></i>` : `<i class="cd none"></i>`}<span class="nm">${esc(s.name)}</span>${s.seconds ? `<span class="ln">${lengthText(s.seconds)}</span>` : ""}</button>`;
    }).join("");
    return `<div class="cg-tray" id="cg-tray" role="group" aria-label="Tray"><button class="key sm" type="button" data-cg="tray" data-by="-1" aria-label="Sounds before"><svg class="back" width="18" height="18" aria-hidden="true"><use href="#i-more"/></svg></button><div class="cg-chips" id="cg-chips">${chips}</div><button class="key sm" type="button" data-cg="tray" data-by="1" aria-label="Sounds after">${icon("more")}</button></div>`;
  }
  function render() {
    if (!CG.open) return;
    const box = $("#song");
    if (!CG.data) { if (!$("#collage")) box.innerHTML = '<div id="collage"><div class="tag">Reading the collage…</div></div>'; return; }
    CG.from = Math.max(1, Math.min(CG.from, total() - viewBars() + 1));
    const chosen = !!(CG.offer || (CG.sel && clipAt(CG.sel.track, CG.sel.start)));
    const html = `<div id="collage" class="${chosen ? "chosen" : ""}" data-snap="${CG.snap}" data-zoom="${CG.zoom}">${headHtml()}<div id="cg-grid" class="${CG.pick ? "placing" : ""}">${rulerHtml()}<div id="cg-roles">${rolesHtml()}</div><div id="cg-head" hidden></div></div>
      <div id="cg-sel" class="${CG.offer ? "offer" : ""}" role="group" aria-label="The chosen clip">${selHtml()}</div>${trayHtml()}</div>`;
    if (html !== CG.html || !$("#collage")) { box.innerHTML = html; CG.html = html; box.__song = null; box.__st = null; }
    fitTray(); live();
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
    change("collage.delete", {track, start: c.start}, () => { laneOf(track).clips = laneOf(track).clips.filter((x) => x !== c); CG.sel = null; });
  }
  function takeOffer(track) {
    const o = CG.offer;
    if (!o) return;
    CG.offer = null;
    if (o.kind === "add") { CG.pick = o.args.sound; return place(track, o.args.at); }
    moveClip(o.args.track, o.args.start, o.args.to, track);
  }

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
  function open() {
    if (window.zpktSteps && window.zpktSteps.shown()) window.zpktSteps.close();
    Object.assign(CG, {open: true, sel: null, offer: null, html: "", looping: false, loopWas: null, from: startBar()});
    render(); load(); loadTray();
  }
  function close() {
    if (CG.loopWas) app().command("steps.loop", {was: CG.loopWas}, undefined, true);
    Object.assign(CG, {open: false, sel: null, pick: null, offer: null, loopWas: null, looping: false, html: ""});
    $("#song").innerHTML = ""; $("#song").__song = null;
    if (app().S.song.stale) { app().S.song.stale = false; app().readSong(); }  // clips changed while Collage showed
    else app().renderSong();
  }
  function click(t) {
    const what = t.dataset.cg;
    if (!what) return false;
    if (what === "open") open();
    else if (what === "close") close();
    else if (what === "snap") { CG.snap = t.dataset.v; store("zpkt.collage.snap", CG.snap); render(); }
    else if (what === "zoom") { CG.zoom = +t.dataset.v; store("zpkt.collage.zoom", String(CG.zoom)); CG.from = CG.zoom ? Math.floor((CG.from - 1) / CG.zoom) * CG.zoom + 1 : 1; viewMoved(); }
    else if (what === "pan") { CG.from = Math.max(1, CG.from + (+t.dataset.by) * Math.max(1, viewBars() / 2)); viewMoved(); }
    else if (what === "loop") loopKey();
    else if (what === "sound") { CG.pick = CG.pick === t.dataset.id ? null : t.dataset.id; CG.sel = null; CG.offer = null; render(); }
    else if (what === "tray") { CG.trayAt += +t.dataset.by; fitTray(); }
    else if (what === "nudge") nudge(+t.dataset.by);
    else if (what === "delete") remove();
    else if (what === "offer") takeOffer(+t.dataset.track);
    else if (what === "unoffer") { CG.offer = null; render(); }
    return true;
  }

  // ---- hands on the lanes ------------------------------------------------------------------------------------------
  // A hand on a clip: a tap chooses it, a drag moves it (snapped, and to the lane under the hand). A hand on a lane:
  // a tap places the tray sound in hand there, else lets the chosen clip go. A hand on the ruler pans the view.
  let hand = null;
  const trackBox = () => $("#cg-roles .cg-tr");
  const beatAt = (x) => { const r = trackBox().getBoundingClientRect(); return v0() + (x - r.left) / r.width * vb(); };
  document.addEventListener("pointerdown", (e) => {
    if (!CG.open || e.button > 0 || !e.target.closest) return;
    const clip = e.target.closest("#collage .cg-clip"), lane = e.target.closest("#collage .cg-lane"), rt = e.target.closest("#cg-rt");
    if (clip) {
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
    if (hand.kind === "pan") {
      const r = $("#cg-rt").getBoundingClientRect(), by = Math.round(-(e.clientX - hand.x) / r.width * viewBars());
      const from = Math.max(1, Math.min(total() - viewBars() + 1, hand.from + by));
      if (from !== CG.from) { CG.from = from; viewMoved(); }
      return;
    }
    if (hand.kind !== "clip") return;
    const r = trackBox().getBoundingClientRect();
    hand.to = snapTo(hand.c.start + (e.clientX - hand.x) / r.width * vb());
    const under = document.elementFromPoint(e.clientX, e.clientY), lane = under && under.closest && under.closest("#collage .cg-lane");
    if (lane && +lane.dataset.track !== hand.toTrack) { hand.toTrack = +lane.dataset.track; lane.querySelector(".cg-tr").appendChild(hand.el); }
    hand.el.classList.add("drag");
    hand.el.style.left = `${pct(hand.to)}%`;
    const pos = $("#cg-pos");
    if (pos && CG.sel && CG.sel.track === hand.track && Math.abs(CG.sel.start - hand.c.start) < 1e-6) pos.textContent = where(hand.to);
  });
  document.addEventListener("pointercancel", () => { if (hand) { hand = null; CG.html = ""; render(); } });
  document.addEventListener("pointerup", (e) => {
    const h = hand;
    hand = null;
    if (!h || h.kind === "pan") return;
    if (h.kind === "clip") {
      if (h.moved) return moveClip(h.track, h.c.start, h.to, h.toTrack);
      const same = CG.sel && CG.sel.track === h.track && Math.abs(CG.sel.start - h.c.start) < 1e-6;
      CG.sel = same ? null : {track: h.track, start: h.c.start};
      CG.offer = null;
      return render();
    }
    if (h.moved) return;
    if (CG.pick) return place(h.track, snapTo(beatAt(e.clientX)));
    if (CG.sel || CG.offer) { CG.sel = null; CG.offer = null; render(); }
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

  window.zpktCollage = {key, open, close, render, click, changed, live, shown: () => CG.open, state: CG};
  if (app() && app().S.song.loaded) changed();  // the Song was read before this file arrived
})();
