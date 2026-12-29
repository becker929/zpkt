// Plays rendered files, and only that: no sound is made or changed here (contrib/docs/sound.md).
// A deck is a few versions of one place in a song. They all run together, so a switch keeps the place in the music.
// A version is a list of files that start together: {url, from, gain}. `from` is the second of the song where it starts.
// `gain` only makes versions equally loud for a fair comparison. It is 1 or less.
"use strict";
const Player = (() => {
  const FADE = 0.008;
  let ctx = null, deck = null, on = null, playing = false, wanted = false, voices = new Map(), t0 = 0, rest = 0;
  const buffers = new Map(), shapes = new Map();   // url -> decoded sound; url -> how loud it is, 32 values a second
  let changed = () => {}, cut = 0, stale = false, born = 0;   // cut: when the device paused the sound. stale: do not trust this connection

  // The connection to the speaker (AudioContext). A phone can cut its output, when headphones connect for example, and it
  // still says "running" with its clock going on. Nothing tells the page. On December 29, 2026 an iPhone stayed silent until
  // the page was opened anew. So a tap that starts the music makes a new connection, if the last one is some seconds old.
  const OLD = 5000, SLOW = 4000;   // ms. Bluetooth takes a second or two to open, and that is not a fault
  const tapped = () => navigator.userActivation?.isActive ?? true;
  function connect() {
    const old = ctx;
    if (navigator.audioSession) navigator.audioSession.type = "playback";
    if (old) { old.onstatechange = null; if (playing) { rest = position(); playing = false; cut = Date.now(); } voices = new Map(); setTimeout(() => old.close().catch(() => {}), 500); }   // the new one is open by then
    const c = ctx = new (window.AudioContext || window.webkitAudioContext)();
    c.onstatechange = () => told(c); stale = false; born = Date.now();
    try { localStorage.setItem("zpkt.chat.rate", c.sampleRate); } catch { /* the next page guesses it */ }
  }
  // Only from a tap or a key press: a connection made without one stays shut. Is there one that can play?
  function wake(anew = false) {
    if (!tapped()) return ctx?.state === "running";
    if (!ctx || anew || stale || (!playing && !wanted && Date.now() - born > OLD)) connect();
    const c = ctx; if (c.state === "running") return true;
    const from = c.currentTime; c.resume().catch(() => {});
    setTimeout(() => { if (c === ctx && c.currentTime === from) { stale = true; if (playing) paused(); } }, SLOW);
    return true;
  }
  // A phone pauses the sound for a call, a lock or another app, and its clock stands still then. The keys have to say so.
  function told(c) {
    if (c !== ctx) return;
    if (c.state === "running") { if (soon()) begin(); return changed(); }
    stale = true; if (playing) paused();
  }
  function paused() { rest = position(); hush(); playing = false; cut = Date.now(); changed(); }
  const soon = () => cut && deck && !document.hidden && Date.now() - cut < 300000;   // the page is seen again, and you were not long away: the music goes on
  function back() { if (!soon() || !ctx) return; if (ctx.state === "running") begin(); else ctx.resume().catch(() => {}); }
  document.addEventListener("visibilitychange", back); addEventListener("pageshow", back);
  navigator.mediaDevices?.addEventListener?.("devicechange", () => { stale = true; });

  // "No sound?": a new connection in this tap, three beeps on it, and what the phone says of it. The music goes on after.
  function check(tell) {
    const was = playing; wake(true); cut = 0;
    const c = ctx, long = 0.9, b = c.createBuffer(1, Math.ceil(c.sampleRate * long), c.sampleRate), d = b.getChannelData(0), src = c.createBufferSource();
    for (let i = 0; i < d.length; i++) { const t = i / c.sampleRate, x = t % 0.3; d[i] = x < 0.15 ? 0.25 * Math.sin(2 * Math.PI * 880 * t) * Math.min(1, x * 200, (0.15 - x) * 200) : 0; }
    src.buffer = b; src.connect(c.destination); src.start();
    const from = c.currentTime; if (was) setTimeout(() => { if (c === ctx && !playing) begin(); }, long * 1000 + 200);
    setTimeout(() => tell([c.state, `${c.sampleRate} Hz`, `clock ${(c.currentTime - from).toFixed(2)} s`, `delay ${Math.round((c.outputLatency || c.baseLatency || 0) * 1000)} ms`,
      navigator.audioSession ? `${navigator.audioSession.type}${navigator.audioSession.state ? ` ${navigator.audioSession.state}` : ""}` : "no session", /OS (\d+_\d+)/.exec(navigator.userAgent)?.[1].replace("_", ".") || ""].filter(Boolean).join(", ")), 1000);
    changed();
  }

  // Sounds are unpacked apart from the connection, so that none is needed before the first tap.
  function unpack(raw) {
    let rate = ctx?.sampleRate; if (!rate) { try { rate = +localStorage.getItem("zpkt.chat.rate"); } catch { /* 48000 then */ } }
    const c = new (window.OfflineAudioContext || window.webkitOfflineAudioContext)(1, 1, rate || 48000);
    return new Promise((yes, no) => c.decodeAudioData(raw, yes, no));
  }

  const SHAPE = 48;
  function shape(buffer) {
    const d = buffer.getChannelData(0), n = Math.ceil(buffer.duration * SHAPE), step = d.length / n, out = new Float32Array(n);
    for (let i = 0; i < n; i++) { let m = 0; for (let j = Math.floor(i * step), e = Math.floor((i + 1) * step); j < e; j += 6) { const v = Math.abs(d[j]); if (v > m) m = v; } out[i] = m; }
    return out;
  }
  function load(url) {
    if (!buffers.has(url)) {
      const got = (async () => {
        const r = await fetch(url); if (!r.ok) throw new Error(`The sound didn't arrive (${r.status}).`);
        const b = await unpack(await r.arrayBuffer());
        shapes.set(url, shape(b)); return b;
      })();
      got.then(b => { if (buffers.has(url)) buffers.set(url, b); }, () => buffers.delete(url));
      buffers.set(url, got);
    }
    return Promise.resolve(buffers.get(url));
  }
  const here = url => buffers.get(url) instanceof AudioBuffer;
  const ready = key => !!deck && !!deck.versions[key] && deck.versions[key].every(f => here(f.url));
  const files = d => [...new Map(Object.values(d.versions).flat().map(f => [f.url, f])).values()];
  const heard = url => { const f = (deck.versions[on] || []).find(f => f.url === url); return f ? f.gain ?? 1 : 0; };

  const place = now => { const [a, b] = deck.loop; const x = (now - t0) % (b - a); return a + (x < 0 ? x + b - a : x); };
  const position = () => !deck ? 0 : playing ? place(ctx.currentTime) : rest;

  function hush(at = ctx.currentTime) {
    for (const v of voices.values()) { v.g.gain.cancelScheduledValues(at); v.g.gain.setTargetAtTime(0, at, FADE / 2); v.src.stop(at + 0.08); }
    voices = new Map();
  }
  function voice(f, at, pos) {
    const src = ctx.createBufferSource(), g = ctx.createGain(), [a, b] = deck.loop, long = b - a;
    src.buffer = buffers.get(f.url); src.loop = true; src.loopStart = a - f.from; src.loopEnd = b - f.from;
    g.gain.setValueAtTime(0, at); g.gain.setTargetAtTime(heard(f.url), at, FADE / 2);
    src.connect(g).connect(ctx.destination); src.start(at, a + (((pos - a) % long) + long) % long - f.from);
    voices.set(f.url, { src, g });
  }
  function start(at, pos) {   // every file that is here, from the same place at the same moment
    t0 = at - (pos - deck.loop[0]); playing = true; wanted = false; cut = 0;
    for (const f of files(deck)) if (here(f.url)) voice(f, at, pos);
  }
  // A new deck takes over without a stop. In its bars already: at once. Elsewhere: on the next beat, at its start.
  function show(next, key) {
    if (playing && deck && next.loop[0] === deck.loop[0] && next.loop[1] === deck.loop[1]) {   // more of the same place
      deck = next; on = key; const all = new Set(files(next).map(f => f.url)), t = ctx.currentTime;
      for (const [url, v] of voices) if (!all.has(url)) { v.g.gain.cancelScheduledValues(t); v.g.gain.setTargetAtTime(0, t + 0.04, FADE / 2); v.src.stop(t + 0.12); voices.delete(url); }
      arrived(); level(); tidy(); return;
    }
    const was = playing, now = ctx ? ctx.currentTime : 0, at0 = position();
    if (was) {
      const [a, b] = next.loop, inside = at0 >= a && at0 < b, beat = next.beat || 0.5;
      const at = inside ? now + 0.03 : now + 0.03 + (beat - (at0 + 0.03) % beat) % beat;
      hush(at); deck = next; on = key; start(at, inside ? at0 + 0.03 : a);
    } else { deck = next; on = key; rest = rest >= next.loop[0] && rest < next.loop[1] ? rest : next.loop[0]; if (wanted) begin(); }
    tidy(); changed();
  }
  function tidy() {   // a phone has little memory: only this deck's sounds stay, and those it will need (`hold`)
    const keep = new Set([...files(deck).map(f => f.url), ...(deck.hold || [])]);
    for (const url of [...buffers.keys()]) if (here(url) && !keep.has(url)) { buffers.delete(url); shapes.delete(url); }
  }
  function begin() { if (!ready(on)) { wanted = true; return; } start(ctx.currentTime + 0.04, rest); }
  function arrived() {   // more files of this deck are here
    if (!deck) return;
    if (wanted && ready(on)) begin();
    else if (playing) { const at = ctx.currentTime + 0.04; for (const f of files(deck)) if (here(f.url) && !voices.has(f.url)) voice(f, at, place(at)); }
    changed();
  }
  function play(key = on) {
    const can = wake(); if (!deck) return;
    pick(key); if (!can) return changed();   // no tap yet, so the phone lets nothing play if (!playing) begin(); changed();
  }
  function pick(key) {
    if (key === on || !deck.versions[key]) return;
    on = key; level();
  }
  function level() {
    if (!playing) return;
    const t = ctx.currentTime;
    for (const [url, v] of voices) { v.g.gain.cancelScheduledValues(t); v.g.gain.setTargetAtTime(heard(url), t, FADE / 2); }
  }
  function stop() { if (playing) { rest = position(); hush(); } playing = false; wanted = false; cut = 0; changed(); }
  function seek(pos) {
    const [a, b] = deck.loop; rest = Math.max(a, Math.min(b - 0.01, pos));
    if (playing) { hush(); start(ctx.currentTime + 0.01, rest); }
  }
  function loop(region) {   // more or less of the song, without losing the place
    if (!deck) return;
    const pos = position(), was = playing; deck = { ...deck, loop: region };
    const at = pos >= region[0] && pos < region[1] ? pos : region[0];
    if (was) { hush(ctx.currentTime + 0.02); start(ctx.currentTime + 0.02, at + (at === pos ? 0.02 : 0)); } else rest = at;
    changed();
  }
  function levels(key, a, b, n) {   // n values between two seconds of the song, for the drawing
    const out = new Float32Array(n); if (!deck || !deck.versions[key]) return out;
    for (const f of deck.versions[key]) {
      const s = shapes.get(f.url); if (!s) continue; const gain = f.gain ?? 1;
      for (let i = 0; i < n; i++) { const x = (a + (b - a) * i / n - f.from) * SHAPE, y = Math.max(x + 1, x + (b - a) / n * SHAPE); let m = 0; for (let j = Math.max(0, Math.floor(x)); j < y && j < s.length; j++) if (s[j] > m) m = s[j]; out[i] += m * gain; }
    }
    return out;
  }
  return { wake, check, load, show, arrived, ready, play, stop, seek, loop, position, levels,
    long: url => here(url) ? buffers.get(url).duration : 0,
    get playing() { return playing; }, get wanted() { return wanted; }, get on() { return on; }, get deck() { return deck; }, set changed(f) { changed = f; } };
})();
