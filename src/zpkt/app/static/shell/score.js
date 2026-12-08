// A MIDI clip as music notation (Anthony, 7 December 2026: "a view in timeline where I click on a clip and shows
// that clip in detail. And I want it have music notation option for midi clips").
//
// Score.abc(notes, opts) writes the clip as ABC text, which the page draws with abcjs (vendored as
// abcjs-basic-min.js; only its engraver is used, never its synth: no sound is made in the browser). Notes are
// [pitch, start, length, velocity] in the clip's own beats, opts {from, to, beatsPerBar, pads}. What it does:
//   - rounds every start and end to a 16th (a note never vanishes: it keeps at least a 16th);
//   - picks the key from the pitches (Krumhansl-Kessler), C when fewer than three pitch classes play or nothing fits;
//   - spells by the key (a minor key's leading tone sharp), and writes an accidental only where the bar needs one;
//   - writes treble, bass, or both (split at middle C) by the range played; a low part (middle note under E2)
//     on a bass staff an octave down, so it reads with fewer ledger lines;
//   - ends a note at the next onset when it runs into it by a beat or less and under half its length (legato
//     is not a chord);
//   - cuts a staff at every start and end of a note and at every bar, each piece a chord or a rest, held notes tied,
//     and a piece into lengths a player reads (shorter than a beat stays inside its beat; a beat or more starts on a
//     beat; a half or longer on the half bar);
//   - a drum rack's clip (opts.pads, pitch -> pad name) goes on a percussion staff: kick low, snare in the middle,
//     cymbals and hats above with x heads, others in the free places.
(() => {
  "use strict";
  const LETTER = {C: 0, D: 2, E: 4, F: 5, G: 7, A: 9, B: 11};
  const SHARPS = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"];
  const FLATS = ["C", "Db", "D", "Eb", "E", "F", "Gb", "G", "Ab", "A", "Bb", "B"];
  const SIG = {0: 0, 7: 1, 2: 2, 9: 3, 4: 4, 11: 5, 6: 6, 5: -1, 10: -2, 3: -3, 8: -4, 1: -5};  // major tonic -> sharps (+) or flats (-)
  const MAJOR = {0: "C", 7: "G", 2: "D", 9: "A", 4: "E", 11: "B", 6: "F#", 5: "F", 10: "Bb", 3: "Eb", 8: "Ab", 1: "Db"};
  const MINOR = {0: "Am", 7: "Em", 2: "Bm", 9: "F#m", 4: "C#m", 11: "G#m", 6: "D#m", 5: "Dm", 10: "Gm", 3: "Cm", 8: "Fm", 1: "Bbm"};  // by the relative major
  const KMAJ = [6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88];
  const KMIN = [6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17];
  const LENGTHS = [16, 12, 8, 6, 4, 3, 2, 1];  // in 16ths: whole, dotted half, half, dotted quarter, quarter, ...

  function corr(x, y) {
    const n = x.length, mx = x.reduce((s, v) => s + v, 0) / n, my = y.reduce((s, v) => s + v, 0) / n;
    let sxy = 0, sxx = 0, syy = 0;
    for (let i = 0; i < n; i++) { sxy += (x[i] - mx) * (y[i] - my); sxx += (x[i] - mx) ** 2; syy += (y[i] - my) ** 2; }
    return sxx && syy ? sxy / Math.sqrt(sxx * syy) : 0;
  }

  // the key: {name for K:, sig, tonic pc, minor}
  function key(notes) {
    const w = new Array(12).fill(0);
    for (const n of notes) w[n.p % 12] += n.e - n.s;
    const none = {name: "C", sig: 0, tonic: 0, minor: false};
    if (w.filter(Boolean).length < 3) return none;
    let best = null;
    for (let t = 0; t < 12; t++) {
      for (const minor of [false, true]) {
        const prof = minor ? KMIN : KMAJ, r = corr(w, w.map((_, k) => prof[(k - t + 12) % 12]));
        if (!best || r > best.r) best = {t, minor, r};
      }
    }
    if (best.r < 0.5) return none;
    const rel = best.minor ? (best.t + 3) % 12 : best.t;
    return {name: best.minor ? MINOR[rel] : MAJOR[rel], sig: SIG[rel], tonic: best.t, minor: best.minor};
  }

  // the key signature's accidental for each letter
  function signature(sig) {
    const acc = {C: 0, D: 0, E: 0, F: 0, G: 0, A: 0, B: 0};
    for (let i = 0; i < Math.abs(sig); i++) acc[(sig > 0 ? "FCGDAEB" : "BEADGCF")[i]] = Math.sign(sig);
    return acc;
  }

  // pitch -> [letter, accidental] in the key
  function speller(k) {
    const acc = signature(k.sig), scale = {};
    for (const L of Object.keys(LETTER)) scale[(LETTER[L] + acc[L] + 12) % 12] = [L, acc[L]];
    if (k.minor) {  // the leading tone of a minor key: the letter below the tonic's, raised
      const tonic = scale[k.tonic], lt = (k.tonic + 11) % 12;
      if (tonic && !scale[lt]) {
        const L = "CDEFGAB"[("CDEFGAB".indexOf(tonic[0]) + 6) % 7];
        scale[lt] = [L, ((lt - LETTER[L] + 18) % 12) - 6];
      }
    }
    const table = k.sig < 0 ? FLATS : SHARPS;
    return p => {
      const pc = p % 12;
      if (scale[pc]) return scale[pc];
      const name = table[pc];
      return [name[0], name.length > 1 ? (name[1] === "#" ? 1 : -1) : 0];
    };
  }

  // one written note: the letter at its octave (ABC: C is middle C, c the octave above, C, the octave below)
  function written(p, L, a) {
    const o = Math.round((p - a - LETTER[L]) / 12) - 1;  // the octave as in C4 = 60
    return o >= 5 ? L.toLowerCase() + "'".repeat(o - 5) : L + ",".repeat(Math.max(0, 4 - o));
  }

  // [from, to) in 16ths, cut into lengths a player reads
  function pieces(x0, x1, bar) {
    const out = [];
    let p = x0;
    while (p < x1) {
      const q = p % bar, room = Math.min(x1 - p, bar - q);
      let v = 1;
      for (const c of LENGTHS) {
        if (c > room) continue;
        if (c < 4 ? (q % 4) + c > 4 : q % 4 !== 0) continue;
        if (c >= 8 && q % 8 !== 0) continue;
        v = c;
        break;
      }
      out.push([p, p + v]);
      p += v;
    }
    return out;
  }

  const len = n => (n === 1 ? "" : String(n));

  // one staff's music: notes [{p, s, e, x?}] in 16ths -> ABC tokens, bars split with |
  function staff(notes, total, bar, spell, sig, drum, shift = 0) {
    const cuts = new Set([0, total]);
    for (let b = 0; b < total; b += bar) cuts.add(b);
    for (const n of notes) { cuts.add(n.s); cuts.add(Math.min(total, n.e)); }
    const at = [...cuts].filter(x => x >= 0 && x <= total).sort((a, b) => a - b);
    const base = signature(sig);
    let marks = {}, out = "";
    for (let i = 0; i + 1 < at.length; i++) {
      const x0 = at[i], x1 = at[i + 1];
      const on = notes.filter(n => n.s <= x0 && n.e > x0);
      for (const [p0, p1] of pieces(x0, x1, bar)) {
        if (p0 % bar === 0) { if (p0) out += " | "; marks = {}; } else if (p0 % 4 === 0) out += " ";
        if (!on.length) { out += "z" + len(p1 - p0); continue; }
        const seen = new Set(), parts = [];
        for (const n of on.slice().sort((a, b) => a.p - b.p)) {
          let tok;
          if (drum) tok = (n.x ? "!style=x!" : "") + n.w;
          else {
            const [L, a] = spell(n.p), w = written(n.p + shift, L, a), now = w in marks ? marks[w] : base[L];
            tok = (a !== now ? (a > 0 ? "^" : a < 0 ? "_" : "=") : "") + w;
            marks[w] = a;
          }
          const name = drum ? n.w : tok.replace(/^[=^_]/, "");
          if (seen.has(name)) continue;
          seen.add(name);
          parts.push([tok, n.e > p1]);
        }
        // a tie follows the note's length; in a chord, each held note carries its own
        out += parts.length > 1 ? `[${parts.map(([t, h]) => t + (h ? "-" : "")).join("")}]${len(p1 - p0)}` : parts[0][0] + len(p1 - p0) + (parts[0][1] ? "-" : "");
      }
    }
    return out + " |]";
  }

  // a drum pad's place on the percussion staff, by its name, else by General MIDI, else the free places
  const DRUMS = [
    [/kick|bd\b|bass ?drum/i, [35, 36], "F", false],
    [/snare|sd\b|rim|clap/i, [37, 38, 39, 40], "c", false],
    [/hat|hh\b/i, [42, 44, 46], "g", true],
    [/crash|china|splash/i, [49, 52, 55, 57], "a", true],
    [/ride|bell/i, [51, 53, 59], "f", true],
    [/floor|low tom|tom ?3/i, [41, 43], "A", false],
    [/tom/i, [45, 47, 48, 50], "e", false],
  ];
  const FREE = ["E", "G", "B", "d", "b", "D", "C"];
  function drumPlaces(pitches, pads) {
    const out = {}, used = new Set();
    for (const p of pitches) {
      const name = (pads && pads[p]) || "";
      const hit = DRUMS.find(d => name && d[0].test(name)) || DRUMS.find(d => d[1].includes(p));
      if (hit) { out[p] = {w: hit[2], x: hit[3]}; used.add(hit[2]); }
    }
    let k = 0;
    for (const p of pitches) {
      if (out[p]) continue;
      while (k < FREE.length && used.has(FREE[k])) k++;
      out[p] = {w: FREE[k] || "C", x: false};
      used.add(FREE[k]);
      k++;
    }
    return out;
  }

  function abc(raw, opts) {
    const per = opts.beatsPerBar || 4, bar = per * 4, from = opts.from || 0;
    const span = Math.max(1 / 4, (opts.to || 0) - from);
    const total = Math.max(1, Math.ceil(Math.round(span * 4) / bar)) * bar;
    const notes = [];
    for (const [p, s, l] of raw) {
      const a = Math.round((s - from) * 4), e = Math.max(a + 1, Math.round((s + l - from) * 4));
      if (a >= total || a < 0) continue;
      notes.push({p, s: a, e: Math.min(e, total)});
    }
    const head = [`X:1`, `M:${per}/4`, `L:1/16`];
    if (opts.pads) {
      const places = drumPlaces([...new Set(notes.map(n => n.p))].sort((a, b) => a - b), opts.pads);
      for (const n of notes) Object.assign(n, places[n.p]);
      return head.concat(["K:C clef=perc", staff(notes, total, bar, null, 0, true)]).join("\n");
    }
    // legato: a note that runs a little into the next onset (up to a beat, under half the note) ends there
    const onsets = [...new Set(notes.map(n => n.s))].sort((a, b) => a - b);
    for (const n of notes) {
      const next = onsets.find(x => x > n.s);
      if (next != null && n.e > next && n.e - next <= Math.min(4, (n.e - n.s) / 2)) n.e = next;
    }
    const k = key(notes), spell = speller(k);
    // a low part goes on a bass staff an octave down (the 8 under the clef), written an octave up: fewer ledger lines
    const low = ns => { const v = ns.map(n => n.p).sort((a, b) => a - b); return v.length && v[v.length >> 1] < 40; };
    const lo = Math.min(...notes.map(n => n.p)), hi = Math.max(...notes.map(n => n.p));
    if (!notes.length || lo >= 57 || hi <= 64) {
      const clef = !notes.length || lo >= 57 ? "treble" : low(notes) ? "bass-8" : "bass";
      return head.concat([`K:${k.name} clef=${clef}`, staff(notes, total, bar, spell, k.sig, false, clef === "bass-8" ? 12 : 0)]).join("\n");
    }
    const up = notes.filter(n => n.p >= 60), down = notes.filter(n => n.p < 60);
    const deep = low(down);
    return head.concat(["%%score {1 | 2}", "V:1 clef=treble", `V:2 clef=${deep ? "bass-8" : "bass"}`, `K:${k.name}`,
      "[V:1] " + staff(up, total, bar, spell, k.sig), "[V:2] " + staff(down, total, bar, spell, k.sig, false, deep ? 12 : 0)]).join("\n");
  }

  window.Score = {abc, key: raw => key(raw.map(([p, s, l]) => ({p, s, e: s + l})))};
})();
