// Plays rendered files, and only that: no sound is made or changed here (contrib/docs/sound.md).
// A deck is a few versions of one place in a song. They all run together, so a switch keeps the place in the music.
// A version is a list of files that start together: {url, from, gain}. `from` is the second of the song where it starts.
// `gain` only makes versions equally loud for a fair comparison. It is 1 or less.
"use strict";
const Player = (() => {
  const FADE = 0.008;
  let ctx = null, deck = null, on = null, playing = false, wanted = false, voices = new Map(), t0 = 0, rest = 0;
  const buffers = new Map(), shapes = new Map();   // url -> decoded sound; url -> how loud it is, 32 values a second
  let changed = () => {};

  // The connection to the speaker (AudioContext). A phone cuts it for another app, a call or headphones, and says little
  // of it: it can stand still and say "running", or never answer resume(). On December 29, 2026 an iPhone had sound again
  // only when the page was opened anew. So here:
  // - Only a clock that moves counts as sound, not what the phone says.
  // - There is one connection at a time. A new one is made in a tap, after the old one is shut, as a new page would.
  // - On an iPhone or iPad the page lets go of the speaker by itself when it is left, so nothing is torn off.
  let cut = 0, stale = false, born = 0, turn = 0, asks = false;   // cut: since when the music waits to go on. asks: only a tap brings it back
  const OLD = 5000, SLOW = 4000, AWAY = 600000;   // ms. Bluetooth takes a second or two to open, and that is not a fault
  const TRIES = [0, 300, 700, 1500], LOOK = 300;
  const phone = /iP(hone|ad|od)/.test(navigator.userAgent) || (/Mac/.test(navigator.userAgent) && navigator.maxTouchPoints > 1);
  const pause = ms => new Promise(r => setTimeout(r, ms));
  const opens = c => { try { c.resume().catch(() => {}); } catch { /* it is shut */ } };
  function connect() {
    const s = navigator.audioSession; if (s) { s.type = "auto"; s.type = "playback"; }
    const c = ctx = new (window.AudioContext || window.webkitAudioContext)();
    c.onstatechange = () => told(c); stale = asks = false; born = Date.now();
    try { localStorage.setItem("zpkt.chat.rate", c.sampleRate); } catch { /* the next page guesses it */ }
  }
  function drop() {
    if (playing) { rest = position(); playing = false; cut = Date.now(); }
    const c = ctx; ctx = null; voices = new Map(); turn++;
    if (c) { c.onstatechange = null; try { c.close().catch(() => {}); } catch { /* it is shut */ } }
  }
  // Only from a tap or a key press: a connection made without one stays shut.
  function wake(anew = false) {
    if (ctx && (anew || stale || ctx.state === "closed" || (!playing && !wanted && Date.now() - born > OLD))) drop();
    if (!ctx) connect();
    asks = false;
    const c = ctx, from = c.currentTime; if (c.state !== "running") opens(c);
    setTimeout(() => { if (c !== ctx || c.currentTime !== from || document.hidden) return; const was = playing; drop(); if (was) asks = true; changed(); }, SLOW);
  }
  const soon = () => !!cut && !!deck && !document.hidden && Date.now() - cut < AWAY;   // you were not long away: the music goes on
  async function moves(c) { const from = c.currentTime; await pause(LOOK); return c.state === "running" && c.currentTime > from; }
  // The music goes on from where it was, if the phone gives the speaker back. Else the page asks for a tap.
  async function goOn() {
    const mine = ++turn, c = ctx, still = () => mine === turn && c === ctx && soon() && !playing;
    for (const [n, ms] of (c && c.state !== "closed" ? TRIES : []).entries()) {
      if (n === 2) { asks = true; changed(); }   // a tap helps now already, and the tries go on
      await pause(ms); if (!still()) return;
      if (c.state !== "running") opens(c);
      if (await moves(c)) { if (still()) { begin(); changed(); } return; }
    }
    if (!still()) return;
    drop(); asks = true; changed();
  }
  function told(c) {
    if (c !== ctx) return;
    if (c.state === "running") { if (soon() && !playing) goOn(); return changed(); }
    stale = true; if (playing) { paused(); goOn(); }
  }
  function paused() { rest = position(); hush(); playing = false; cut = Date.now(); changed(); }
  function away() {
    if (!document.hidden) return back();
    if (!phone || !ctx) return;
    if (playing) paused();
    turn++; try { ctx.suspend().catch(() => {}); } catch { /* it is shut */ }
  }
  function back() { if (soon() && !playing) goOn(); }
  document.addEventListener("visibilitychange", away); addEventListener("pageshow", back); addEventListener("focus", back);
  navigator.mediaDevices?.addEventListener?.("devicechange", () => { stale = true; });
  let last = -1;   // a clock that stands still while the key says Stop
  setInterval(() => {
    const now = playing && !document.hidden ? ctx.currentTime : -1;
    if (now >= 0 && now === last && Date.now() - born > SLOW) { stale = true; paused(); goOn(); }
    last = now;
  }, 1000);
  // Any tap on the page does, when it asks for one. The keys of a card do it themselves.
  document.addEventListener("click", e => { if (asks && !e.target.closest?.(".play,.key,.hear")) { wake(); if (deck) begin(); changed(); } }, true);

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
  // A phone that is put away cuts what is on its way. That is no fault of the sound: it is asked for again.
  async function bring(url) {
    for (let n = 1; ; n++) {
      try { return await fetch(url); } catch (e) { if (n > 5) throw e; }
      await pause(500 * n);
    }
  }
  function load(url) {
    if (!buffers.has(url)) {
      const got = (async () => {
        const r = await bring(url); if (!r.ok) throw new Error(`The sound didn't arrive (${r.status}).`);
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
    t0 = at - (pos - deck.loop[0]); playing = true; wanted = asks = false; cut = 0;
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
  function begin() { if (!ready(on)) { wanted = true; return; } if (!ctx) { cut = Date.now(); asks = true; wanted = false; return; } start(ctx.currentTime + 0.04, rest); }
  function arrived() {   // more files of this deck are here
    if (!deck) return;
    if (wanted && ready(on)) begin();
    else if (playing) { const at = ctx.currentTime + 0.04; for (const f of files(deck)) if (here(f.url) && !voices.has(f.url)) voice(f, at, place(at)); }
    changed();
  }
  function play(key = on) {
    wake(); if (!deck) return;
    pick(key); if (!playing) begin(); changed();
  }
  function go(key) {   // the same without a tap, when an answer arrives. It waits until you are back, or for a tap
    if (!deck) return;
    pick(key);
    if (!playing) { if (ctx?.state === "running" && !document.hidden) begin(); else { cut = Date.now(); if (!document.hidden) goOn(); } }
    changed();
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
  function stop() { if (playing) { rest = position(); hush(); } playing = wanted = asks = false; cut = 0; turn++; changed(); }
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
  return { wake, check, load, show, arrived, ready, play, go, stop, seek, loop, position, levels,
    long: url => here(url) ? buffers.get(url).duration : 0,
    get playing() { return playing; }, get wanted() { return wanted; }, get asks() { return asks; }, get on() { return on; }, get deck() { return deck; }, set changed(f) { changed = f; } };
})();
