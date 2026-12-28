// The lane editor (Anthony, 7 December 2026: "I need an audio lane editor": split under the playhead, drag within
// the lane, silence allowed between clips, overlapping clips crossfade, each clip its own gain, over unity too, and
// its own fades). A tap on an audio lane's name in the timeline opens it over the timeline; the back key or Esc
// closes it. Only a collage lane can be edited (zpkt.app.lane_commands says so for any other).
//
// The page holds the lane's regions (lane.read) while a hand moves them and sends the whole lane back on release
// (lane.put): the app cuts and mixes the files, Live plays them, Listen streams them. Nothing here makes sound: the
// line through each clip is its gain and fades as drawn, the waveform is the sound's outline shaped by that line.
//
//   a clip, dragged sideways      moves along the lane (snaps to the active unit, other clips' edges and playhead;
//                                 Alt: no snap); over another one it crossfades
//   a clip, dragged up or down    its gain (-70 to +24 dB; 0 dB holds a little)
//   bottom corner paddles         trim the clip's in / out edge in place (sound stays anchored in song time)
//   the dot at a clip's corner    its fade in or fade out
//   encoder deck below the plot   off-waveform horizontal jog (drag up/down for finer/faster gear) across Pos, In,
//                                 Out, Gain, Fade and Head, plus a vertical lane thumb drum, quick clip keys
//                                 (prev/next, Dup, Rev, Del), snap switch and per-set bar length (collage.length)
//   a tap on the bar numbers, on the space between clips or on the clip already chosen: the playhead goes there
//   Split                         cuts the clip under the playhead (the chosen one first) in two
//
// A MIDI lane (Anthony, 10 December 2026: "MIDI also needs to be default collage") draws each clip's notes inside it;
// its clips drag, trim, split, copy and delete the same way, never over one another, and have no gain, fades or reverse.
(() => {
  "use strict";
  const L = window.zpktLine;
  if (!L) return;
  const $ = s => document.querySelector(s);
  const esc = s => String(s == null ? "" : s).replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
  const pct = v => `${v.toFixed(4)}%`;
  const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));
  const r6 = v => Math.round(v * 1e6) / 1e6;
  const MIN_S = 0.02;  // the shortest region, seconds (zpkt.ableton_live.collage.MIN_SECONDS)
  const DB = [-70, 24];
  const SNAPS = [["auto", "Auto"], ["bar", "1 bar"], ["beat", "1 beat"], ["16th", "1/16"], ["free", "Free"]];
  const GEARS = ["snap", "16th", "fine", "fast"];
  const GEAR_LBL = {snap: "Snap", "16th": "1/16", fine: "Fine", fast: "Fast"};
  const PARAMS = [["pos", "Pos", false], ["in", "In", false], ["out", "Out", false], ["gain", "Gain", true], ["fade", "Fade", true], ["head", "Head", false]];
  const LEN_PRESETS = [16, 32, 64, 128];
  const store = (k, v) => { try { if (v === undefined) return localStorage.getItem(k); localStorage.setItem(k, v); } catch (_) { return null; } return null; };
  const savedSnap = store("zpkt.lane.snap");
  const N = {
    track: null, name: "", color: "", lane: null, regions: [], got: [], sel: null, view: null,
    busy: false, drag: null, jog: null, drum: null, error: "",
    snap: SNAPS.some(([id]) => id === savedSnap) ? savedSnap : "auto",
    param: "pos", fside: "fade_in", baseGear: "snap", activeGear: "snap",
    knurl: 0, guide: null, bars: null,
  };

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
  const snapTitle = () => (SNAPS.find(([id]) => id === N.snap) || SNAPS[0])[1];
  const songBars = () => Math.max(1, N.bars || (N.lane && N.lane.bars) || (L.song && L.song.bars) || 16);
  const minBars = () => Math.max(1, ...N.regions.map(r => Math.ceil(endOf(r) / per() - 1e-6)));
  const collageLanes = () => ((L.song && L.song.tracks) || []).filter(t => t.lane).map(t => ({track: +t.id.slice(1), name: t.name, color: t.color || "#999"}));
  function barBeat(b) {
    const q = Math.round(Math.max(0, b) * 4) / 4, p = per();
    const bar = Math.floor(q / p) + 1, rem = q - (bar - 1) * p;
    const beat = Math.floor(rem) + 1, sub = Math.round((rem - Math.floor(rem)) * 4);
    return sub ? `${bar}.${beat}.${sub + 1}` : `${bar}.${beat}`;
  }
  function snapUnit(px) {
    if (N.snap === "free") return 0;
    if (N.snap === "bar") return per();
    if (N.snap === "beat") return 1;
    if (N.snap === "16th") return 0.25;
    return px * 0.25 >= 8 ? 0.25 : px >= 8 ? 1 : per();
  }
  function gearLabel(g) { return g === "snap" ? snapTitle() : GEAR_LBL[g]; }

  // ---- what a region plays: its fades, its crossfades (as zpkt.ableton_live.lane._overlaps), and its gain ---------------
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
    const ptabs = PARAMS.map(([id, lbl, audio]) => `<button type="button" class="lk" data-lp="${id}"${audio ? ' data-audio="1"' : ""}>${lbl}</button>`).join("");
    el.innerHTML = `<div class="ch">${key("close", "Back to the song", "back")}<span class="cn"><b><i class="cd" style="background:${esc(N.color || "#999")}"></i>${esc(N.name)}</b><small></small></span>${key("split", "Split the clip at the playhead", "split")}${key("out", "Zoom out", "out")}${key("in", "Zoom in", "in")}</div>`
      + `<div class="lb"><div class="lnums" data-seek="1"></div><div class="lplot" style="--c:${esc(N.color || "#999")}"><div class="lin"></div><i class="sguide" hidden></i><i class="cph" hidden></i></div><div class="lsel"></div>`
      + `<div class="ldeck" hidden>`
        + `<div class="ld-top"><div class="lseg" role="group" aria-label="Encoder parameter">${ptabs}</div>`
          + `<div class="lseg lfsub" role="group" aria-label="Fade side" hidden><button type="button" class="lk" data-lfside="fade_in">In</button><button type="button" class="lk" data-lfside="fade_out">Out</button></div>`
          + `<button type="button" class="lk lgear" data-lgear="1" aria-label="Jog gear"></button></div>`
        + `<div class="ld-mid">`
          + `<div class="ljog" role="slider" tabindex="0" aria-label="Jog wheel"><div class="ljog-k"></div><div class="ljog-ov"><span class="ljog-hint">▲ fine · ▼ fast</span><b class="ljog-val"></b><span class="ljog-cue"></span></div></div>`
          + `<div class="ldrum" role="listbox" aria-label="Switch lane" hidden><span class="ld-s prev"></span><span class="ld-s cur"></span><span class="ld-s next"></span></div>`
        + `</div>`
        + `<div class="ld-act">`
          + `<button type="button" class="lk" data-k="prev" aria-label="Previous clip">◀</button>`
          + `<button type="button" class="lk" data-k="next" aria-label="Next clip">▶</button>`
          + `<button type="button" class="lk" data-k="dup" aria-label="Duplicate clip">Dup</button>`
          + `<button type="button" class="lk" data-k="rev" data-audio="1" aria-label="Reverse clip" aria-pressed="false">Rev</button>`
          + `<button type="button" class="lk bad" data-k="del" aria-label="Delete clip">Del</button>`
          + `<span class="lsp"></span>`
          + `<button type="button" class="lk mono" data-k="snap" aria-label="Snap"></button>`
          + `<span class="lleng" role="group" aria-label="Song length"><button type="button" class="lk" data-k="len-" aria-label="Shorter song">−</button><button type="button" class="lk mono" data-k="len" aria-label="Cycle song bars"></button><button type="button" class="lk" data-k="len+" aria-label="Longer song">+</button></span>`
        + `</div>`
      + `</div></div>`;
    el.hidden = false;
    const p = plot();
    p.addEventListener("pointerdown", down);
    p.addEventListener("pointermove", moveTo);
    p.addEventListener("pointerup", up);
    p.addEventListener("pointercancel", up);
    p.addEventListener("wheel", wheel, {passive: false});
    const jg = el.querySelector(".ljog");
    jg.addEventListener("pointerdown", jogDown);
    jg.addEventListener("pointermove", jogMove);
    jg.addEventListener("pointerup", jogUp);
    jg.addEventListener("pointercancel", jogCancel);
    const dr = el.querySelector(".ldrum");
    dr.addEventListener("pointerdown", drumDown);
    dr.addEventListener("pointermove", drumMove);
    dr.addEventListener("pointerup", drumUp);
    dr.addEventListener("pointercancel", drumCancel);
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
    const B = Math.max(1e-6, len(r)), h = Math.max(1.5, Math.min(8, 96 / rows));
    let d = "";
    for (const [p, t, dur] of ns) {
      const x = t / B * cols, w = Math.max(0.8, dur / B * cols), y = 98 - ((p - lo + 1.5) / rows) * 96 - h / 2;
      d += `M${x.toFixed(2)} ${y.toFixed(2)}h${w.toFixed(2)}v${h.toFixed(2)}h${(-w).toFixed(2)}z`;
    }
    return `<path class="nt" d="${d}"/>`;
  }
  function cutNotes(ns, a, b) {  // the notes starting in beats [a, b), from a, cut at b (zpkt.ableton_live.lane.notes_between)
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

  function jogReadout() {
    if (N.param === "head") return `Bar ${barBeat(L.state.pos || 0)}`;
    const r = byId(N.sel) || N.regions[0];
    if (!r) return "No clip";
    if (N.param === "pos") return `${barBeat(r.at)} → ${barBeat(endOf(r))}`;
    if (N.param === "in") return `In ${barBeat(r.at)} (${r.in.toFixed(2)} s)`;
    if (N.param === "out") return `Out ${barBeat(endOf(r))} (${r.out.toFixed(2)} s)`;
    if (N.param === "gain") return dbText(r.gain_db);
    return `${N.fside === "fade_in" ? "In" : "Out"} ${r[N.fside].toFixed(2)} s`;
  }

  function drawDeck() {
    const dk = $("#tllane .ldeck");
    if (!dk) return;
    const ready = !!(N.lane && N.view);
    dk.hidden = !ready;
    if (!ready) return;
    const isMidi = midi();
    if (isMidi && (N.param === "gain" || N.param === "fade")) N.param = "pos";
    for (const el of dk.querySelectorAll('[data-audio="1"]')) el.hidden = isMidi;
    for (const b of dk.querySelectorAll("[data-lp]")) {
      const on = b.dataset.lp === N.param;
      b.classList.toggle("on", on);
      b.setAttribute("aria-pressed", String(on));
    }
    const fsub = dk.querySelector(".lfsub");
    fsub.hidden = isMidi || N.param !== "fade";
    for (const b of fsub.querySelectorAll("[data-lfside]")) {
      const on = b.dataset.lfside === N.fside;
      b.classList.toggle("on", on);
      b.setAttribute("aria-pressed", String(on));
    }
    const gear = N.jog ? N.activeGear : N.baseGear;
    const gb = dk.querySelector("[data-lgear]");
    gb.textContent = gearLabel(N.baseGear);
    gb.classList.toggle("on", N.baseGear !== "snap");
    const jg = dk.querySelector(".ljog");
    jg.classList.toggle("drag", !!N.jog);
    jg.querySelector(".ljog-k").style.backgroundPosition = `${N.knurl.toFixed(1)}px 0`;
    jg.querySelector(".ljog-val").textContent = jogReadout();
    jg.querySelector(".ljog-cue").textContent = `${N.param.toUpperCase()} · ${gearLabel(gear)}`;
    // lane drum
    const list = collageLanes(), dr = dk.querySelector(".ldrum");
    if (list.length > 1) {
      dr.hidden = false;
      dr.classList.toggle("drag", !!N.drum);
      const curIdx = N.drum ? N.drum.idx : Math.max(0, list.findIndex(x => x.track === N.track));
      const slot = (cls, idx) => {
        const el = dr.querySelector(`.${cls}`), item = list[idx];
        el.innerHTML = item ? `<i class="cd" style="background:${esc(item.color)}"></i><span>${esc(item.name)}</span>` : "";
      };
      slot("prev", curIdx - 1);
      slot("cur", curIdx);
      slot("next", curIdx + 1);
    } else dr.hidden = true;
    // quick action row
    const r = byId(N.sel), many = N.regions.length > 1, off = N.busy || !r;
    dk.querySelector('[data-k="prev"]').disabled = N.busy || (!many && !(N.regions.length && !r));
    dk.querySelector('[data-k="next"]').disabled = N.busy || (!many && !(N.regions.length && !r));
    dk.querySelector('[data-k="dup"]').disabled = off;
    const rev = dk.querySelector('[data-k="rev"]');
    rev.disabled = off || isMidi;
    rev.classList.toggle("on", !!(r && r.reversed));
    rev.setAttribute("aria-pressed", String(!!(r && r.reversed)));
    dk.querySelector('[data-k="del"]').disabled = off;
    const sn = dk.querySelector('[data-k="snap"]');
    sn.textContent = snapTitle();
    sn.classList.toggle("on", N.snap !== "auto");
    const bars = songBars();
    dk.querySelector('[data-k="len"]').textContent = `${bars}b`;
    dk.querySelector('[data-k="len-"]').disabled = N.busy || bars <= minBars();
    dk.querySelector('[data-k="len+"]').disabled = N.busy || bars >= 512;
  }

  function draw() {
    const el = $("#tllane");
    if (N.track == null || el.hidden) return;
    const p = plot();
    if (!p) return;
    const sub = el.querySelector(".cn small");
    if (N.error) sub.textContent = N.error;
    else sub.textContent = N.lane ? `${N.regions.length} ${N.regions.length === 1 ? "clip" : "clips"} · ${songBars()} bars` : "";
    p.classList.toggle("busy", N.busy);
    const sg = p.querySelector(".sguide");
    if (!N.lane || !N.view) {  // not read yet, or the app would not open this lane: say why in the middle, not only under the name
      p.querySelector(".lin").innerHTML = `<div class="cwait"></div>` + (N.error ? `<p class="cerr">${esc(N.error)}</p>` : "");
      if (sg) sg.hidden = true;
      sel(); drawDeck(); playhead(true); return;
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
      const edge = on && N.param === "in" ? '<i class="eh l"></i>' : on && N.param === "out" ? '<i class="eh r"></i>' : "";
      const pads = on ? '<b class="lpad l" data-h="in" aria-label="Trim start"></b><b class="lpad r" data-h="out" aria-label="Trim end"></b>' : "";
      return `<div class="lr ${on ? "on" : ""} ${r.muted ? "muted" : ""} ${px < 40 ? "nn" : ""}" data-id="${esc(r.id)}" style="left:${pct(a)};width:${pct(w)};z-index:${on ? 400 : k + 1}">`
        + `<span class="lt">${esc(r.name || "Clip")}${r.reversed ? " ↺" : ""}</span>`
        + `<svg viewBox="0 0 ${cols} 100" preserveAspectRatio="none" aria-hidden="true">${r.midi ? notes(r, cols) : wave(r, cols, xf) + line(r, cols, xf)}</svg>`
        + edge
        + (r.midi ? "" : on ? `<b class="fh" data-h="fade_in" style="left:max(7px, ${pct(fi)});top:${y}" aria-label="Fade in"></b><b class="fh" data-h="fade_out" style="left:min(calc(100% - 7px), ${pct(100 - fo)});top:${y}" aria-label="Fade out"></b>` : "")
        + (!r.midi && (on || Math.abs(r.gain_db) > 0.05) ? `<small class="gd">${dbText(r.gain_db)}</small>` : "")
        + pads
        + `</div>`;
    }).join("");
    p.querySelector(".lin").innerHTML = grid + body;
    if (sg) {
      const gx = N.guide == null ? -1 : xp(N.guide);
      sg.hidden = !(gx >= 0 && gx <= 100);
      if (!sg.hidden) sg.style.left = pct(gx);
    }
    sel();
    drawDeck();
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
    if (N.param === "head" && !N.jog) {
      const v = $("#tllane .ljog-val");
      if (v) v.textContent = jogReadout();
    }
  }
  function tickHead() { if (N.track != null) { playhead(false); requestAnimationFrame(tickHead); } }

  // ---- reading and writing ---------------------------------------------------------------------------------------
  let readRetry = 0;
  function cloneRegion(x) { return {...x, ...(x.notes ? {notes: x.notes.map(n => [...n])} : {})}; }
  async function read() {
    clearTimeout(readRetry); readRetry = 0;
    const keep = byId(N.sel), keepEnd = keep ? endOf(keep) : null, track = N.track;
    const r = await L.command("lane.read", {track});
    if (N.track !== track) return;
    if (!r.ok) {
      N.error = r.body.error || "The lane could not be read.";
      if (r.offline) {
        N.regions = N.got.map(cloneRegion);
        readRetry = setTimeout(() => { if (N.track === track && !N.drag && !N.jog && !N.busy) read(); }, 3000);
      } else N.lane = null;
      N.view = N.view || [0, 16 * per()];
      draw();
      return;
    }
    N.error = "";
    N.lane = r.body; N.name = r.body.name || N.name; N.bars = r.body.bars || null;
    N.got = r.body.regions.map(cloneRegion);
    N.regions = N.got.map(cloneRegion);
    if (keep) {  // keep the chosen clip after move or in/out trim
      const sameAt = N.regions.filter(x => x.source === keep.source && Math.abs(x.at - keep.at) < 1e-3);
      const sameEnd = N.regions.filter(x => x.source === keep.source && Math.abs(endOf(x) - keepEnd) < 1e-3);
      N.sel = sameAt.length ? sameAt[0].id : sameEnd.length ? sameEnd[0].id : (byId(keep.id) ? keep.id : null);
    }
    if (!N.view) {
      if (L.view) N.view = [(L.view[0] - 1) * per(), L.view[1] * per()];
      else if (N.regions.length) {
        const lo = Math.min(...N.regions.map(x => x.at)), hi = Math.max(...N.regions.map(endOf)), pad = Math.max(per(), (hi - lo) * 0.1);
        N.view = [Math.max(0, lo - pad), hi + 2 * pad];
      } else N.view = [0, songBars() * per()];
    }
    viewAt(N.view[0], N.view[1] - N.view[0]);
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
    N.busy = true; N.guide = null; draw();
    const r = await put();
    N.busy = false;
    said(r);
    await read();
  }
  async function setBars(next) {
    if (!N.lane || N.busy) return;
    const clamped = clamp(Math.round(next), minBars(), 512), prev = N.bars;
    if (clamped === songBars()) return;
    N.bars = clamped;
    viewAt(N.view[0], N.view[1] - N.view[0]);
    draw();
    const r = await L.command("collage.length", {bars: clamped});
    if (!r.ok) { N.bars = prev; viewAt(N.view[0], N.view[1] - N.view[0]); draw(); said(r); }
  }
  function stepBars(dir) {
    const cur = songBars(), step = cur < 16 || (cur === 16 && dir < 0) ? 4 : cur >= 64 && !(cur === 64 && dir < 0) ? 16 : 8;
    setBars(Math.round((cur + dir * step) / step) * step);
  }
  function cycleBars() {
    const cur = songBars(), next = LEN_PRESETS.find(b => b > cur) || Math.max(minBars(), LEN_PRESETS[0]);
    setBars(next);
  }

  // ---- snapping and trimming -------------------------------------------------------------------------------------
  function edgesExcluding(r) {
    const out = [];
    for (const o of N.regions) if (!r || o.id !== r.id) out.push(o.at, endOf(o));
    if (L.state.pos != null) out.push(L.state.pos);
    return out;
  }
  function snapPos(at, r, free, stepOverride) {
    if (free) return {v: Math.max(0, at), guide: null};
    const px = ppb(), near = 10 / px, len1 = len(r);
    if (stepOverride == null) {
      let best = null, guide = null, gap = near;
      for (const e of edgesExcluding(r)) for (const s of [e, e - len1]) {
        if (Math.abs(s - at) < gap) { gap = Math.abs(s - at); best = s; guide = e; }
      }
      if (best != null) return {v: Math.max(0, best), guide};
    }
    const g = stepOverride != null ? stepOverride : snapUnit(px);
    return {v: Math.max(0, g ? Math.round(at / g) * g : r6(at)), guide: null};
  }
  function snapBeat(beat, r, free, stepOverride) {
    if (free) return {v: Math.max(0, beat), guide: null};
    const px = ppb(), near = 10 / px;
    if (stepOverride == null) {
      let best = null, gap = near;
      for (const e of edgesExcluding(r)) if (Math.abs(e - beat) < gap) { gap = Math.abs(e - beat); best = e; }
      if (best != null) return {v: Math.max(0, best), guide: best};
    }
    const g = stepOverride != null ? stepOverride : snapUnit(px);
    return {v: Math.max(0, g ? Math.round(beat / g) * g : r6(beat)), guide: null};
  }
  function clampFades(r) {
    if (r.midi) return;
    const S = secs(r), sum = r.fade_in + r.fade_out;
    if (sum > S) {
      r.fade_in = Math.floor(r.fade_in * S / sum * 100) / 100;
      r.fade_out = Math.floor(r.fade_out * S / sum * 100) / 100;
    }
  }
  function applyTrim(r, was, side, rawBeat, free, stepOverride) {
    const rt = rate(was), maxS = was.seconds || was.out;
    const sn = snapBeat(rawBeat, r, free, stepOverride);
    N.guide = sn.guide;
    if (side === "in") {
      const delta = (Math.max(0, sn.v) - was.at) / rt;
      if (!was.reversed) {
        r.in = r6(clamp(was.in + delta, 0, was.out - MIN_S));
        r.at = r6(Math.max(0, was.at + (r.in - was.in) * rt));
      } else {
        r.out = r6(clamp(was.out - delta, was.in + MIN_S, maxS));
        r.at = r6(Math.max(0, was.at + (was.out - r.out) * rt));
      }
    } else {
      const delta = (sn.v - endOf(was)) / rt;
      if (!was.reversed) r.out = r6(clamp(was.out + delta, was.in + MIN_S, maxS));
      else r.in = r6(clamp(was.in - delta, 0, was.out - MIN_S));
    }
    clampFades(r);
    if (was.midi) {
      const shift = (r.in - was.in) * rt;
      r.notes = cutNotes(was.notes, shift, shift + len(r));
    }
  }
  function changedRegion(a, b) {
    return ["at", "in", "out", "gain_db", "fade_in", "fade_out"].some(k => Math.abs(a[k] - b[k]) > 1e-6) || a.reversed !== b.reversed;
  }

  // ---- hands on the plot -----------------------------------------------------------------------------------------
  function down(e) {
    if (N.busy || !N.lane || (e.button != null && e.button > 0)) return;
    const p = plot(), h = e.target.closest(".fh, .lpad"), rg = e.target.closest(".lr");
    const r = rg && byId(rg.dataset.id);
    try { p.setPointerCapture(e.pointerId); } catch (_) { /* synthetic pointers */ }
    N.drag = {x: e.clientX, y: e.clientY, mode: h ? h.dataset.h : r ? "clip" : "empty", id: r && r.id, was: r ? cloneRegion(r) : null, view: [...N.view], moved: false, chosen: r && r.id === N.sel};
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
    N.guide = null;
    if (d.mode === "move") {
      const sn = snapPos(d.was.at + dx / px, r, e.altKey);
      r.at = sn.v; N.guide = sn.guide;
    } else if (d.mode === "in" || d.mode === "out") {
      const base = d.mode === "in" ? d.was.at : endOf(d.was);
      applyTrim(r, d.was, d.mode, base + dx / px, e.altKey);
    } else if (d.mode === "gain") {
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
    N.drag = null; N.guide = null;
    if (!d) return;
    if (!d.moved) {  // a tap: the playhead goes there, unless it chose a clip
      if (d.mode === "clip" && !d.chosen) return;
      const box = plot().getBoundingClientRect();
      seek(N.view[0] + (e.clientX - box.left) / ppb());
      return;
    }
    const r = d.id && byId(d.id);
    if (r && d.was && changedRegion(r, d.was)) commit();
    else draw();
  }

  // ---- encoder jog wheel (persistent element, vertical drag gear shift) ------------------------------------------
  function pickClipForJog() {
    let r = byId(N.sel);
    if (!r && N.regions.length) { r = [...N.regions].sort((a, b) => a.at - b.at)[0]; N.sel = r.id; }
    return r;
  }
  function jogDown(e) {
    if (N.busy || !N.lane || !N.view || (e.button != null && e.button > 0)) return;
    const r = N.param === "head" ? null : pickClipForJog();
    if (N.param !== "head" && !r) return;
    try { e.currentTarget.setPointerCapture(e.pointerId); } catch (_) {}
    N.activeGear = N.baseGear;
    N.jog = {x0: e.clientX, y0: e.clientY, lx: e.clientX, acc: 0, id: r && r.id, was: r ? cloneRegion(r) : null, head: L.state.pos || 0, raw: 0};
    if (N.param === "pos") N.jog.raw = r.at;
    else if (N.param === "in") N.jog.raw = r.at;
    else if (N.param === "out") N.jog.raw = endOf(r);
    else if (N.param === "gain") N.jog.raw = r.gain_db <= -40 ? -40 : r.gain_db;
    else if (N.param === "fade") N.jog.raw = r[N.fside];
    else N.jog.raw = L.state.pos || 0;
    draw();
    e.preventDefault();
  }
  function gearBeatStep(g) {
    if (g === "fine") return 0.05;
    if (g === "16th") return 0.25;
    if (g === "fast") return per();
    return snapUnit(ppb()) || 0.05;
  }
  function jogMove(e) {
    const j = N.jog;
    if (!j) return;
    const dx = e.clientX - j.lx, dy = e.clientY - j.y0;
    j.lx = e.clientX;
    N.knurl = (N.knurl + dx) % 240;
    N.activeGear = dy < -44 ? "fine" : dy < -16 ? "16th" : dy > 28 ? "fast" : N.baseGear;
    const g = N.activeGear, r = j.id && byId(j.id);
    N.guide = null;
    if (N.param === "head") {
      const step = gearBeatStep(g), pxPer = g === "fast" ? 26 : g === "fine" ? 8 : 16;
      j.raw = clamp(j.raw + (dx / pxPer) * step, 0, extent());
      L.state.pos = g === "fine" ? r6(j.raw) : Math.round(j.raw / step) * step;
      playhead(true); drawDeck(); return;
    }
    if (!r) return;
    if (N.param === "pos" || N.param === "in" || N.param === "out") {
      const step = gearBeatStep(g), pxPer = g === "fast" ? 28 : g === "fine" ? 6 : 16;
      j.raw = Math.max(0, j.raw + (dx / pxPer) * step);
      const useAutoMagnet = g === "snap" && N.snap !== "free";
      const override = g === "fine" ? 0 : useAutoMagnet ? null : step;
      if (N.param === "pos") {
        const sn = snapPos(j.raw, r, g === "fine" || N.snap === "free", override);
        r.at = sn.v; N.guide = sn.guide;
      } else {
        applyTrim(r, j.was, N.param, j.raw, g === "fine" || N.snap === "free", override);
      }
    } else if (N.param === "gain") {
      const perPx = g === "fine" ? 0.03 : g === "fast" ? 0.32 : 0.1;
      j.raw = clamp(j.raw + dx * perPx, -42, DB[1]);
      let db = j.raw <= -41.5 ? DB[0] : j.raw;
      if (Math.abs(db) < 0.6) db = 0;
      r.gain_db = db <= DB[0] ? DB[0] : Math.round(db * 10) / 10;
    } else if (N.param === "fade") {
      const S = secs(r), other = N.fside === "fade_in" ? r.fade_out : r.fade_in;
      const perPx = g === "fine" ? 0.002 : g === "fast" ? 0.03 : 0.008;
      j.raw = clamp(j.raw + dx * perPx, 0, S - other);
      r[N.fside] = Math.round(j.raw * 100) / 100;
    }
    draw();
  }
  function jogUp() {
    const j = N.jog;
    if (!j) return;
    N.jog = null; N.guide = null; N.activeGear = N.baseGear;
    if (N.param === "head") {
      if (Math.abs((L.state.pos || 0) - j.head) > 1e-6) seek(L.state.pos || 0, true);
      else drawDeck();
      return;
    }
    const r = j.id && byId(j.id);
    if (r && j.was && changedRegion(r, j.was)) commit();
    else draw();
  }
  function jogCancel() {
    const j = N.jog;
    if (!j) return;
    N.jog = null; N.guide = null; N.activeGear = N.baseGear;
    if (j.was) N.regions = N.regions.map(x => (x.id === j.id ? j.was : x));
    else L.state.pos = j.head;
    draw();
  }

  // ---- vertical lane selector thumb drum -------------------------------------------------------------------------
  function switchLane(item) {
    if (!item || item.track === N.track) return;
    if (timer && N.lane && N.track != null) { clearTimeout(timer); timer = 0; put().then(said); }
    N.track = item.track; N.name = item.name; N.color = item.color;
    N.lane = null; N.regions = []; N.got = []; N.sel = null; N.error = ""; N.busy = false;
    N.view = null; N.guide = null;
    const hd = $("#tllane .cn b"), p = plot();
    if (hd) hd.innerHTML = `<i class="cd" style="background:${esc(item.color)}"></i>${esc(item.name)}`;
    if (p) p.style.setProperty("--c", item.color);
    draw(); read();
  }
  function drumDown(e) {
    const list = collageLanes();
    if (N.busy || list.length < 2 || (e.button != null && e.button > 0)) return;
    const start = Math.max(0, list.findIndex(x => x.track === N.track));
    try { e.currentTarget.setPointerCapture(e.pointerId); } catch (_) {}
    N.drum = {y0: e.clientY, start, idx: start, moved: false};
    drawDeck();
    e.preventDefault();
  }
  function drumMove(e) {
    const d = N.drum;
    if (!d) return;
    const dy = e.clientY - d.y0, list = collageLanes();
    if (Math.abs(dy) > 5) d.moved = true;
    const next = clamp(d.start - Math.round(dy / 26), 0, list.length - 1);
    if (next !== d.idx) { d.idx = next; drawDeck(); }
  }
  function drumUp(e) {
    const d = N.drum;
    if (!d) return;
    N.drum = null;
    const list = collageLanes();
    let idx = d.idx;
    if (!d.moved) {
      const box = e.currentTarget.getBoundingClientRect(), rel = (e.clientY - box.top) / box.height;
      if (rel < 0.34) idx = Math.max(0, d.start - 1);
      else if (rel > 0.66) idx = Math.min(list.length - 1, d.start + 1);
    }
    if (list[idx] && list[idx].track !== N.track) switchLane(list[idx]);
    else drawDeck();
  }
  function drumCancel() { if (N.drum) { N.drum = null; drawDeck(); } }

  // ---- transport, view, clip actions -----------------------------------------------------------------------------
  function seek(beat, exact) {
    beat = Math.max(0, exact ? r6(beat) : Math.round(beat * 4) / 4);
    L.state.pos = beat; playhead(true);
    L.move("seek", {beat});
  }
  function extent() {
    return Math.max(songBars() * per(), ...N.regions.map(endOf)) + per();
  }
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
    if (e.ctrlKey || e.metaKey) zoom(Math.exp(e.deltaY * 0.01), N.view[0] + (e.clientX - box.left) / box.width * w);
    else { viewAt(N.view[0] + (e.deltaX || e.deltaY) / ppb(), w); draw(); }
  }
  function zoom(f, at) {
    const w = N.view[1] - N.view[0], nw = Math.min(extent(), Math.max(1, w * f));
    if (at == null) at = L.state.pos != null && L.state.pos >= N.view[0] && L.state.pos <= N.view[1] ? L.state.pos : N.view[0] + w / 2;
    viewAt(at - (at - N.view[0]) * nw / w, nw); draw();
  }
  function reveal(r) {
    if (!r || !N.view) return;
    const w = N.view[1] - N.view[0];
    if (endOf(r) < N.view[0] || r.at > N.view[1]) viewAt(r.at - w * 0.2, w);
  }
  function cycleClip(dir) {
    const list = [...N.regions].sort((a, b) => a.at - b.at);
    if (!list.length) return;
    const i = list.findIndex(x => x.id === N.sel);
    const next = list[i < 0 ? (dir > 0 ? 0 : list.length - 1) : (i + dir + list.length) % list.length];
    N.sel = next.id;
    reveal(next);
    draw();
  }
  function split() {
    const pos = L.state.pos, r = under(pos);
    if (!r || N.busy) return;
    const u = (pos - r.at) / rate(r), S = secs(r);
    const left = cloneRegion(r), right = cloneRegion(r);
    right.at = pos;
    if (r.reversed) { left.in = r.out - u; right.out = r.out - u; } else { left.out = r.in + u; right.in = r.in + u; }
    left.fade_in = Math.min(r.fade_in, u); left.fade_out = 0;
    right.fade_in = 0; right.fade_out = Math.min(r.fade_out, S - u);
    right.id = `${r.id}~r`;
    if (r.midi) { const ub = pos - r.at; left.notes = cutNotes(r.notes, 0, ub); right.notes = cutNotes(r.notes, ub, len(r)); }
    N.regions = N.regions.filter(x => x !== r).concat([left, right]);
    N.sel = right.id;
    draw(); commit();
  }
  function duplicateClip() {
    const r = byId(N.sel);
    if (!r || N.busy) return;
    const at = r6(endOf(r)), end = at + len(r);
    if (r.midi && N.regions.some(o => o.at < end - 1e-4 && endOf(o) > at + 1e-4)) {
      L.caption({bar: null, cmd: "", say: "MIDI clips cannot overlap: clear room after it first."}, true);
      return;
    }
    const copy = cloneRegion(r);
    copy.at = at; copy.id = `${r.id}~d${Date.now() % 1000}`;
    N.regions = N.regions.concat([copy]);
    N.sel = copy.id;
    reveal(copy);
    draw(); commit();
  }
  function toggleRev() {
    const r = byId(N.sel);
    if (!r || r.midi || N.busy) return;
    r.reversed = !r.reversed;
    draw(); commit();
  }
  function deleteClip() {
    const r = byId(N.sel);
    if (!r || N.busy) return;
    N.regions = N.regions.filter(x => x !== r);
    const next = [...N.regions].sort((a, b) => Math.abs(a.at - r.at) - Math.abs(b.at - r.at))[0];
    N.sel = next ? next.id : null;
    draw(); commit();
  }

  $("#tllane").addEventListener("click", e => {
    const lp = e.target.closest("[data-lp]");
    if (lp) { N.param = lp.dataset.lp; draw(); return; }
    const lf = e.target.closest("[data-lfside]");
    if (lf) { N.fside = lf.dataset.lfside; drawDeck(); return; }
    if (e.target.closest("[data-lgear]")) {
      N.baseGear = GEARS[(GEARS.indexOf(N.baseGear) + 1) % GEARS.length];
      N.activeGear = N.baseGear;
      drawDeck(); return;
    }
    const k = e.target.closest("[data-k]");
    if (k) {
      const id = k.dataset.k, r = byId(N.sel);
      if (id === "close") return close();
      if (id === "split") return split();
      if (id === "in" || id === "out") return zoom(id === "in" ? 0.5 : 2);
      if (id === "prev" || id === "next") return cycleClip(id === "next" ? 1 : -1);
      if (id === "dup") return duplicateClip();
      if (id === "rev") return toggleRev();
      if (id === "del") return deleteClip();
      if (id === "snap") {
        const i = SNAPS.findIndex(([x]) => x === N.snap);
        N.snap = SNAPS[(i + 1) % SNAPS.length][0];
        store("zpkt.lane.snap", N.snap);
        drawDeck(); return;
      }
      if (id === "len-") return stepBars(-1);
      if (id === "len+") return stepBars(1);
      if (id === "len") return cycleBars();
      if (r && !N.busy && id[0] === "g") {
        r.gain_db = id === "g0" ? 0 : Math.min(DB[1], Math.max(-40, Math.round(r.gain_db) + (id === "g+" ? 1 : -1)));
        draw(); later();
      }
      return;
    }
    const n = e.target.closest(".lnums");
    if (n) { const box = n.getBoundingClientRect(); seek(N.view[0] + (e.clientX - box.left) / box.width * (N.view[1] - N.view[0])); }
  });

  function open(track, name, color) {
    N.track = track; N.name = name; N.color = color; N.lane = null; N.regions = []; N.got = []; N.sel = null; N.error = "";
    N.view = null; N.busy = false; N.drag = null; N.jog = null; N.drum = null; N.guide = null; N.bars = null;
    const tl = $("#tl"); tl.scrollTop = 0; tl.scrollLeft = 0;  // the header (and Back) on screen, whatever focus scrolled
    shell(); draw(); read();
    requestAnimationFrame(tickHead);
  }
  function close(send = true) {
    if (send && timer && N.lane && N.track != null) { clearTimeout(timer); timer = 0; put().then(said); }
    N.track = null; N.lane = null; N.got = []; N.drag = null; N.jog = null; N.drum = null; N.guide = null; N.bars = null;
    clearTimeout(timer); timer = 0; clearTimeout(readRetry); readRetry = 0;
    const el = $("#tllane"); el.hidden = true; el.innerHTML = "";
  }
  document.addEventListener("keydown", e => { if (e.key === "Escape" && N.track != null && !e.target.closest("input")) close(); });
  window.addEventListener("resize", () => draw());
  window.zpktLane = {
    open, close,
    refresh() { if (N.track != null && !N.drag && !N.jog && !N.drum && !N.busy) read(); },
    get state() { return N; },
  };
})();
