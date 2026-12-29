// Versions of a few bars, heard side by side: they start together, loop, and are equally loud. Switching doesn't restart
// them. A version is a file, or (for invented songs) a simple sound that this page makes from the song's tracks.
"use strict";
const Hear = (() => {
  const RATE = 44100, LEVEL = -20, FADE = 0.015, BARS = 4;
  let ctx = null, on = null, playing = null, began = 0, voices = {}, made = {}, gains = {};
  const amp = db => Math.pow(10, db / 20);

  // ---- a stand-in sound for each part of a song
  function noise(c, s) { const b = c.createBuffer(1, s * RATE, RATE), d = b.getChannelData(0); let x = 1; for (let i = 0; i < d.length; i++) { x = (x * 16807) % 2147483647; d[i] = x / 1073741824 - 1; } return b; }
  function hit(c, out, t, { long, loud = 1, type, freq, to, filter, at, q = 1, hiss }) {
    const g = c.createGain(), f = c.createBiquadFilter(), src = hiss ? c.createBufferSource() : c.createOscillator();
    g.gain.setValueAtTime(0, t); g.gain.linearRampToValueAtTime(loud, t + 0.003); g.gain.exponentialRampToValueAtTime(0.001, t + long);
    f.type = filter || "allpass"; f.frequency.value = at || 1000; f.Q.value = q;
    if (hiss) src.buffer = hiss; else { src.type = type; src.frequency.setValueAtTime(freq, t); if (to) src.frequency.exponentialRampToValueAtTime(to, t + long * 0.4); }
    src.connect(f).connect(g).connect(out); src.start(t); src.stop(t + long + 0.02);
  }
  const every = (steps, play) => (c, out, t, six, hiss) => steps.forEach(s => play(c, out, t + s * six, six, hiss, s));
  const PARTS = {
    kick: every([0, 4, 8, 12], (c, o, t) => hit(c, o, t, { long: 0.3, type: "sine", freq: 150, to: 48, loud: 1.4 })),
    hats: every([0, 2, 3, 4, 6, 7, 8, 10, 11, 12, 14, 15], (c, o, t, _s, n, k) => hit(c, o, t, { long: k % 4 === 2 ? 0.12 : 0.05, hiss: n, filter: "highpass", at: 8000, loud: k % 4 === 2 ? 1 : 0.5 })),
    clap: every([4, 12], (c, o, t, _s, n) => [0, 0.012, 0.024].forEach(d => hit(c, o, t + d, { long: 0.16, hiss: n, filter: "bandpass", at: 1900, loud: 1.1 }))),
    cymbal: every([2, 6, 10, 14], (c, o, t, _s, n) => hit(c, o, t, { long: 0.35, hiss: n, filter: "bandpass", at: 6500, q: 2, loud: 1.2 })),
    bass: every([2, 3, 6, 7, 10, 11, 14, 15], (c, o, t, s, _n, k) => hit(c, o, t, { long: s * 1.5, type: "sawtooth", freq: k > 9 ? 65.4 : 55, filter: "lowpass", at: 420, loud: 0.9 })),
    pad: every([0], (c, o, t, s) => [220, 261.6, 329.6].forEach(f => { const g = c.createGain(), l = c.createBiquadFilter(), v = c.createOscillator(); v.type = "sawtooth"; v.frequency.value = f; l.frequency.value = 1300; g.gain.setValueAtTime(0.0001, t); g.gain.linearRampToValueAtTime(0.22, t + s); g.gain.setValueAtTime(0.22, t + s * 15); g.gain.linearRampToValueAtTime(0.0001, t + s * 16); v.connect(l).connect(g).connect(o); v.start(t); v.stop(t + s * 16); })),
    vocal: every([0, 3, 6, 10], (c, o, t, s, _n, k) => [700, 1200, 2600].forEach((at, n) => hit(c, o, t, { long: s * 3.4, type: "sawtooth", freq: { 0: 220, 3: 246.9, 6: 261.6, 10: 196 }[k], filter: "bandpass", at, q: 6, loud: [0.9, 0.7, 0.4][n] }))),
  };

  // ---- the edits of a plan, as far as this sound can show them
  const within = (e, bar) => !e.bars || (bar >= e.bars[0] && bar < e.bars[1] + 1);
  const SHOWN = new Set(["level", "pan", "send", "send_off", "eq", "fade", "fade_in", "fade_out", "mute", "unmute", "cut"]);
  function at(track, returns, edits, bar) {
    let db = track.db, pan = track.pan, sends = track.sends.slice();
    for (const e of edits) {
      if ((e.track !== track.name && e.track !== "Main") || !within(e, bar)) continue;
      const far = e.bars ? (bar - e.bars[0]) / (e.bars[1] + 1 - e.bars[0]) : 0, k = returns.indexOf(e.return);
      if (e.do === "level") db = e.by !== undefined ? db + e.by : e.to;
      if (e.do === "mute" || e.do === "cut") db = -120;
      if (e.do === "unmute") db = Math.max(db, track.db);
      if (e.do === "fade_out") db += -60 * far * far;
      if (e.do === "fade_in") db += -60 * (1 - far) * (1 - far);
      if (e.do === "fade") db = (e.from ?? db) + (e.to - (e.from ?? db)) * far;
      if (e.do === "pan") { const wide = e.far === undefined ? 1 : e.far > 1 || e.unit === "%" ? e.far / 100 : e.far; pan = e.side === "center" ? 0 : (e.side === "left" ? -wide : wide); }
      if (e.do === "send" && k >= 0) sends[k] = e.by !== undefined ? sends[k] + e.by : e.unit === "%" ? 20 * Math.log10(Math.max(e.to, 1) / 100) : e.to;
      if (e.do === "send_off" && k >= 0) sends[k] = -120;
    }
    return { gain: amp(db), pan: Math.max(-1, Math.min(1, pan)), sends: sends.map(amp) };
  }
  // The bars to hear: from two before the first change on, or the end of a fade, or the busiest place.
  function place(song, lists) {
    const e = lists.flat().find(e => e.bars);
    const from = e ? (e.do.startsWith("fade") ? e.bars[1] - 1 : e.bars[0] - 2) : 33;
    const first = Math.max(1, Math.min(from, song.bars - BARS + 1));
    return [first, first + BARS - 1];
  }
  async function render(song, edits, [first, last]) {
    const six = 60 / song.tempo / 4, bar = six * 16, long = bar * (last - first + 1);
    const c = new OfflineAudioContext(2, Math.round(long * RATE), RATE), hiss = noise(c, 1), returns = song.tracks.filter(t => t.kind === "return").map(t => t.name);
    const wet = [c.createConvolver(), c.createDelay(2)], tail = c.createBuffer(2, RATE * 1.6, RATE);
    for (let ch = 0; ch < 2; ch++) { const d = tail.getChannelData(ch), n = hiss.getChannelData(0); for (let i = 0; i < d.length; i++) d[i] = n[(i * (ch + 3)) % n.length] * Math.pow(1 - i / d.length, 3) * 0.25; }
    wet[0].buffer = tail; wet[1].delayTime.value = six * 3; const again = c.createGain(); again.gain.value = 0.35; wet[1].connect(again).connect(wet[1]);
    wet.forEach(w => w.connect(c.destination));
    for (const t of song.tracks) {
      if (!PARTS[t.role]) continue;
      let into = c.createGain(); const start = into, fader = c.createGain(), side = c.createStereoPanner(), sends = wet.map(w => { const g = c.createGain(); fader.connect(g).connect(w); return g; });
      for (const e of edits.filter(e => e.do === "eq" && e.track === t.name)) {
        const f = c.createBiquadFilter(); f.type = { hp: "highpass", lp: "lowpass", bell: "peaking", ls: "lowshelf", hs: "highshelf" }[e.band]; f.frequency.value = e.hz; if (e.db !== undefined) f.gain.value = e.db; into.connect(f); into = f;
      }
      into.connect(fader).connect(side).connect(c.destination);
      for (let s = 0; s <= (last - first + 1) * 16; s++) {
        const v = at(t, returns, edits, first + s / 16), when = s * six;
        [[fader.gain, v.gain], [side.pan, v.pan], ...sends.map((g, k) => [g.gain, v.sends[k] ?? 0])].forEach(([p, x]) => s ? p.setTargetAtTime(x, when, 0.004) : p.setValueAtTime(x, 0));
      }
      for (let b = first; b <= last; b++) if (t.plays.some(([a, z]) => b >= a && b <= z)) PARTS[t.role](c, start, (b - first) * bar, six, hiss);
    }
    return c.startRendering();
  }

  // ---- how loud: the mean square after the two filters of ITU-R BS.1770, without its gates
  async function loudness(buffer) {
    const c = new OfflineAudioContext(2, buffer.length, RATE), src = c.createBufferSource(), shelf = c.createBiquadFilter(), low = c.createBiquadFilter();
    src.buffer = buffer; shelf.type = "highshelf"; shelf.frequency.value = 1500; shelf.gain.value = 4; low.type = "highpass"; low.frequency.value = 38; low.Q.value = 0.5;
    src.connect(shelf).connect(low).connect(c.destination); src.start();
    const got = await c.startRendering(); let sum = 0, peak = 0;
    for (let ch = 0; ch < 2; ch++) { const d = got.getChannelData(ch), raw = buffer.getChannelData(Math.min(ch, buffer.numberOfChannels - 1)); for (let i = 0; i < d.length; i++) { sum += d[i] * d[i]; peak = Math.max(peak, Math.abs(raw[i])); } }
    return { db: 10 * Math.log10(sum / got.length + 1e-9), peak };
  }

  // ---- what the page calls
  async function make(versions) {  // {name: {song, edits, bars} or {url}}; the first is what the others are held against
    const names = Object.keys(versions), fresh = {}, loud = {};
    for (const n of names) {
      const v = versions[n];
      fresh[n] = v.url ? await context().decodeAudioData(await (await fetch(v.url)).arrayBuffer()) : await render(v.song, v.edits, v.bars);
      loud[n] = await loudness(fresh[n]);
    }
    const gain = Object.fromEntries(names.map(n => [n, LEVEL - loud[n].db]));
    const over = Math.max(0, ...names.map(n => 20 * Math.log10(Math.max(loud[n].peak, 1e-6)) + gain[n] + 1));
    names.forEach(n => { gain[n] -= over; });
    made = fresh; gains = gain;
    if (playing) start(playing);
    return Object.fromEntries(names.map(n => [n, Math.round((gain[n] - gain[names[0]]) * 10) / 10]));
  }
  function context() {
    if (!ctx) { ctx = new (window.AudioContext || window.webkitAudioContext)({ sampleRate: RATE }); if (navigator.audioSession) navigator.audioSession.type = "playback"; }
    return ctx;
  }
  function start(name) {
    const c = context(), now = c.currentTime, first = !playing, long = Object.values(made)[0].duration;
    if (first) began = now;
    quiet(now);
    voices = {};
    for (const [n, buffer] of Object.entries(made)) {
      const src = c.createBufferSource(), g = c.createGain(); src.buffer = buffer; src.loop = true;
      g.gain.setValueAtTime(0, now); g.gain.linearRampToValueAtTime(n === name ? amp(gains[n]) : 0, now + FADE);
      src.connect(g).connect(c.destination); src.start(now, (now - began) % long); voices[n] = { src, g };
    }
    playing = name;
  }
  function quiet(now) { for (const v of Object.values(voices)) { v.g.gain.cancelScheduledValues(now); v.g.gain.setTargetAtTime(0, now, FADE / 3); v.src.stop(now + 0.1); } }
  function play(name) {
    if (!made[name]) return;
    const c = context(); c.resume();
    if (!playing) start(name);
    else { const now = c.currentTime; for (const [n, v] of Object.entries(voices)) { v.g.gain.cancelScheduledValues(now); v.g.gain.setTargetAtTime(n === name ? amp(gains[n]) : 0, now, FADE / 3); } playing = name; }
    if (on) on();
  }
  function stop() { if (playing) quiet(context().currentTime); voices = {}; playing = null; if (on) on(); }
  return { make, play, stop, place, shows: e => SHOWN.has(e.do), get playing() { return playing; }, set changed(f) { on = f; } };
})();
