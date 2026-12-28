// Moves: the collage made one move at a time, in Collage's place on the Song tab. Served at /app/shell/moves.js; the
// styles are moves.css. A classic script, loaded after collage.js: it uses window.zpkt and window.zpktCollage (the
// lanes as last read, the tray, load()) and gives window.zpktMoves back. The page makes no sound: a move changes
// Live's clips with the collage's own commands, Live plays, and Listen streams it.
//
// The piece is a tree with no ruler. A sound ("s") is a tray sound; "seq" is its kids one after another; "par" is
// its kids together: the first is the main one, the others lie on top of it, lead into it ("lead": they end where it
// starts) or go over its end ("half": they start at its middle). Any node may be repeated (rep) and stretched or
// squeezed (sc); a sound may be cut to its first half (cut). Time starts with the first sound: a sound is as long
// as it is, rounded to whole bars (to beats under a bar), and everything else is placed against the others.
//
// Versions: the piece is in a numbered slot, kept by the app beside the tray (moves.read/keep/add/go/drop,
// zpkt.app.moves_commands), so it is the same on every device. Slot 0 is the empty piece and never changes: a tap on
// it is "back to zero". "+" copies the piece into a new slot; a tap on a slot goes to it, and Live's clips follow as
// they do after an undo. There is no save and no load. This browser keeps a copy of the slot it is on (localStorage,
// by set): a piece from before there were slots becomes slot 1. Live holds the clips: the piece lies on the collage's
// lanes from bar `origin` on, far behind the clips placed by hand, and only clips from there on are this page's.
// `settle` makes Live hold what the tree says: it reads the lanes, keeps the clips that are right, moves the ones
// that only start elsewhere, deletes the rest and adds what is missing (collage.add, then collage.edit for a cut,
// collage.warp for a stretch), each on a free lane of the sound's role. Undo is the tree as it was, settled again.
//
// Two ways to move. Compass: the sound in focus in the middle, and keys around it: before, after, layer, lead in,
// tail, time, remove. This or that: the page deals two moves; a card's play key puts that one in Live to be heard,
// and Keep takes it.
(function () {
  "use strict";
  const $ = (s) => document.querySelector(s);
  const app = () => window.zpkt, coll = () => window.zpktCollage, CG = () => coll().state;
  const svg = (inner) => `<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${inner}</svg>`;
  const I = {
    moves: svg('<rect x="9" y="9" width="6" height="6" rx="1.5"/><path d="M12 2v4M12 18v4M2 12h4M18 12h4"/>'),
    play: svg('<path d="M7 5l12 7-12 7z" fill="currentColor"/>'), pause: svg('<path d="M8 5v14M16 5v14"/>'),
    undo: svg('<path d="M9 7L4 12l5 5M4 12h10a6 6 0 0 1 0 12"/>'), reset: svg('<path d="M5 6h14M9 6V4h6v2M7 6l1 14h8l1-14"/>'),
    before: svg('<rect x="13" y="8" width="8" height="8" rx="2"/><path d="M9 12H3M6 9v6"/>'),
    after: svg('<rect x="3" y="8" width="8" height="8" rx="2"/><path d="M15 12h6M18 9v6"/>'),
    layer: svg('<rect x="5" y="13" width="14" height="7" rx="2"/><path d="M12 9V3M9 6h6"/>'),
    lead: svg('<rect x="11" y="13" width="10" height="7" rx="2"/><rect x="3" y="4" width="8" height="6" rx="2" stroke-dasharray="3 2"/>'),
    tail: svg('<rect x="3" y="13" width="12" height="7" rx="2"/><rect x="10" y="4" width="11" height="6" rx="2" stroke-dasharray="3 2"/>'),
    time: svg('<path d="M3 12h18M7 8l-4 4 4 4M17 8l4 4-4 4"/>'), remove: svg('<path d="M6 6l12 12M18 6L6 18"/>'),
    repeat: svg('<rect x="3" y="8" width="7" height="8" rx="2"/><rect x="14" y="8" width="7" height="8" rx="2"/>'),
    stretch: svg('<rect x="3" y="8" width="18" height="8" rx="2"/><path d="M8 12h8"/>'),
    squeeze: svg('<rect x="8" y="8" width="8" height="8" rx="2"/><path d="M2 12h4M22 12h-4"/>'),
    half: svg('<rect x="3" y="8" width="9" height="8" rx="2"/><path d="M15 8v8" stroke-dasharray="2 3"/>'),
    widen: svg('<path d="M8 4H4v4M16 4h4v4M8 20H4v-4M16 20h4v-4"/>'),
    more: svg('<path d="M4 12a8 8 0 0 1 14-5l2 2M20 5v4h-4M20 12a8 8 0 0 1-14 5l-2-2M4 19v-4h4"/>'),
    sync: svg('<path d="M12 4v10M8 10l4 4 4-4M5 20h14"/>'), lanes: svg('<path d="M4 7h10M8 12h12M4 17h8"/>'),
  };
  const TIME = [["repeat", "Repeat"], ["stretch", "Stretch"], ["squeeze", "Squeeze"], ["half", "First half"]];
  const ADDS = {before: "Before", after: "After", layer: "On top of", lead: "Leading into", tail: "Over the end of"};
  const WORDS = {before: "before", after: "after", layer: "on top of", lead: "leading into", tail: "over the end of"};
  const KINDS = [["any", "Any"], ["time", "Time"], ["layer", "Layer"], ["row", "Before / after"]];
  const POOL = {time: ["repeat", "stretch", "squeeze", "half"], layer: ["layer", "lead", "tail"], row: ["before", "after"]};
  const FIRST_BAR = 101, KEPT = 40, NEAR = 0.02;
  const MV = {open: false, st: null, set: null, on: 0, slots: [], armed: false, busy: false, dirty: false, sheet: null, off: 0, tab: "compass", kind: "any", deal: null, aud: null, heard: false, loopWas: null, html: ""};
  const esc = (t) => app().esc(t), clone = (o) => JSON.parse(JSON.stringify(o));
  const per = () => (CG().data && CG().data.beats_per_bar) || 4, tempo = () => (CG().data && CG().data.tempo) || 120;
  const setName = () => (app().S.state && app().S.state.set) || "";
  const fresh = () => ({root: null, focus: null, uid: 1, n: 0, origin: null, hist: []});
  const MAX_SLOTS = 8;
  const whole_st = (x) => !!x && typeof x === "object" && Array.isArray(x.hist);
  let sent = Promise.resolve();  // the keeps go to the app one after another, the newest last
  // Keep the piece: in its slot at the app, and a copy here. Slot 0 is never kept.
  function keep() {
    if (!MV.on) return;
    const slot = MV.on, st = clone(MV.st);
    try { localStorage.setItem("zpkt.moves." + MV.set, JSON.stringify(st)); } catch (err) { /* a full store: the app has it */ }
    sent = sent.then(() => app().command("moves.keep", {slot, st}, undefined, true)).catch(() => {});
  }
  function local() {
    let got = null;
    try { got = JSON.parse(localStorage.getItem("zpkt.moves." + MV.set)); } catch (err) { got = null; }
    return whole_st(got) ? got : null;
  }
  // What the app said of the slots: the one the piece is on, all of them, and that one's piece.
  function slotted(body) {
    const origin = body.origin || (MV.st && MV.st.origin) || null;  // the last version gone: its clips still lie there
    MV.on = body.on; MV.slots = body.slots || [];
    MV.st = whole_st(body.st) ? body.st : {...fresh(), origin};
    if (!MV.st.origin && origin) MV.st.origin = origin;
  }
  async function ask(kind, args) {
    await sent;
    const r = await app().command(kind, args, undefined, true);
    if (!r.ok) { app().toast((r.body && r.body.error) || "The versions could not be reached."); return false; }
    slotted(r.body);
    return true;
  }
  async function recall() {
    MV.set = setName();
    Object.assign(MV, {st: fresh(), on: 0, slots: [], armed: false});
    const r = await app().command("moves.read", {}, undefined, true);
    if (!r.ok) { const got = local(); if (got) MV.st = got; return; }  // no versions to be had: the copy here, unkept
    slotted(r.body);
    const got = local();
    if (!MV.slots.length && got && got.root) await ask("moves.add", {st: got});  // a piece from before there were slots
  }
  // "+": the piece again in a new slot (from zero: an empty one). Live already holds it.
  async function plus() {
    if (MV.busy || MV.slots.length >= MAX_SLOTS) return;
    if (MV.aud !== null) await leave();
    MV.deal = null; MV.sheet = null; MV.armed = false;
    await ask("moves.add", {st: MV.on ? clone(MV.st) : {...fresh(), origin: MV.st.origin}});
    MV.html = ""; render();
  }
  async function goSlot(n) {
    if (MV.busy || n === MV.on) return;
    MV.busy = true;
    Object.assign(MV, {deal: null, aud: null, sheet: null, armed: false});
    const ok = await ask("moves.go", {slot: n});
    if (!ok) { MV.busy = false; return render(); }  // else busy until Live holds the piece (run)
    if (!MV.st.root) await stop();
    await run(MV.st);
  }
  // The bin: the first tap asks (the key says so), the second takes the slot away. Zero is what is left.
  async function dropSlot() {
    if (MV.busy || !MV.on) return;
    if (!MV.armed) { MV.armed = true; return render(); }
    MV.busy = true;
    Object.assign(MV, {deal: null, aud: null, sheet: null, armed: false});
    const ok = await ask("moves.drop", {slot: MV.on});
    if (!ok) { MV.busy = false; return render(); }  // else busy until Live holds the piece (run)
    try { localStorage.removeItem("zpkt.moves." + MV.set); } catch (err) { /* nothing kept here */ }
    await stop();
    await run(MV.st);
  }

  // ---- the tree ----------------------------------------------------------------------------------------------------
  const whole = (b) => (b >= per() ? Math.max(per(), Math.round(b / per()) * per()) : Math.max(1, Math.round(b)));
  const natural = (n) => n.secs * n.cut * tempo() / 60;  // a sound's beats at the file's own speed
  function inner(n, sc) {
    sc *= n.sc;
    if (n.k === "s") return whole(natural(n) * sc);
    if (n.k === "seq") return n.kids.reduce((a, k) => a + dur(k, sc), 0);
    return Math.max(...n.kids.map((k, i) => (i && (k.at === "lead" || k.at === "half") ? 0 : dur(k, sc))));
  }
  function dur(n, sc = 1) { return inner(n, sc) * n.rep; }
  function rows(n) { return n.k === "s" ? 1 : n.k === "seq" ? Math.max(...n.kids.map(rows)) : n.kids.reduce((a, k) => a + rows(k), 0); }
  // Every time a sound plays: {id, t, d (its slot), row, n (the sound), sc, again (a repeat's later round)}.
  function layout(n, t, row, sc, out, again) {
    const d = inner(n, sc), s2 = sc * n.sc;
    for (let r = 0; r < n.rep; r++) {
      const t0 = t + r * d, g = again || r > 0;
      if (n.k === "s") out.push({id: n.id, t: t0, d, row, n, sc: s2, again: g});
      else if (n.k === "seq") { let x = t0; for (const k of n.kids) { layout(k, x, row, s2, out, g); x += dur(k, s2); } }
      else {
        const main = dur(n.kids[0], s2);
        let rw = row;
        n.kids.forEach((k, i) => { const o = !i ? 0 : k.at === "half" ? Math.round(main / 2) : k.at === "lead" ? -dur(k, s2) : 0; layout(k, t0 + o, rw, s2, out, g); rw += rows(k); });
      }
    }
    return out;
  }
  function placed(st) {
    const rs = st.root ? layout(st.root, 0, 0, 1, [], false) : [], t0 = rs.length ? Math.min(...rs.map((r) => r.t)) : 0;
    rs.forEach((r) => { r.t -= t0; });
    return {rs, total: rs.length ? Math.max(...rs.map((r) => r.t + r.d)) : 0};
  }
  function find(n, id, p = null, i = 0) {
    if (!n) return null;
    if (n.id === id) return {n, p, i};
    for (const [j, k] of (n.kids || []).entries()) { const f = find(k, id, n, j); if (f) return f; }
    return null;
  }
  const ids = (n, out = []) => { out.push(n.id); (n.kids || []).forEach((k) => ids(k, out)); return out; };
  const leaves = (n, out = []) => { if (n.k === "s") out.push(n); else n.kids.forEach((k) => leaves(k, out)); return out; };
  const nameOf = (n) => (n.k === "s" ? n.name : `${leaves(n).length} ${n.k === "seq" ? "in a row" : "together"}`);
  const leaf = (st, s) => ({id: st.uid++, k: "s", sound: s.id, name: s.name, role: s.role || "", file: s.file, secs: s.seconds || 1, cut: 1, sc: 1, rep: 1});
  const put = (st, f, node) => { if (f.p) f.p.kids[f.i] = node; else st.root = node; };
  const can = (n, kind) => (kind === "repeat" ? n.rep < 8 : kind === "stretch" ? n.sc < 2 : kind === "squeeze" ? n.sc > 0.5 : kind === "half" ? n.k === "s" && natural(n) / 2 >= 1 : true);
  // One move on a state: {kind, id, sound?}. Returns the id of what changed (null: it is gone).
  function act(st, m) {
    const f = find(st.root, m.id), n = f.n;
    st.n++;
    if (m.kind === "before" || m.kind === "after") {
      const x = leaf(st, m.sound);
      if (f.p && f.p.k === "seq") f.p.kids.splice(f.i + (m.kind === "after" ? 1 : 0), 0, x);
      else { const w = {id: st.uid++, k: "seq", kids: m.kind === "after" ? [n, x] : [x, n], rep: 1, sc: 1, at: n.at}; delete n.at; put(st, f, w); }
      return (st.focus = x.id);
    }
    if (m.kind === "layer" || m.kind === "lead" || m.kind === "tail") {
      const x = leaf(st, m.sound);
      x.at = m.kind === "lead" ? "lead" : m.kind === "tail" ? "half" : "top";
      if (n.k === "par") n.kids.push(x);
      else { const w = {id: st.uid++, k: "par", kids: [n, x], rep: 1, sc: 1, at: n.at}; delete n.at; put(st, f, w); }
      return (st.focus = x.id);
    }
    if (m.kind === "repeat") n.rep *= 2;
    else if (m.kind === "stretch") n.sc *= 2;
    else if (m.kind === "squeeze") n.sc /= 2;
    else if (m.kind === "half") n.cut /= 2;
    else if (m.kind === "remove") {
      if (!f.p) { st.root = null; st.focus = null; return null; }
      f.p.kids.splice(f.i, 1);
      if (!f.i && f.p.k === "par") delete f.p.kids[0].at;  // the main one went: the next is the main one now
      if (f.p.kids.length === 1) { const g = find(st.root, f.p.id), only = f.p.kids[0]; if (f.p.at) only.at = f.p.at; else delete only.at; only.rep = Math.min(8, only.rep * f.p.rep); only.sc *= f.p.sc; put(st, g, only); }
      st.focus = leaves(st.root)[0].id;
      return null;
    }
    return n.id;
  }

  // ---- Live holds what the tree says -------------------------------------------------------------------------------
  // A sound's file is where the tray has it now (by its id): a tray that moved takes its pieces with it.
  const fileOf = (n) => { const s = CG().tray.find((x) => x.id === n.sound); return s ? s.file : n.file; };
  // The clips the tree wants, in the song's beats.
  function wanted(st) {
    const o = ((st.origin || FIRST_BAR) - 1) * per();
    return placed(st).rs.map((r) => {
      const n = r.n, nat = natural(n), full = n.secs * tempo() / 60;
      const warp = Math.abs(r.sc - 1) > 1e-9, len = warp ? r.d : Math.min(nat, r.d), out = warp ? n.secs * n.cut : len * 60 / tempo();
      return {start: o + r.t, len, out, cuts: out < n.secs - 0.005, warp: warp ? r.d : null, room: Math.max(len, full), sound: n.sound, file: fileOf(n), role: n.role, name: n.name};
    });
  }
  // What it takes: {keep, dels, moves, adds} against the lanes as last read.
  function plan(st) {
    const o = ((st.origin || FIRST_BAR) - 1) * per(), want = wanted(st), have = [];
    for (const lane of CG().data ? CG().data.lanes : []) {
      for (const c of lane.clips) if (c.start >= o - 1e-3) have.push({lane: lane.index, start: c.start, len: c.end - c.start, warping: !!c.warping, src: (c.edit && c.edit.source) || c.file, used: false});
    }
    const like = (h, w) => !h.used && h.src === w.file && Math.abs(h.len - w.len) < NEAR && h.warping === !!w.warp;
    for (const w of want) { const h = have.find((x) => like(x, w) && Math.abs(x.start - w.start) < NEAR); if (h) { h.used = true; w.at = h; } }
    const moves = [];
    for (const w of want) { if (w.at) continue; const h = have.find((x) => like(x, w)); if (h) { h.used = true; w.from = h; moves.push(w); } }
    return {want, dels: have.filter((h) => !h.used), moves, adds: want.filter((w) => !w.at && !w.from)};
  }
  const count = (p) => p.dels.length + p.moves.length + p.adds.length;
  async function send(kind, args) {
    const r = await app().command(kind, args, undefined, true);
    if (!r.ok) throw new Error((r.body && r.body.error) || "Live did not take that.");
    return r;
  }
  async function settle(st) {
    await coll().load();
    if (!CG().data) throw new Error("The collage could not be read.");
    const p = plan(st), lanes = CG().data.lanes, occ = {};
    for (const l of lanes) occ[l.index] = l.clips.map((c) => [c.start, c.end]);
    const drop = (h) => { occ[h.lane] = occ[h.lane].filter((x) => Math.abs(x[0] - h.start) > NEAR); };
    const free = (lane, a, b) => !occ[lane].some((x) => x[0] < b - 1e-4 && x[1] > a + 1e-4);
    const laneFor = (role, a, b) => { const l = [...lanes.filter((x) => x.role === role), ...lanes.filter((x) => x.role !== role)].find((x) => free(x.index, a, b)); if (!l) throw new Error("No lane is free there."); return l.index; };
    for (const h of p.dels) { await send("collage.delete", {track: h.lane, start: h.start}); drop(h); }
    const adds = [...p.adds];
    const order = [...p.moves.filter((w) => w.start < w.from.start).sort((a, b) => a.start - b.start), ...p.moves.filter((w) => w.start >= w.from.start).sort((a, b) => b.start - a.start)];
    for (const w of order) {
      const h = w.from;
      drop(h);
      const lane = free(h.lane, w.start, w.start + w.len) ? h.lane : laneFor(w.role, w.start, w.start + w.len);
      const r = await app().command("collage.move", {track: h.lane, start: h.start, to: w.start, piece: true, ...(lane !== h.lane ? {to_track: lane} : {})}, undefined, true);
      if (r.ok) occ[lane].push([w.start, w.start + w.len]);
      else { await send("collage.delete", {track: h.lane, start: h.start}); adds.push(w); }
    }
    for (const w of adds.sort((a, b) => a.start - b.start)) {
      const lane = laneFor(w.role, w.start, w.start + w.room);
      await send("collage.add", {track: lane, sound: w.sound, at: w.start, piece: true});
      occ[lane].push([w.start, w.start + w.len]);
      if (w.cuts) await send("collage.edit", {track: lane, start: w.start, out: +w.out.toFixed(6)});
      if (w.warp) await send("collage.warp", {track: lane, start: w.start, on: true, beats: w.warp, mode: "complex"});
    }
    await coll().load();
  }
  // Make Live hold `st` (the piece, or a dealt move being heard); a failure leaves the Sync key.
  async function run(st) {
    MV.busy = true; MV.html = ""; render();
    try { if (st.origin) await settle(st); MV.dirty = false; if (MV.heard && st.root) await loopIt(st); }
    catch (err) { MV.dirty = true; app().toast(String(err.message || err)); }
    finally { MV.busy = false; keep(); MV.html = ""; render(); }
  }
  function took() { MV.st.hist.push(clone({root: MV.st.root, focus: MV.st.focus, uid: MV.st.uid, n: MV.st.n})); if (MV.st.hist.length > KEPT) MV.st.hist.shift(); }
  async function commit(m) {
    if (MV.busy) return;
    took(); act(MV.st, m);
    MV.sheet = null; MV.deal = null; MV.aud = null;
    await run(MV.st);
  }
  async function seed(s) {
    if (MV.busy) return;
    if (!MV.on && !(await ask("moves.add", {st: {...fresh(), origin: MV.st.origin}}))) return render();  // zero never changes
    await coll().load();
    const ends = (CG().data ? CG().data.lanes : []).flatMap((l) => l.clips.map((c) => c.end / per()));
    took();
    const x = leaf(MV.st, s);
    Object.assign(MV.st, {root: x, focus: x.id, n: 1, origin: MV.st.origin || Math.max(FIRST_BAR, Math.ceil((Math.max(0, ...ends) + 1) / 100) * 100 + 1)});
    await run(MV.st);
  }
  async function undo() {
    if (MV.busy || !MV.st.hist.length) return;
    Object.assign(MV.st, MV.st.hist.pop());
    MV.sheet = null; MV.deal = null; MV.aud = null;
    await run(MV.st);
  }

  // ---- hearing it --------------------------------------------------------------------------------------------------
  async function loopIt(st) {
    const bars = Math.max(1, Math.ceil(placed(st).total / per() - 1e-6));
    const r = await app().command("steps.loop", {bar: st.origin || FIRST_BAR, bars}, undefined, true);
    if (r.ok && !MV.loopWas) MV.loopWas = r.body.was;
    return r.ok;
  }
  const playing = () => !!(app().S.state && app().S.state.playing);
  async function stop() { if (MV.heard && playing()) await app().command("transport", {action: "pause"}, undefined, true); MV.heard = false; }
  async function hear(st) {
    if (!(await loopIt(st))) return app().toast("Live did not loop the piece.");
    await app().command("transport", {action: "seek", beat: ((st.origin || FIRST_BAR) - 1) * per()}, undefined, true);
    if (!playing()) await app().command("transport", {action: "play"});
    MV.heard = true; render();
  }
  async function hearKey() { if (MV.busy) return; if (MV.heard && playing()) { await stop(); return render(); } await hear(MV.aud !== null && MV.deal ? MV.deal[MV.aud].st : MV.st); }

  // ---- this or that ------------------------------------------------------------------------------------------------
  const used = () => new Set(MV.st.root ? leaves(MV.st.root).map((l) => l.sound) : []);
  // The tray, best first for a move of this kind on `n`: sounds not yet in the piece, and for a row the same role,
  // for a layer another role.
  function suggest(kind, n) {
    const u = used(), role = n ? leaves(n)[0].role : null, row = kind === "before" || kind === "after";
    return CG().tray.filter((s) => s.seconds).map((s, i) => [(u.has(s.id) ? 2 : 0) + ((s.role === role) === row ? 0 : 1), i, s]).sort((a, b) => a[0] - b[0] || a[1] - b[1]).map((x) => x[2]);
  }
  function dealt() {
    const ls = leaves(MV.st.root), all = ids(MV.st.root), kinds = MV.kind === "any" ? [...POOL.time, ...POOL.layer, ...POOL.layer, ...POOL.row, ...POOL.row] : POOL[MV.kind];
    const out = [], seen = new Set(), many = new Set(kinds).size > 2;
    for (let g = 0; g < 80 && out.length < 2; g++) {
      const k = kinds[Math.floor(Math.random() * kinds.length)], group = Math.random() < 0.3 && k !== "half" && k !== "lead" && k !== "tail";
      const id = group ? all[Math.floor(Math.random() * all.length)] : Math.random() < 0.5 ? MV.st.focus : ls[Math.floor(Math.random() * ls.length)].id, n = find(MV.st.root, id).n;
      if (!can(n, k)) continue;
      const m = {kind: k, id};
      if (ADDS[k]) { const s = suggest(k, n); if (!s.length) continue; m.sound = s[Math.floor(Math.random() * Math.min(4, s.length))]; }
      const key = k + id + (m.sound ? m.sound.id : "");
      if ((many && seen.has(k)) || seen.has(key)) continue;
      seen.add(k); seen.add(key);
      const st = clone({root: MV.st.root, focus: MV.st.focus, uid: MV.st.uid, n: MV.st.n, origin: MV.st.origin}), ch = act(st, m);
      m.st = st; m.lit = ids(find(st.root, ch).n);
      m.text = ADDS[k] ? `${m.sound.name} ${WORDS[k]} ${nameOf(n)}` : `${TIME.find((t) => t[0] === k)[1]}: ${nameOf(n)}`;
      out.push(m);
    }
    return out;
  }
  async function audition(i) { if (MV.busy || !MV.deal || !MV.deal[i]) return; if (MV.aud !== i) { MV.aud = i; await run(MV.deal[i].st); } await hear(MV.deal[i].st); }
  async function keepDeal(i) {
    if (MV.busy || !MV.deal || !MV.deal[i]) return;
    const m = MV.deal[i], there = MV.aud === i;
    took(); Object.assign(MV.st, {root: m.st.root, focus: m.st.focus, uid: m.st.uid, n: m.st.n});
    MV.deal = null; MV.aud = null;
    if (there) { keep(); MV.html = ""; render(); } else await run(MV.st);
  }
  // Leave what was dealt: Live holds the piece again when a dealt move was being heard.
  async function leave() { const was = MV.aud; MV.deal = null; MV.aud = null; if (was !== null) await run(MV.st); }

  // ---- drawing -----------------------------------------------------------------------------------------------------
  const colour = (role) => { const l = (CG().data ? CG().data.lanes : []).find((x) => x.role === role && x.color); return l ? l.color : "var(--ink)"; };
  function stripHtml(st, lit, taps) {
    const {rs, total} = placed(st), R = st.root ? rows(st.root) : 1, hs = new Set(lit || []), fs = new Set(!lit && st.focus && find(st.root, st.focus) ? ids(find(st.root, st.focus).n) : []);
    return rs.map((r) => `<${taps ? 'button type="button" data-mv="focus" data-id="' + r.id + '"' : "i"} class="mv-r ${r.again ? "again" : ""} ${hs.has(r.id) ? "lit" : fs.has(r.id) ? "f" : ""}" title="${esc(r.n.name)}"
      style="left:${(r.t / total * 100).toFixed(3)}%;width:calc(${(r.d / total * 100).toFixed(3)}% - 2px);bottom:${(r.row / R * 100).toFixed(3)}%;height:calc(${(100 / R).toFixed(3)}% - 2px);--c:${esc(colour(r.n.role))}">${esc(r.n.name)}</${taps ? "button" : "i"}>`).join("");
  }
  const key = (what, label, extra = "", cls = "") => `<button class="key ${cls}" type="button" data-mv="${what}" ${extra} ${MV.busy ? "disabled" : ""}>${label}</button>`;
  const barsText = (b) => (b >= per() ? `${+(b / per()).toFixed(2)} bar${b === per() ? "" : "s"}` : `${b} beat${b === 1 ? "" : "s"}`);
  function seedHtml() {
    const tray = CG().tray.filter((s) => s.seconds);
    if (!tray.length) return '<div class="tag">The tray has no sounds.</div>';
    return `<div class="mv-t">Start with one sound</div><div class="mv-seed">${tray.map((s) => key("seed", esc(s.name), `data-id="${esc(s.id)}" style="--c:${esc(colour(s.role))}"`, "sm mv-snd")).join("")}</div>`;
  }
  function compassHtml() {
    const f = find(MV.st.root, MV.st.focus), n = f.n;
    const k = (what, label, cls = "") => key("go", I[what] + `<span>${label}</span>`, `data-k="${what}"`, cls);
    const marks = `${n.k === "s" ? esc(n.role) + " · " : ""}${barsText(dur(n))}${n.rep > 1 ? " · ×" + n.rep : ""}${n.sc > 1 ? " · slow" : n.sc < 1 ? " · fast" : ""}`;
    return `<div class="mv-compass">${k("lead", "Lead in", "diag")}${k("layer", "Layer")}${k("tail", "Tail", "diag")}
      ${k("before", "Before")}<div class="mv-focus" style="--c:${n.k === "s" ? esc(colour(n.role)) : "var(--ink)"}"><b>${esc(nameOf(n))}</b><span>${marks}</span>${f.p ? key("widen", I.widen + "Wider", "", "sm") : ""}</div>${k("after", "After")}
      ${k("time", "Time")}<span></span>${k("remove", "Remove")}</div>`;
  }
  function duelHtml() {
    if (!MV.deal) MV.deal = dealt();
    const kinds = KINDS.map(([k, l]) => `<button class="key sm ${k === MV.kind ? "on" : ""}" type="button" data-mv="kind" data-k="${k}" aria-pressed="${k === MV.kind}" ${MV.busy ? "disabled" : ""}>${l}</button>`).join("");
    const card = (m, i) => `<div class="mv-cand ${"ab"[i]} ${MV.aud === i ? "in" : ""}"><div class="mv-ct"><b>${"AB"[i]}</b><span>${esc(m.text)}</span>${key("aud", MV.aud === i && MV.heard && playing() ? I.pause : I.play, `data-i="${i}" aria-label="Hear ${"AB"[i]}"`, "sm")}</div><div class="mv-mini">${stripHtml(m.st, m.lit, false)}</div></div>`;
    return `<div class="seg mv-kinds" role="group" aria-label="The kind of move">${kinds}</div><div class="mv-duel">${MV.deal.map(card).join("") || '<div class="tag">No move of that kind is left.</div>'}</div>
      <div class="mv-row">${key("keepdeal", "Keep A", 'data-i="0"', "mv-a")}${key("neither", "Neither")}${key("keepdeal", "Keep B", 'data-i="1"', "mv-b")}</div>`;
  }
  function sheetHtml() {
    const n = find(MV.st.root, MV.st.focus).n, sh = MV.sheet;
    if (sh.kind === "time") return `<div id="mv-sheet"><div class="mv-t">Time: ${esc(nameOf(n))}</div><div class="mv-grid">${TIME.map(([k, l]) => key("time", I[k] + l, `data-k="${k}" ${can(n, k) ? "" : "disabled"}`)).join("")}</div><div class="mv-row">${key("unsheet", I.remove, 'aria-label="Close"')}</div></div>`;
    const all = suggest(sh.kind, n), three = [0, 1, 2].filter((i) => i < all.length).map((i) => all[(MV.off + i) % all.length]);
    return `<div id="mv-sheet"><div class="mv-t">${ADDS[sh.kind]} ${esc(nameOf(n))}</div>${three.map((s) => key("pick", esc(s.name), `data-id="${esc(s.id)}" style="--c:${esc(colour(s.role))}"`, "mv-snd")).join("")}
      <div class="mv-row">${all.length > 3 ? key("others", I.more + "Three others") : ""}${key("unsheet", I.remove, 'aria-label="Close"')}</div></div>`;
  }
  function render() {
    if (!MV.open) return;
    const box = $("#song"), st = MV.st;
    if (!CG().data) { if (!$("#moves")) box.innerHTML = '<div id="moves"><div class="tag">Reading the collage…</div></div>'; return; }
    const tab = (id, l) => `<button class="key sm ${MV.tab === id ? "on" : ""}" type="button" data-mv="tab" data-k="${id}" aria-pressed="${MV.tab === id}">${l}</button>`;
    const body = !st.root ? seedHtml() : MV.sheet ? sheetHtml() : MV.tab === "duel" ? duelHtml() : compassHtml();
    const shown = MV.aud !== null && MV.deal ? MV.deal[MV.aud].st : st;
    const html = `<div id="moves" class="${MV.busy ? "busy" : ""}"><div class="mv-head"><span class="sn">${I.moves}<b>Moves</b></span>
        <div class="seg" role="group" aria-label="How to move">${tab("compass", "Compass")}${tab("duel", "This or that")}</div><span class="sp"></span>
        ${MV.dirty && !MV.busy ? key("sync", I.sync + "Sync", 'aria-label="Put the piece into Live again"', "sm on") : `<span class="mv-n" id="mv-n">${st.n ? st.n + (st.n === 1 ? " move" : " moves") : ""}</span>`}
        <button class="key sm" type="button" data-mv="lanes" aria-label="The lanes">${I.lanes}</button><button class="key sm" type="button" data-mv="close" aria-label="Close Moves"><svg width="18" height="18" aria-hidden="true"><use href="#i-x"/></svg></button></div>
      <div class="mv-slots" role="group" aria-label="Versions">${[0, ...MV.slots].map((n) => `<button class="key sm ${n === MV.on ? "on" : ""}" type="button" data-mv="slot" data-k="${n}" aria-pressed="${n === MV.on}" aria-label="${n ? "Version " + n : "Zero: the empty piece"}" ${MV.busy ? "disabled" : ""}>${n}</button>`).join("")}${key("plus", "+", `aria-label="A new version${MV.on ? ", a copy of this one" : ""}" ${MV.slots.length >= MAX_SLOTS ? "disabled" : ""}`, "sm")}</div>
      <div id="mv-strip" role="group" aria-label="The piece">${stripHtml(shown, MV.aud !== null && MV.deal ? MV.deal[MV.aud].lit : null, true)}<i id="mv-play" hidden></i>${MV.busy ? '<span class="mv-wait">Live…</span>' : ""}</div>
      <div id="mv-body">${body}</div>
      <div class="mv-foot">${key("undo", I.undo, `aria-label="Undo" ${st.hist.length ? "" : "disabled"}`)}${key("hear", (MV.heard && playing() ? I.pause : I.play) + "Hear it", `id="mv-hear" ${st.root ? "" : "disabled"}`, "mv-hear")}${key("reset", I.reset + (MV.armed ? `<span>Delete ${MV.on}?</span>` : ""), `aria-label="${MV.armed ? "Yes, delete version " + MV.on : "Delete this version"}" ${MV.on ? "" : "disabled"}`, MV.armed ? "on" : "")}</div></div>`;
    if (html !== MV.html || !$("#moves")) { box.innerHTML = html; MV.html = html; box.__song = null; box.__st = null; }
    live();
  }
  // Live's playhead over the strip.
  function live() {
    const head = $("#mv-play"), s = app().S.state;
    if (!MV.open || !head || !s) return;
    const st = MV.aud !== null && MV.deal ? MV.deal[MV.aud].st : MV.st, total = placed(st).total, frac = total ? (s.pos - ((st.origin || FIRST_BAR) - 1) * per()) / total : -1;
    head.hidden = !(s.playing && frac >= 0 && frac <= 1);
    head.style.left = `${(Math.max(0, Math.min(1, frac)) * 100).toFixed(2)}%`;
    const was = MV.html;
    if (MV.heard && !s.playing) { MV.heard = false; if (was) { MV.html = ""; render(); } }
  }

  // ---- in and out --------------------------------------------------------------------------------------------------
  async function open() {
    Object.assign(MV, {open: true, busy: true, set: setName(), st: fresh(), on: 0, slots: [], sheet: null, deal: null, aud: null, heard: false, loopWas: null, html: "", off: 0, dirty: false});
    render();
    await Promise.all([recall(), coll().load()]);
    MV.busy = false;
    if (MV.open && CG().data) MV.dirty = !!MV.st.origin && count(plan(MV.st)) > 0;
    MV.html = ""; render();
  }
  async function shut() {
    await leave(); await stop();
    if (MV.loopWas) app().command("steps.loop", {was: MV.loopWas}, undefined, true);
    Object.assign(MV, {open: false, sheet: null, loopWas: null, html: ""});
  }
  async function click(t) {
    const what = t.dataset.mv, k = t.dataset.k;
    if (!what) return false;
    if (MV.armed && what !== "reset") MV.armed = false;  // any other key takes the question back
    if (what === "close") { await shut(); coll().close(); }
    else if (what === "lanes") { await shut(); coll().render(); }
    else if (MV.busy) return true;
    else if (what === "tab") { if (MV.tab !== k) { await leave(); MV.tab = k; MV.sheet = null; render(); } }
    else if (what === "seed") { const s = CG().tray.find((x) => x.id === t.dataset.id); if (s) seed(s); }
    else if (what === "focus") { if (MV.aud === null) { MV.st.focus = +t.dataset.id; MV.sheet = null; MV.deal = null; keep(); render(); } }
    else if (what === "widen") { const f = find(MV.st.root, MV.st.focus); if (f.p) { MV.st.focus = f.p.id; keep(); render(); } }
    else if (what === "go") { if (k === "remove") commit({kind: "remove", id: MV.st.focus}); else { MV.sheet = {kind: k}; MV.off = 0; render(); } }
    else if (what === "unsheet") { MV.sheet = null; render(); }
    else if (what === "others") { MV.off += 3; render(); }
    else if (what === "pick") { const s = CG().tray.find((x) => x.id === t.dataset.id); if (s && MV.sheet) commit({kind: MV.sheet.kind, id: MV.st.focus, sound: s}); }
    else if (what === "time") commit({kind: k, id: MV.st.focus});
    else if (what === "kind") { await leave(); MV.kind = k; render(); }
    else if (what === "neither") { await leave(); render(); }
    else if (what === "aud") { if (MV.aud === +t.dataset.i && MV.heard && playing()) { await stop(); render(); } else audition(+t.dataset.i); }
    else if (what === "keepdeal") keepDeal(+t.dataset.i);
    else if (what === "hear") hearKey();
    else if (what === "undo") undo();
    else if (what === "reset") dropSlot();
    else if (what === "slot") goSlot(+k);
    else if (what === "plus") plus();
    else if (what === "sync") run(MV.st);
    return true;
  }

  window.zpktMoves = {open, render, click, live, shown: () => MV.open, state: MV, plan, wanted};
})();
