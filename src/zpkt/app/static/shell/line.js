// The timeline (/line/): the song in Live as lanes under a ruler, and one command line to the agent.
// The person only sends commands. The agent answers in one sentence and a ```line block of actions
// (static/line/agent-line.md); this page draws the sentence as a caption at the bar it acted on and carries the
// actions out. Marks, notes and lanes are rebuilt from the conversation every time the page opens.
(() => {
  "use strict";
  const $ = s => document.querySelector(s);
  const esc = s => String(s == null ? "" : s).replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
  const API = "/app/ask/api";
  const L = {
    song: null,          // arrangement.read: {bars, beats_per_bar, tracks, locators}
    state: {},           // the app's state (set, tempo, pos, playing)
    view: null,          // [first bar, last bar] in view; null: the whole song
    marks: [], notes: [], lanes: [],   // from the agent's actions
    pins: [],            // earlier commands: {bar, cmd, say}
    sid: null, next: 0, running: false, turn: null, started: 0,
    shapes: new Map(),   // file|bpm -> render.measure shape (or a promise)
  };

  async function command(kind, args = {}) {
    try {
      const r = await fetch("/api/command", {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({kind, args})});
      return {ok: r.ok, body: await r.json()};
    } catch (e) { return {ok: false, body: {error: "The app did not answer."}}; }
  }

  // ---- geometry ---------------------------------------------------------------------------------------------------
  const per = () => (L.song && L.song.beats_per_bar) || 4;
  const total = () => Math.max(1, (L.song && L.song.bars) || 0, ...L.lanes.map(l => l.shape ? l.at + l.shape.bars.length - 1 : 0));
  const span = () => L.view || [1, total()];
  // x in % of the bars' column for the start of bar b (1-based, fractions allowed)
  const xb = b => { const [a, z] = span(); return (b - a) / (z - a + 1) * 100; };
  const wb = n => { const [a, z] = span(); return n / (z - a + 1) * 100; };
  const pct = v => `${v.toFixed(3)}%`;

  // ---- drawing ------------------------------------------------------------------------------------------------------
  function ruler() {
    const [a, z] = span(), n = z - a + 1;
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
    const facts = [L.state.tempo ? +(+L.state.tempo).toFixed(2) : "", n < total() ? `${a}–${z}` : ""].filter(Boolean).join(" · ");
    return `<div class="row ruler"><span class="ln">${esc(facts)}</span><div class="tr">${h}</div></div>`;
  }

  function tracks() {
    if (!L.song) return "";
    const [a, z] = span();
    return L.song.tracks.filter(t => t.regions.length && !/^mon /.test(t.name)).map(t => {
      const rg = t.regions.map(r => {
        const from = r.start / per() + 1, to = r.end / per() + 1;
        if (to <= a || from > z + 1) return "";
        return `<i class="rg ${r.muted ? "muted" : ""}" style="left:${pct(xb(from))};width:${pct(wb(to - from))};${r.color ? `--c:${esc(r.color)}` : ""}" title="${esc(r.name)}"><span>${esc(r.name)}</span></i>`;
      }).join("");
      return `<div class="row trk ${t.muted ? "muted" : ""}"><span class="ln" title="${esc(t.name)}"><i class="cd" style="background:${esc(t.color || "#999")}"></i>${esc(t.name)}</span><div class="tr">${rg}</div></div>`;
    }).join("");
  }

  function lanes() {
    const [a, z] = span();
    return L.lanes.map(l => {
      if (!l.shape) return `<div class="row mz wait"><span class="ln">${esc(l.name)}<small>${l.error ? esc(l.error) : "measuring"}</small></span><div class="tr"></div></div>`;
      const bars = l.shape.bars, s = l.shape.summary, lo = -60, hi = -6;
      const y = db => (1 - (Math.max(lo, Math.min(hi, db)) - lo) / (hi - lo)) * 44;
      const pts = bars.map((b, k) => [xb(l.at + k + 0.5), y(b.rms_db)]);
      const line = pts.map(p => `${p[0].toFixed(2)},${p[1].toFixed(1)}`).join(" ");
      const area = pts.length ? `${pts[0][0].toFixed(2)},44 ${line} ${pts[pts.length - 1][0].toFixed(2)},44` : "";
      const cw = wb(1) * (document.querySelector("#tlrows") ? document.querySelector("#tlrows").clientWidth / 100 : 4);
      const cells = bars.map((b, k) => {
        const bar = l.at + k;
        if (bar < a || bar > z) return "";
        return `<i class="ce ${b.kind}" style="left:${pct(xb(bar))};width:calc(${pct(wb(1))} - 1px)" title="bar ${bar}: ${esc(b.type || "")} ${b.kind}${b.like ? ` like ${b.like}` : ""}, ${b.rms_db} dB">${cw >= 9 && b.type ? esc(b.type) : ""}</i>`;
      }).join("");
      const sh = s.share || {};
      const sub = `${Math.round((sh.repeat || 0) * 100)}% rep · ${s.types} kinds`;
      return `<div class="row mz"><span class="ln" title="${esc(l.file)}">${esc(l.name)}<small>${esc(sub)}</small></span><div class="tr"><svg viewBox="0 0 100 44" preserveAspectRatio="none"><polygon class="ar" points="${area}"/><polyline class="cv" points="${line}"/></svg><div class="cells">${cells}</div></div></div>`;
    }).join("");
  }

  function draw() {
    const box = $("#tlrows");
    box.innerHTML = ruler() + tracks() + lanes();
    const n = L.song ? L.song.tracks.filter(t => t.regions.length).length : 0;
    $("#tl").classList.toggle("thin", n && box.clientHeight / Math.max(1, n) < 12);
    head();
  }

  function head() {
    const h = $("#tlhead"), pos = L.state.pos;
    if (pos == null || !L.song) { h.style.display = "none"; return; }
    const bar = pos / per() + 1, [a, z] = span();
    if (bar < a || bar > z + 1) { h.style.display = "none"; return; }
    const tr = document.querySelector(".ruler .tr");
    if (!tr) return;
    const r = tr.getBoundingClientRect(), o = $("#tl").getBoundingClientRect();
    h.style.left = `${r.left - o.left + r.width * xb(bar) / 100}px`;
    h.style.display = "block";
  }

  function facts() {
    $("#lset").textContent = L.state.set || "Timeline";
    $("#lfacts").textContent = [L.state.tempo ? `${+(+L.state.tempo).toFixed(2)} BPM` : "", L.song ? `${L.song.bars} bars` : ""].filter(Boolean).join(" · ");
  }

  // ---- the caption --------------------------------------------------------------------------------------------------
  let capTimer = 0;
  function caption(p, bad) {
    const c = $("#tlcap"), tr = document.querySelector(".ruler .tr");
    clearTimeout(capTimer);
    c.className = bad ? "bad" : "";
    c.innerHTML = `<q>${esc(p.cmd)}</q>${esc(p.say || "")}`;
    c.hidden = false;
    const o = $("#tl").getBoundingClientRect();
    let x = 12;
    if (tr && p.bar != null) {
      const r = tr.getBoundingClientRect();
      x = r.left - o.left + r.width * Math.max(0, Math.min(100, xb(p.bar))) / 100 - 14;
    }
    x = Math.max(6, Math.min(x, o.width - c.offsetWidth - 6));
    c.style.left = `${x}px`;
    capTimer = setTimeout(() => { c.classList.add("fade"); capTimer = setTimeout(() => { c.hidden = true; }, 450); }, Math.max(5000, (p.say || "").length * 90));
  }
  $("#tl").addEventListener("click", e => {
    const b = e.target.closest("[data-pin]");
    if (b) caption(L.pins[+b.dataset.pin]);
  });

  // ---- the agent's actions --------------------------------------------------------------------------------------------
  const BLOCK = /```line\s*\n([\s\S]*?)```/g;
  function parse(text) {
    let acts = [];
    for (const m of text.matchAll(BLOCK)) {
      try { const j = JSON.parse(m[1]); acts = acts.concat(Array.isArray(j) ? j : [j]); } catch (e) { /* a block that does not parse does nothing */ }
    }
    const say = text.replace(BLOCK, "").replace(/```line[\s\S]*$/, "").replace(/[*_`#]/g, "").replace(/\s+/g, " ").trim();
    return {say, acts: acts.filter(a => a && typeof a === "object")};
  }
  const barsOf = a => {
    if (a.bars === "all") return "all";
    if (Array.isArray(a.bars) && a.bars.length && a.bars.every(Number.isFinite)) return [Math.min(...a.bars), Math.max(...a.bars)];
    if (Number.isFinite(a.bar)) return [a.bar, a.bar];
    return null;
  };

  // `live`: this answer just came, so the transport and the focus happen too; when the page rebuilds, only what stays
  function act(acts, live) {
    for (const a of acts) {
      const bars = barsOf(a);
      if (a.do === "mark" && Array.isArray(bars)) { L.marks = L.marks.filter(m => !(m.bars[0] === bars[0] && m.bars[1] === bars[1])); L.marks.push({bars, label: String(a.label || ""), tone: ["acc", "pin", "bad"].includes(a.tone) ? a.tone : ""}); }
      else if (a.do === "note" && Array.isArray(bars)) L.notes.push({bars, label: String(a.label || "")});
      else if (a.do === "clear") {
        const w = a.what || "marks";
        if (w === "marks" || w === "all") { L.marks = []; L.notes = []; }
        if (w === "lanes" || w === "all") L.lanes = [];
        if (w === "all") L.view = null;
      }
      else if (a.do === "lane" && a.name) {
        L.lanes = L.lanes.filter(l => l.name !== a.name);
        if (!a.off && a.file) L.lanes.push({name: String(a.name), file: String(a.file), bpm: +a.bpm || null, at: Number.isFinite(a.at) ? a.at : 1, shape: null});
      }
      else if (a.do === "focus") L.view = bars === "all" || !bars ? null : [Math.max(1, bars[0]), Math.max(bars[0], bars[1])];
      else if (live && a.do === "play") { const b = Array.isArray(bars) ? bars[0] : null; (b ? command("transport", {action: "seek", beat: (b - 1) * per()}) : Promise.resolve()).then(() => command("transport", {action: "play"})); }
      else if (live && a.do === "stop") command("transport", {action: "stop"});
    }
  }
  const firstBar = acts => { for (const a of acts) { const b = barsOf(a); if (Array.isArray(b)) return b[0]; } return null; };

  async function measureLanes() {
    for (const l of L.lanes) {
      if (l.shape || l.error) continue;
      const key = `${l.file}|${l.bpm || ""}`;
      if (!L.shapes.has(key)) L.shapes.set(key, command("render.measure", {file: l.file, detail: "shape", ...(l.bpm ? {bpm: l.bpm} : {})}));
      const r = await L.shapes.get(key);
      if (r.ok && r.body.bars) l.shape = r.body; else l.error = (r.body && r.body.error) || "could not measure";
      draw();
    }
  }

  // ---- the conversation -------------------------------------------------------------------------------------------
  function busy(on, what) {
    L.running = on;
    $("#cmdstate").hidden = !on;
    $("#cmdgo").classList.toggle("stop", on);
    $("#cmdgo").setAttribute("aria-label", on ? "Stop" : "Send");
    $("#cmdicon").setAttribute("d", on ? "M7 7h10v10H7z" : "M4 12h13M12 6l6 6-6 6");
    if (what) $("#cmdwhat").textContent = what;
    if (on && !L.started) L.started = Date.now();
    if (!on) L.started = 0;
  }
  setInterval(() => { if (L.running && L.started) $("#cmdsec").textContent = `${Math.round((Date.now() - L.started) / 1000)} s`; }, 500);

  const TOOL_WORDS = [[/state/i, "Reading Live"], [/bounce/i, "Bouncing"], [/measure/i, "Measuring"], [/change_live/i, "Changing Live"], [/propose/i, "Asking you"], [/Bash|shell/i, "Working"], [/Read|Grep|Glob/i, "Reading files"]];
  const toolWord = n => (TOOL_WORDS.find(([r]) => r.test(n || "")) || [0, "Working"])[1];

  // one event of the transcript; `live` when it arrives now rather than in the replay
  function take(e, live) {
    if (e.type === "prompt") { L.turn = {cmd: e.text.replace(/\n\n\[timeline:[^\]]*\]$/, ""), text: ""}; if (live) busy(true, "Thinking"); return; }
    if (!L.turn) return;
    if (e.type === "message" && e.role === "assistant") { L.turn.text = e.delta ? L.turn.text + e.content : e.content; return; }
    if (e.type === "tool_use" && live) return busy(true, toolWord(e.tool_name));
    if (e.type === "run_end" || e.type === "error") {
      const {say, acts} = parse(L.turn.text);
      const failed = e.type === "error" || (e.error && !say);
      act(acts, live);
      const p = {bar: firstBar(acts), cmd: L.turn.cmd, say: say || (failed ? "That did not work." : "Done.")};
      if (p.bar == null) p.bar = (L.view || [1])[0];
      L.pins.push(p);
      if (L.pins.length > 40) L.pins.shift();
      L.turn = null;
      if (live) { busy(false); draw(); caption(p, failed); measureLanes(); }
    }
  }

  async function openConversation() {
    const m = await (await fetch(`${API}/main?kind=line`)).json();
    L.sid = m.session.id;
    const page = await (await fetch(`${API}/sessions/${L.sid}/events?turns=200`)).json();
    for (const e of page.events || []) take(e, false);
    L.next = page.next || 0;
    if (page.running) busy(true, "Working");
    draw(); measureLanes();
    const es = new EventSource(`${API}/sessions/${L.sid}/stream?from=${L.next}`);
    es.onmessage = ev => take(JSON.parse(ev.data), true);
    es.addEventListener("state", ev => { const s = JSON.parse(ev.data); if (!s.running && L.running && !L.turn) busy(false); });
  }

  $("#cmd").addEventListener("submit", async e => {
    e.preventDefault();
    if (L.running) { await fetch(`${API}/sessions/${L.sid}/stop`, {method: "POST"}); return; }
    const text = $("#cmdin").value.trim();
    if (!text || !L.sid) return;
    const [a, z] = span();
    const ctx = `[timeline: ${L.state.set || "?"}, bars ${a}-${z} in view${L.lanes.length ? `; lanes: ${L.lanes.map(l => `${l.name} = ${l.file}`).join("; ")}` : ""}]`;
    busy(true, "Sending");
    const r = await fetch(`${API}/sessions/${L.sid}/messages`, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify({prompt: `${text}\n\n${ctx}`, engine: "claude", mode: "auto"})});
    if (r.ok) $("#cmdin").value = "";
    else { busy(false); const b = await r.json().catch(() => ({})); caption({bar: null, cmd: text, say: b.error || "The agent did not start."}, true); }
  });

  // ---- Live ---------------------------------------------------------------------------------------------------------
  async function readSong() {
    const r = await command("arrangement.read");
    $("#tl").classList.remove("is-loading");
    if (r.ok) { L.song = r.body; facts(); draw(); }
  }
  function live() {
    const es = new EventSource("/events?app=1");
    es.onmessage = ev => {
      const m = JSON.parse(ev.data);
      if (m.t === "full") { L.state = m.state || {}; facts(); head(); }
      else if (m.t === "pos") { L.state.pos = m.b; L.state.playing = m.p; head(); }
      else if (m.t === "arr") readSong();
      else if (m.t === "song") { L.view = null; readSong(); }
    };
  }
  window.addEventListener("resize", () => draw());
  readSong().then(live);
  openConversation().catch(() => caption({bar: null, cmd: "", say: "The agent's conversation could not be opened."}, true));
  window.zpktLine = L;
})();
