// The chat page. You type, the edit is made, and its card plays the song before and after it at the same place.
// A vague ask gets a card with versions beside the song as it is now. What each one does shows after the pick.
// zpkt.app.chat_page gives the answers, and zpkt.daw.chat makes them.
// Where the server names its models (zpkt-chat, in Rust), each one has a button, and a message can go to several of them at any
// time. A turn is one message with all its answers: a text area for each model, and one card with the versions of all.
"use strict";
(() => {
  const $ = id => document.getElementById(id);
  const make = (tag, props = {}, ...kids) => { const e = Object.assign(document.createElement(tag), props); e.append(...kids.filter(k => k !== null && k !== undefined)); return e; };
  const button = (text, onclick, props = {}) => make("button", { type: "button", textContent: text, onclick, ...props });
  const WIDE = 32, OLD = ["before", "now"];   // bars around the place; the names of the song without the edit
  const FEW = 2, PAGE = 20;   // lines before "More"; turns shown initially and per "Show earlier" tap
  const LOUD = new Map();   // the mark of a whole song: the bars that have sound, once zpkt has measured them
  const ICON_SVG = {
    lightning: '<svg class="mk-svg" viewBox="0 0 22 18" aria-hidden="true"><polygon points="2,1 20,1 18,4.5 9.5,13.5 20,13.5 18.5,17 2,17 4,13.5 12.5,4.5 2,4.5" fill="currentColor"/></svg>',
    superfast: '<svg class="mk-svg wide" viewBox="0 0 58 18" aria-hidden="true"><path d="M12,3H4L2,6.5L4,9.5H10L12,12.5L10,15H2 M16,15V3L21.5,10.5L27,3V15 M41,3H33L31,6.5L33,9.5H39L41,12.5L39,15H31 M45,15V3L50.5,10.5L56,3V15" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linejoin="miter" stroke-linecap="square"/></svg>',
    power: '<svg class="mk-svg med" viewBox="0 0 34 18" aria-hidden="true"><path d="M2,3H14 M8,3V15 M18,15V3L25,11L32,3V15" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linejoin="miter" stroke-linecap="square"/></svg>',
    depth: '<svg class="mk-svg wide" viewBox="0 0 46 18" aria-hidden="true"><path d="M2,3H12 M7,3V15 M16,15V3L22,11L28,3V15 M44,3H35L33,6.5L35,9.5H42L44,12.5L42,15H33" fill="none" stroke="currentColor" stroke-width="2.3" stroke-linejoin="miter" stroke-linecap="square"/></svg>',
  };
  const LEGACY_TIER = { lfm3: "lightning", deepseek: "superfast", claude: "power", smart: "depth" };
  const LETTER = { lightning: "Z", superfast: "SMSM", power: "TM", depth: "TMS", lfm3: "Z", deepseek: "SMSM", claude: "TM", smart: "TMS", zpkt: "z" };
  const ARROW = '<svg width="14" height="14" viewBox="0 0 20 20" aria-hidden="true"><path d="M10 17V4M4.5 9.5L10 4l5.5 5.5" fill="none" stroke="currentColor" stroke-width="2.6"/></svg>';
  // models: null when the server knows only one. turns: every message, also one without a card. about: the one that a tap with nothing typed asks about
  const S = { song: null, takes: [], turns: [], older: [], moreBtn: null, open: null, about: null, busy: false, going: 0, line: Promise.resolve(), on: true, models: null, to: "superfast" };

  const bar = () => 240 / S.song.tempo;                             // seconds in a bar of four beats
  const inBars = ([a, b]) => a === b ? `Bar ${a}` : `Bars ${a} to ${b}`;
  const around = a => Math.max(1, Math.min(Math.floor((a - 1) / 16) * 16 + 1, S.song.bars - WIDE + 1));   // where the wide part starts
  const wide = t => [t.start, Math.min(S.song.bars, t.end || t.start + WIDE - 1)];   // `end`: you asked for these bars
  const stands = t => t.keys.length > 1 && !OLD.includes(t.used);
  const mute = t => !!t.no_sound && !Object.keys(t.sounds).length;   // there is no sound of what was done
  const free = t => S.models ? !stands(t) || !S.takes.some(o => o !== t && stands(o) && o.land > t.land) : !S.takes.slice(S.takes.indexOf(t) + 1).some(stands);   // nothing later is in the song

  // ---- the sounds of a card
  function files(t) {   // {version: the file it plays} for the part that is shown
    const from = ((t.far ? t.start : t.bars[0]) - 1) * bar(), of = (mark, gain = 1) => ({ url: ChatApi.sound(mark, t.far ? wide(t) : null, S.song.tempo), from, gain });
    if (t.far) return Object.fromEntries(Object.entries(t.whole).map(([k, mark]) => [k, of(mark)]));
    const loud = Object.fromEntries(t.keys.map(k => [k.key, k.louder || 0])), least = t.blind ? Math.min(...Object.keys(t.sounds).map(k => loud[k])) : 0;
    return Object.fromEntries(Object.entries(t.sounds).map(([k, mark]) => [k, of(mark, t.blind && !t.meant ? 10 ** ((least - loud[k]) / 20) : 1)]));
  }
  // Loads what isn't here, the version to hear first, and shows each as it comes. What plays goes on meanwhile.
  async function sounds(t, first, play = false) {
    t.begun = [first, play];
    const turn = t.turn = (t.turn || 0) + 1, want = files(t), hold = Object.values(want).map(f => f.url), far = t.far;
    const same = t.live && Object.values(want)[0] && t.loopOf === `${Object.values(want)[0].from} ${far} ${t.end}`, here = same ? Object.fromEntries(Object.entries(t.versions).filter(([k]) => want[k])) : {};
    const one = async key => {
      const f = want[key];
      try { await Player.load(f.url); } catch (e) { if (t.turn === turn) { t.lost = e.message; draw(t); } return; }
      if (t.turn !== turn || S.open !== t) return;
      here[key] = [f]; const long = Player.long(f.url);
      if (key !== first && !here[first]) return;
      t.versions = { ...here }; t.loop = t.loopOf === `${f.from} ${far} ${t.end}` ? t.loop : [f.from, f.from + long]; t.loopOf = `${f.from} ${far} ${t.end}`; t.shown = far; t.lost = "";
      Player.show({ versions: t.versions, loop: t.loop, beat: bar() / 4, hold }, here[Player.on] && Player.deck && t.live ? Player.on : first);
      if (key === first && t.from) { Player.seek((t.from - 1) * bar()); t.from = 0; }
      if (key === first) { t.live = true; if (play) Player.go(first); if (t.sent && !t.took) t.took = performance.now() - t.sent; }
      draw(t);
    };
    if (!want[first]) return;
    await Promise.all([one(first), ...Object.keys(want).filter(k => k !== first).map(one)]);
  }

  // ---- one card
  const SIGN = { play: "M8 5v14l11-7z", stop: "M6 6h12v12H6z" };
  function card(t) {
    t.words = ""; const el = t.el = make("section", { className: "take", ariaLabel: t.message || "The song" });
    const p = t.parts = { text: make("div", { className: "text" }), what: make("div"), took: make("small"), mute: button("No sound?", () => { p.beeps.hidden = false; p.beeps.textContent = "Three beeps"; Player.check(line => { p.beeps.textContent = `You should have heard three beeps. If not, send a picture of this line: ${line}`; if (t === S.takes.at(-1) || t.id === 0) down(); }); }, { className: "mute", hidden: true }), beeps: make("p", { className: "beeps", hidden: true, role: "status" }), doubt: make("div", { className: "doubt", hidden: true }), rest: button("More", () => { t.unfolded = !t.unfolded; draw(t); if (t === S.takes.at(-1)) down(); }, { className: "rest" }), place: make("div", { className: "place" }), wave: make("div", { className: "wave" }), cv: make("canvas"), head: make("div", { className: "head" }),
      quiet: make("div", { className: "quiet", hidden: true, role: "status" }), far: make("div", { className: "far", role: "group", ariaLabel: "How much plays" }), keys: make("div", { className: "keys", role: "group", ariaLabel: "Versions" }), tells: make("p", { className: "tells", hidden: true }), keep: make("div", { className: "keep" }), why: make("div", { hidden: true }) };
    p.play = button("", toggle, { className: "play" }); p.play.innerHTML = `<svg width="24" height="24" viewBox="0 0 24 24" aria-hidden="true"><path d="${SIGN.play}" fill="currentColor"/></svg>`;
    p.near = button("", () => far(t, false)); p.all = button("", () => far(t, true));
    p.less = button("‹", () => step(t, -1), { className: "step", ariaLabel: "Earlier" }); p.more = button("›", () => step(t, 1), { className: "step", ariaLabel: "Later" });
    p.far.append(p.near, p.less, p.all, p.more); p.wave.append(p.cv, p.head);
    const at = e => { const r = p.wave.getBoundingClientRect(), [a, b] = t.loop; Player.seek(a + (b - a) * Math.max(0, Math.min(1, (e.clientX - r.left) / r.width))); };
    p.wave.onpointerdown = e => { if (!t.live) return; p.wave.setPointerCapture(e.pointerId); at(e); };
    p.wave.onpointermove = e => { if (e.buttons && p.wave.hasPointerCapture(e.pointerId)) at(e); };
    p.text.append(make("div", { className: "what" }, p.what, p.took, p.mute), p.doubt); p.place.append(p.play, p.wave, p.far);
    el.append(p.text, p.rest, p.place, p.beeps, p.quiet, p.keys, p.tells, p.keep, p.why);
    return el;
  }
  const lines = t => t.id === 0 ? ["The song now"] : !t.blind ? t.what : !t.picked ? t.meant ? ["Which of these did you mean?", ...t.keys.slice(1).map(k => `${k.name}: ${k.means}`)] : t.keys.length === 2 ? t.keys[1].says : [`${t.keys.length - 1} versions. Which one fits?`]
    : t.keys.find(k => k.key === t.used)?.says || ["None of the versions, so the song is as it was"];

  // What was done, and what to know about it. A long text folds, and "More" shows all of it.
  function words(t) {
    const p = t.parts, all = !!t.unfolded, brief = (field, whole) => !all && t.short[field] ? [t.short[field]] : whole;
    const done = t.blind || t.id === 0 ? lines(t) : brief("changed", lines(t)), after = (head, text) => text ? [`${head}. ${text}`] : [];
    const notes = [...(mute(t) ? [...done, ...brief("no_sound", [t.no_sound])] : []), S.models ? t.note : t.said, ...after("Not heard", brief("silent", [t.silent])[0]), ...t.doubts.map(d => `Check this. ${d}`), ...t.left_out.filter(d => !t.replies.some(r => r.left_out.includes(d))).map(d => `Not done. ${d}`),
      ...(t.missing.length ? brief("missing", [`Left out of the sound: ${t.missing.join("; ")}`]) : []), ...(mute(t) ? [] : after("No sound", t.no_sound)), t.lost].filter(Boolean);
    const what = mute(t) ? [stands(t) ? "Done, but it can't be played yet" : "Taken back. It can't be played yet"] : done;
    const key = JSON.stringify([what, notes, all, innerWidth]); if (t.words === key) return;   // a tap on play builds nothing anew
    t.words = key;
    const fill = (box, tag, texts) => box.replaceChildren(...texts.map((w, n) => make(tag, { textContent: w, className: all ? "" : "clip", hidden: !all && !(t.meant && tag === "div") && n >= FEW })));
    fill(p.what, "div", what); fill(p.doubt, "p", notes); p.doubt.hidden = !notes.length; p.text.classList.toggle("all", all);
    const cut = [...p.text.querySelectorAll(".clip")].some(e => e.hidden || e.scrollHeight > e.clientHeight + 2) || Object.keys(t.short).length > 0;
    p.rest.hidden = !all && !cut; p.rest.textContent = all ? "Less" : "More"; p.rest.ariaExpanded = all;
  }

  function draw(t) {
    if (S.open !== t) return;
    const p = t.parts, on = Player.on, now = Player.playing || Player.wanted;
    words(t);
    p.took.textContent = t.took ? `${(t.took / 1000).toFixed(1)} s` : ""; p.took.title = "From send to sound";
    p.place.hidden = mute(t) && !Object.keys(t.whole).length;   // nothing to play: no player
    p.play.setAttribute("aria-pressed", now); p.play.ariaLabel = now ? "Stop" : "Play"; p.play.classList.toggle("busy", Player.wanted); p.play.disabled = !t.live; if (now) p.mute.hidden = false;   // it shows once you tried to play
    p.play.querySelector("path").setAttribute("d", now ? SIGN.stop : SIGN.play);
    p.near.hidden = t.id === 0 || mute(t); p.near.textContent = t.bars.length ? inBars(t.bars) : "These bars"; p.near.setAttribute("aria-pressed", !t.far);
    p.all.textContent = t.far ? (mute(t) ? "Before, " + inBars(wide(t)).toLowerCase() : inBars(wide(t))) : S.song.bars <= WIDE ? "Whole song" : `${WIDE} bars`; p.all.setAttribute("aria-pressed", t.far); p.all.classList.toggle("waits", t.far && t.shown !== true);
    p.all.disabled = Object.keys(t.whole).length < (mute(t) ? 1 : Math.min(2, t.keys.length)); p.less.hidden = p.more.hidden = !t.far;
    p.less.disabled = t.start <= 1; p.more.disabled = wide(t)[1] >= S.song.bars;
    p.far.hidden = t.solo; p.keys.classList.toggle("solo", t.solo); p.keys.classList.toggle("list", !t.solo && t.keys.length > 2);
    p.keys.hidden = t.keys.length < 2 || mute(t);   // one sound is no choice
    if ([...p.keys.children].map(b => b.dataset.key).join() !== t.keys.map(k => k.key).join()) p.keys.replaceChildren(...t.keys.map(k => { const b = button("", () => choose(t, k.key), { className: "key" }); b.dataset.key = k.key; return b; }));
    [...p.keys.children].forEach((b, n) => {
      const k = t.keys[n], used = t.used === k.key;
      b.replaceChildren(make("span", { textContent: k.n ? `${k.n} ${k.name}` : k.name }), ...makers(t, k), ...(used ? [make("i")] : []));
      b.setAttribute("aria-pressed", !!t.live && on === k.key); b.disabled = !t.versions[k.key]; b.classList.toggle("failed", !!k.failed);
      b.ariaLabel = k.name + (makers(t, k).length ? ` by ${k.by.map(nameOf).join(" and ")}` : "") + (used ? ", in the song" : "");
    });
    if (t.seen !== on && t.live) { t.seen = on; show(p.keys, [...p.keys.children].find(b => b.dataset.key === on)); }
    const says = t.blind && (t.meant || t.picked) && !(t.picked && on === t.used) ? t.keys.find(k => k.key === on)?.says : null;
    p.tells.hidden = !says?.length; p.tells.textContent = says?.length ? `${t.keys.find(k => k.key === on).name}: ${says.join(". ")}` : "";
    quiet(t, on); keep(t, on); ends(t); wave(t);
  }
  // The version that plays comes into sight in a long list, below the row that stays at its top. The thread stays where it is.
  function show(list, row) {
    if (!row || row === list.firstElementChild || !list.classList.contains("list")) return;
    const top = row.offsetTop - list.firstElementChild.offsetHeight, end = row.offsetTop + row.offsetHeight - list.clientHeight;
    if (list.scrollTop > top) list.scrollTop = top; else if (list.scrollTop < end) list.scrollTop = end;
  }
  // The part that is shown can be silent in the song. It says so, and a tap goes to the next bars that have sound.
  function quiet(t, on) {
    const box = t.parts.quiet, mark = t.far && t.live && t.shown === true && t.whole[on], [a, b] = t.far && t.start ? wide(t) : [1, 0];
    if (mark && !LOUD.has(mark)) { LOUD.set(mark, null); ChatApi.loud(mark, S.song.tempo).then(l => { LOUD.set(mark, l); if (S.open === t) grow(t); }, () => LOUD.delete(mark)); }
    const loud = mark && LOUD.get(mark), key = loud ? `${mark} ${a} ${b}` : "";
    if (box.of === key) return;
    box.of = key; box.replaceChildren(); box.hidden = true; if (!loud) return;
    const here = loud.map(([x, y]) => [Math.max(x, a), Math.min(y, b)]).filter(([x, y]) => x <= y), sum = here.reduce((n, [x, y]) => n + y - x + 1, 0);
    if (sum * 2 >= b - a + 1) return;   // most of it is heard
    const last = here.at(-1)?.[1] || 0, next = last > b - 4 ? here.at(-1)[0] : loud.find(([x]) => x > b)?.[0], back = !next && !here.length ? loud.at(-1)?.[0] : 0, to = next || back;
    const text = !loud.length ? "The whole song is silent" : !here.length ? "Silent here" : last > b - 4 ? `Mostly silent until bar ${here.at(-1)[0]}` : `Silent from bar ${last + 1}`;
    box.append(make("p", { textContent: to || !loud.length ? text : `${text} to the end` }), ...(to ? [button(back ? `Back to bar ${to}` : `Next sound: bar ${to}`, () => jump(t, to))] : []));
    box.hidden = false;
  }
  function jump(t, to) {   // plays from that bar
    Player.wake(); t.start = Math.max(1, Math.min(to, S.song.bars - WIDE + 1)); t.end = 0; t.shown = null; t.from = to; draw(t); sounds(t, Player.on, true);
  }
  if (typeof Whole !== "undefined") Whole.play = from => { Player.wake(); listen({ from, to: 0 }); };   // from the Song tab, as if you had asked for it here
  // "Play from bar 9", "loop 1 to 8": the open card plays it, with its versions. One without the whole song makes room.
  function listen({ from, to }) {
    let t = S.open; const on = t && t.live && (t.whole[Player.on] ? Player.on : Object.keys(t.whole)[0]);
    if (!on) { t = { ...blank(), start: 1 }; open(t); }
    t.far = true; t.from = from; t.shown = null;
    t.end = to || 0; t.start = to ? from : Math.max(1, Math.min(from, S.song.bars - WIDE + 1));
    if (on) { stay(); draw(t); sounds(t, on, true); }
    else t.begun = ["now", true];   // its sound is on its way
  }
  const stay = () => { const e = S.open?.el; if (e?.isConnected && e !== $("list").lastElementChild) { $("list").append(e); down(); } };   // the player comes along
  // What is in the song, a key to put the version you hear in its place, and one to take it out again.
  function keep(t, on) {
    const p = t.parts, name = key => t.keys.find(k => k.key === key)?.name || "";
    p.keep.hidden = t.keys.length < 2;
    if (p.keep.hidden) return;
    if (t.solo) return p.keep.replaceChildren(make("p", { textContent: "To listen only" }), ...(OLD.includes(on) ? [] : [button("Write its name", () => write(name(on)), { className: "use quiet" })]),
      ...(t.keys.length > 2 ? [button(t.goes ? "Stay on this one" : "One after another", () => { t.goes = !t.goes; if (t.goes) { t.at = null; choose(t, OLD.includes(on) ? "solo1" : on, true); } draw(t); }, { className: "use quiet" })] : []));
    const offer = !mute(t) && t.live && t.versions[on] && free(t) && (on !== t.used || (t.blind && !t.picked));
    const old = t.keys[0].key, there = t.live || mute(t), under = stands(t) && !free(t);
    const text = !there ? "Making the sound" : under ? `${name(t.used)} is in the song. Undo what came later first` : mute(t) ? (stands(t) ? "The change is in the song" : "The song is as it was") : `${name(t.used)} is in the song`;
    const undo = there && stands(t) && !under && !(offer && on === old), redo = mute(t) && !stands(t) && !t.blind && free(t);
    p.keep.replaceChildren(make("p", { className: there ? "in" : "", textContent: text }),
      ...(undo ? [button("Undo", () => back(t), { className: "use quiet" })] : []), ...(redo ? [button("Redo", () => use(t, "after"), { className: "use quiet" })] : []),
      ...(offer ? [button(on === t.used ? "Keep it" : "Use it", () => use(t, on), { className: "use", ariaLabel: `${on === t.used ? "Keep" : "Use"} ${name(on)}` })] : []));
  }
  function write(name) {   // into your message, so that it can go on: "Kick 2 up 2 dB"
    const i = $("in"); i.value = `${i.value.trimEnd()} ${name} `.trimStart(); box(); i.focus(); i.setSelectionRange(i.value.length, i.value.length);
  }
  function ends(t) {   // after a pick between several: a word on why
    const p = t.parts;
    if (!(t.blind && t.picked && t.tapped) || t.asks === t.used) { p.why.hidden = !p.why.children.length; return; }
    t.asks = t.used; p.why.hidden = false;
    const box = make("input", { type: "text", placeholder: "Why this one? You can skip this", ariaLabel: "Why?", enterKeyHint: "done", autocomplete: "off", maxLength: 500 });
    const send = async () => { const words = box.value.trim(); if (!words) return; p.why.replaceChildren(make("p", { className: "noted", textContent: `“${words}”` })); try { await ChatApi.why(S.song.name, t.id, words); } catch (e) { say(e.message, true); } };
    box.onkeydown = e => { e.stopPropagation(); if (e.key === "Enter" && !e.isComposing) send(); };
    p.why.replaceChildren(make("div", { className: "why" }, box, button("Save", send))); down();
  }

  function wave(t) {
    const cv = t.parts.cv, w = cv.clientWidth, h = cv.clientHeight, dpr = devicePixelRatio || 1; if (!w || S.open !== t) return;
    cv.width = Math.round(w * dpr); cv.height = Math.round(h * dpr);
    if (!t.live) return;
    const g = cv.getContext("2d"), css = getComputedStyle(cv), color = n => css.getPropertyValue(n).trim(), [a, b] = t.loop, x = s => Math.max(0, Math.min(1, (s - a) / (b - a))) * w;
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    const lit = t.changed && [(t.changed[0] - 1) * bar(), t.changed[1] * bar()];
    if (lit) { g.fillStyle = color("--wash"); g.fillRect(x(lit[0]), 0, x(lit[1]) - x(lit[0]), h); }
    g.fillStyle = color("--hair"); const many = Math.round((b - a) / bar()), every = many > 16 ? 8 : 1;
    for (let n = every; n < many; n += every) g.fillRect(Math.round(x(a + n * bar())), 0, 1, h);
    if (lit) { g.fillStyle = color("--acc"); g.fillRect(x(lit[0]), h - 5, x(lit[1]) - x(lit[0]), 5); }
    const n = Math.floor(w / 3), v = Player.levels(Player.on, a, b, n), top = t.top = Math.max(0.01, t.top || 0, ...v); g.fillStyle = color("--ink");
    for (let i = 0; i < n; i++) { const y = Math.max(1, v[i] / top * (h - 14)); g.fillRect(i * 3, (h - 5 - y) / 2, 2, y); }
  }

  // ---- what a tap does
  const toggle = () => Player.playing || Player.wanted ? Player.stop() : Player.play();
  function choose(t, key, goes = false) { if (!goes) t.goes = false; t.heard.add(key); Player.play(key); }
  // Tracks alone, one after another: each plays through once. A tap on a key ends that.
  function next(t) {
    const [a, b] = t.loop, at = Player.position(), was = t.at; t.at = at;
    if (!t.goes || !Player.playing || was === null || was < b - 1 || at > a + 1) return;
    const all = t.keys.filter(k => k.n && t.versions[k.key]), k = all[all.findIndex(k => k.key === Player.on) + 1];
    if (k) return choose(t, k.key, true);
    t.goes = false; Player.stop(); Player.seek(a);
  }
  function far(t, all) { if (t.far === all) return; Player.wake(); t.far = all; t.end = 0; if (all && !t.start) t.start = around(t.bars[0]); draw(t); sounds(t, files(t)[Player.on] ? Player.on : t.used); }
  function step(t, way) { Player.wake(); t.start = Math.max(1, Math.min(t.start + way * 16, S.song.bars - WIDE + 1)); t.end = 0; t.shown = null; draw(t); sounds(t, Player.on); }
  function back(t) { const old = t.keys[0].key; if (t.live && t.versions[old] && Player.playing) choose(t, old); return use(t, old); }   // you hear what is in the song
  // With several models a pick can meet other news of its turn. It shows at once, and what the server says of it last holds.
  async function pick(t, key) {
    const song = S.song, mine = {}, before = S.line, base = t.base || ""; let wrong = "", last = null, done;
    t.picking = mine; t.wants = key; t.used = key; t.picked = t.tapped = true; draw(t);
    S.line = new Promise(r => { done = r; }); await before;   // one after another, in the order of the taps
    try { await ChatApi.pick(song.name, t.id, key, [...t.heard], base, n => { if (n.what === "failed") wrong = n.why; else { last = n.take; see(t, n.take, song); } }); } catch (e) { wrong = e.message; }
    done(); if (S.song !== song || t.picking !== mine) return;
    t.picking = null; [t.used, t.picked] = t.truth; t.tapped = !wrong && t.used === key; draw(t); box();
    if (wrong) say(wrong, true); else if (last && last.used !== key && last.note) grow(t);
  }
  async function use(t, key) {
    if (S.models) return pick(t, key);
    const was = [t.used, t.picked, t.tapped]; t.used = key; t.picked = t.tapped = true; draw(t);
    let wrong = "";
    try { await ChatApi.keep(S.song.name, t.id, key, [...t.heard], n => { if (n.what === "failed") wrong = n.why; else merge(t, n.take); }); } catch (e) { wrong = e.message; }
    if (wrong || t.failed) { [t.used, t.picked, t.tapped] = was; draw(t); say(wrong || t.failed, true); }
  }

  // ---- the thread
  const say = (text, bad = false) => { const e = make("div", { className: "reply" + (bad ? " bad" : ""), textContent: text }); if (bad) e.setAttribute("role", "alert"); $("list").append(e); down(); return e; };
  const said = text => { $("list").append(make("div", { className: "said", textContent: text })); down(); };
  const down = () => requestAnimationFrame(() => { $("thread").scrollTop = $("thread").scrollHeight; });
  function past(t) {   // a card from before, in one line
    const name = t.keys.length > 1 && !t.solo ? t.keys.find(k => k.key === t.used)?.name : "", line = button("", () => open(t), { className: "past" });
    line.append(make("span", { textContent: lines(t).join(", ") }), ...(name ? [make("b", { textContent: t.blind && !t.picked ? "Not picked" : name })] : []));
    line.ariaLabel = `Listen again: ${lines(t).join(", ")}`;
    return line;
  }
  function open(t, play = false) {
    const was = S.open; if (was === t) return;
    S.open = t; if (was) { was.live = false; was.el.replaceWith(was.el = past(was)); if (was.box?.isConnected) was.box.after(was.el); }
    if (t.id) S.about = t;
    const old = t.el; card(t); t.live = false; t.versions = {}; t.loopOf = ""; t.asks = t.begun = null;
    if (old) old.replaceWith(t.el); else if (t.box && t !== S.turns.at(-1)) t.box.after(t.el); else $("list").append(t.el);
    if (was) answers(was); answers(t); box();
    draw(t); if (t === S.takes.at(-1)) down(); else t.el.scrollIntoView({ block: "center" });
    if (t.id === 0) return whole(t);
    if (mute(t)) return unheard(t);
    if (Object.keys(t.sounds).length) sounds(t, t.sounds[t.used] ? t.used : Object.keys(t.sounds)[0], play);
  }
  function unheard(t) {   // no sound of the edit: the song before it can be played, if that is there
    if (!Object.keys(t.whole).length) return;
    t.far = true; t.start = t.start || around(t.bars[0] || 1); draw(t); sounds(t, Object.keys(t.whole)[0]);
  }
  async function whole(t) {   // the song as it is, some bars at a time
    try { const mark = await ChatApi.now(S.song.name); if (S.open !== t) return; if (!mark) { t.no_sound = "The song could not be rendered."; return draw(t); } t.whole = { now: mark }; draw(t); await sounds(t, "now", !!t.begun?.[1]); }
    catch (e) { t.lost = e.message; draw(t); }
  }
  const blank = () => ({ id: 0, message: "", what: [], said: "", failed: "", doubts: [], left_out: [], replies: [], note: "", rev: 0, land: 0, missing: [], short: {}, silent: "", no_sound: "", blind: false, meant: false, solo: false, used: "now", picked: false, keys: [{ key: "now", name: "Now" }], bars: [], changed: null, sounds: {}, whole: {}, versions: {}, loop: [0, 1], heard: new Set(), far: true, start: 1, end: 0, live: false });
  const taken = take => ({ ...blank(), far: false, start: 0, end: 0, ...take, took: (take.seconds.playing || 0) * 1000 });

  function grow(t) { const list = $("thread"), low = list.scrollHeight - list.scrollTop - list.clientHeight < 40; draw(t); if (low) down(); }   // you were at its end, and stay there

  function resize(take) {
    if (!take?.song_bars || !S.song || S.song.bars === take.song_bars) return;
    S.song.bars = take.song_bars;
    for (const o of [...S.takes, S.open]) if (o && o.start > S.song.bars) o.start = around(S.song.bars);
  }
  // More of an answer. The card shows it at once, and a sound that is new comes in where the music is.
  function merge(t, take) {
    resize(take);
    const had = JSON.stringify([t.sounds, t.far && t.whole]), first = !Object.keys(t.sounds).length, used = t.used, hushed = mute(t);
    const kept = Object.fromEntries(Object.entries(t.whole).filter(([k]) => !S.models || t.sounds[k] === take.sounds[k]));   // it can be made anew
    Object.assign(t, take, { whole: { ...kept, ...take.whole } }); t.truth = [take.used, take.picked];
    if (hushed && !mute(t)) t.far = false;   // it is made again, and may have a sound now
    if (S.models) { if (t.picking) { t.used = t.wants; t.picked = true; } }
    else if (t.tapped && !take.picked) { t.used = used; t.picked = true; }   // your pick is on its way, and this was sent before it
    if (S.open !== t) { if (t.el?.className === "past") t.el.replaceWith(t.el = past(t)); return; }
    grow(t);
    if (mute(t)) { if (!t.live) unheard(t); return; }
    if (had === JSON.stringify([t.sounds, t.far && t.whole]) || t.far) return;
    const next = t.keys.slice(1).find(k => t.sounds[k.key])?.key;   // the first one that is new to you
    const at = S.models && t.live ? Player.on : t.begun?.[0], gone = t.begun && !t.sounds[at];   // two versions sounded the same, so it became one edit
    if (gone && S.models && t.keys.some(k => k.key === at)) return;   // it is made anew, and comes
    if (gone && !next) return;
    if ((first || gone) && next) { t.heard.add(next); t.goes = !!take.in_order; t.at = null; sounds(t, next, first || !S.models || Player.playing || Player.wanted); }
    else if (t.live) sounds(t, t.sounds[Player.on] ? Player.on : t.used);
    else if (t.begun && t.sounds[t.begun[0]]) sounds(t, ...t.begun);   // the first one is still on its way, and these come along
  }

  // The bars that you listen to, for the answer to play the same ones. Nothing, as long as nothing was played.
  function here() {
    const t = S.open; if (!S.listened || !t || !t.live) return null;
    return { bars: t.far ? wide(t) : t.keys.find(k => k.key === Player.on)?.bars || t.bars, id: t.id, key: Player.on, at: Math.floor(Player.position() / bar() + 0.001) + 1 };
  }

  // ---- several models: each has a text area in the turn, and all their versions are in its card
  const tierKey = by => LEGACY_TIER[by] || by;
  const nameOf = by => S.models?.find(m => m.key === by || m.key === tierKey(by))?.name || by;
  const letter = by => {
    const k = tierKey(by), svg = ICON_SVG[k], el = make("em", { className: `mk ${k}`, ariaHidden: "true" });
    if (svg) el.innerHTML = svg; else el.textContent = LETTER[by] || by[0];
    return el;
  };
  const makers = (t, k) => new Set(t.replies.filter(r => !r.passed).map(r => r.by)).size > 1 ? (k.by || []).map(letter) : [];   // who made it, once there is more than one
  const RANK = { thinking: "Thinking", starting: "Starting", stopped: "Stopped" };
  function answers(t) {
    if (!t.box) return;
    const seen = S.open === t || t === S.turns.at(-1), rows = t.replies.map((r, n) => {
      const made = r.made.map(key => t.keys.find(k => k.key === key)?.name).filter(Boolean), texts = [r.said, r.failed, ...r.left_out.map(d => `Not done. ${d}`)].filter(Boolean);
      return { n, by: r.by, bad: !!r.failed, going: r.state === "thinking", state: r.passed ? `Passed to ${nameOf(r.passed)}` : RANK[r.state === "thinking" && t.starts === r.by ? "starting" : r.state] || made.join(", "), took: r.seconds ? `${r.seconds.toFixed(1)} s` : "", texts, all: !!t.whole_of?.has(n), build: r.build_item || null };
    }).filter(r => seen || r.going || r.texts.length || r.build);   // from before: only what has words
    const key = JSON.stringify([rows, innerWidth]); if (t.told === key) return; t.told = key;
    t.box.hidden = !rows.length;
    t.box.replaceChildren(...rows.map(r => {
      const more = button(r.all ? "Less" : "More", () => { (t.whole_of ||= new Set())[r.all ? "delete" : "add"](r.n); answers(t); }, { className: "rest", hidden: !r.all, ariaExpanded: r.all });
      const texts = r.texts.map((w, n) => make("p", { textContent: w, className: r.all ? "" : "clip", hidden: !r.all && n >= FEW }));
      let bq = null;
      if (r.build && r.build.id) {
        const decide = async action => {
          try {
            const got = await ChatApi.decideBuild(r.build.id, action);
            if (got.item) { t.replies[r.n].build_item = got.item; t.told = ""; answers(t); }
          } catch (e) { say(e.message, true); }
        };
        if (r.build.status === "pending_approval") {
          bq = make("div", { className: "bq" },
            make("span", { textContent: "Build-It queue" }),
            button("Approve build", () => decide("approve"), { className: "bq-ok" }),
            button("Dismiss", () => decide("dismiss"), { className: "bq-no" }));
        } else if (r.build.status === "approved") {
          bq = make("div", { className: "bq done" }, make("span", { textContent: "✓ Approved for Build-It" }));
        } else {
          bq = make("div", { className: "bq" }, make("span", { textContent: "Dismissed from Build-It queue" }));
        }
      }
      const el = make("section", { className: "ans" + (r.going ? " thinks" : "") + (r.bad ? " bad" : ""), ...(r.bad ? { role: "alert" } : {}), ariaLabel: `${nameOf(r.by)} says` },
        make("div", { className: "who" }, letter(r.by), make("b", { textContent: nameOf(r.by) }), make("span", { textContent: r.state }), make("small", { textContent: r.took }),
          r.going && t.id && r.by !== "zpkt" ? button("Stop", () => ChatApi.stop(S.song.name, t.id, r.by).catch(e => say(e.message, true)), { ariaLabel: `Stop ${nameOf(r.by)}` }) : null), ...texts, more, bq);
      el.dataset.by = r.by;
      requestAnimationFrame(() => { if (!r.all) more.hidden = !texts.some(e => e.hidden || e.scrollHeight > e.clientHeight + 2); });
      return el;
    }));
  }
  function turn(take, own = {}) {   // a message, and the place for its answers
    const t = Object.assign(taken({ seconds: {}, ...take }), { truth: [take.used, take.picked] }, own);
    said(t.message); t.box = make("div", { className: "answers", hidden: true }); $("list").append(t.box); S.turns.push(t);
    return t;
  }
  function see(t, take, song) {   // news of a turn. Those of two models can cross, so an older state is dropped
    if (S.song !== song || take.rev < t.rev) return;
    resize(take);
    const low = $("thread").scrollHeight - $("thread").scrollTop - $("thread").clientHeight < 40;
    if (t.el) merge(t, take);
    else if (!take.keys.length) Object.assign(t, take);
    else {
      const after = S.takes.findIndex(o => o.id > take.id); S.takes.splice(after < 0 ? S.takes.length : after, 0, t);
      if (t === S.turns.at(-1)) { Object.assign(t, take, { sounds: {} }); open(t); merge(t, take); }
      else { Object.assign(t, take); t.truth = [take.used, take.picked]; t.el = past(t); t.box.after(t.el); }   // late: it plays nothing and opens nothing
    }
    answers(t); if (S.open && S.open !== t) draw(S.open); box(); if (low) down();
  }
  function went(by) { S.going += by; box(); }
  function lost(t, to, why) {
    const r = t.replies.findLast(r => r.by === to && r.state === "thinking"), row = { by: to, said: "", left_out: [], made: [], ...r, state: "failed", failed: why };
    t.replies = r ? t.replies.map(o => o === r ? row : o) : [...t.replies, row]; answers(t); down();
  }
  async function hear(t, job, to, song) {
    let take = null;
    const on = n => {
      if (S.song !== song) return;
      if (n.what === "failed") return lost(t, to, n.why);
      if (n.what === "passed") to = n.take.replies.findLast(r => r.passed).passed;   // that model wasn't sure, and this is the next one's answer
      t.starts = n.what === "starting" ? to : ""; take = n.take; see(t, take, song); answers(t);
    };
    await ChatApi.follow(job, on);
    if (S.song !== song || !take || t !== S.turns.at(-1)) return;
    if (take.then && t.replies.filter(r => !r.passed).length < 2 && !take.failed) return tell(to, take.then);   // "unmute and solo the kick": the edit is made, now the solo
    if (take.plays && t.replies.filter(r => !r.passed).length < 2) listen(take.plays); else if (!t.el) stay();
  }
  async function tell(to, text, of = null) {   // a new message, or one more answer to an old one
    Player.wake(); const song = S.song, at = here();
    const t = of || turn({ message: text }, { id: 0, sent: performance.now() }); if (of) t.sent = 0;
    t.replies = [...t.replies, { by: to, state: "thinking", said: "", failed: "", left_out: [], made: [], seconds: null }];
    S.about = t; went(1); answers(t); if (S.open && S.open !== t) answers(S.open);
    if (of && t !== S.turns.at(-1)) t.box.scrollIntoView({ block: "nearest" }); else down();
    try {
      const got = await ChatApi.send(song.name, to, of ? { of: t.id } : { text }, at);
      if (S.song === song) {
        t.id = got.id; t.told = "";
        const jobs = Array.isArray(got.jobs) && got.jobs.length ? got.jobs : [{ to, job: got.job }];
        for (const j of jobs) {
          if (!t.replies.some(r => r.by === j.to && r.state === "thinking")) {
            t.replies = [...t.replies, { by: j.to, state: "thinking", said: "", failed: "", left_out: [], made: [], seconds: null }];
          }
        }
        answers(t); box();
        await Promise.all(jobs.map(j => hear(t, j.job, j.to, song).catch(e => { if (S.song === song) lost(t, j.to, e.message); })));
      }
    } catch (e) { if (S.song === song) lost(t, to, e.message); }
    if (S.song === song) went(-1);
  }
  function pills() {
    $("send").hidden = !!S.models; $("to").hidden = !S.models; if (!S.models) return;
    if (!S.models.some(m => m.key === S.to && !m.why)) S.to = S.models.find(m => !m.why)?.key || S.to;
    $("to").replaceChildren(...S.models.map(m => { const b = button("", () => submit(m.key), { className: "to" }); b.dataset.to = m.key; b.append(letter(m.key)); b.insertAdjacentHTML("beforeend", ARROW); b.append(make("small", { textContent: m.name })); return b; }));
  }
  // With words typed a button sends them. With none it asks that model about the message whose card is open.
  function aims() {
    const typed = !!$("in").value.trim(), about = !typed && S.about?.id ? S.about : null;
    $("ask").hidden = !about; $("ask").textContent = about ? `Or one more answer to “${about.message}”` : "";
    [...$("to").children].forEach((b, n) => {
      const m = S.models[n], goes = S.on && (typed || (about && !about.replies.some(r => r.by === m.key && r.state === "thinking")));
      const thinks = !!S.about?.replies.some(r => r.by === m.key && r.state === "thinking");
      b.classList.toggle("thinks", thinks); b.disabled = !m.why && !goes; b.setAttribute("aria-disabled", !!m.why); b.classList.toggle("first", m.key === S.to && !m.why);
      b.title = m.why; b.ariaLabel = m.why ? `${m.name} can't answer. ${m.why}` : about ? `Ask ${m.name} too` : `Send to ${m.name}`;
    });
  }

  // ---- a message
  async function send(text, going = null) {
    S.busy = true; box(); said(text); if (!going) Player.wake();
    const sent = performance.now(), wait = say("Thinking"); wait.classList.add("thinks"); let t = null, take = null;
    const on = n => {
      if (n.what === "failed") { wait.remove(); return say(n.why, true); }
      take = n.take;
      if (n.what === "starting") wait.textContent = "No internet. The small model on the Mac starts";
      if (!take.keys.length) return;
      wait.remove();
      if (!t) { t = { ...taken(take), sounds: {}, took: 0, sent: going ? 0 : sent }; S.takes.push(t); open(t); }
      merge(t, take);
    };
    try { await (going ? ChatApi.follow(going, on) : ChatApi.say(S.song.name, text, here(), on)); } catch (e) { say(e.message, true); }
    wait.remove();
    if (take && !t) { if (take.failed) say(take.failed, true); else say([take.said, ...take.left_out.map(d => `Not done. ${d}`)].filter(Boolean).join(" ") || "Nothing was changed."); if (take.plays) listen(take.plays); else stay(); }
    else if (take?.failed) say(take.failed, true);
    S.busy = false; box();
  }
  function undo() {   // the last thing that is in the song goes out again
    const t = S.models ? S.takes.filter(stands).sort((a, b) => a.land - b.land).at(-1) : S.takes.findLast(stands); if (!t) return say("There is nothing here to undo.");
    open(t); back(t);
  }
  function box() { $("send").disabled = S.busy || !S.on || !$("in").value.trim(); const i = $("in"); i.style.height = "52px"; if (i.scrollHeight > 54) i.style.height = i.scrollHeight + 3 + "px"; document.body.classList.toggle("works", S.busy || S.going > 0); if (S.models) aims(); }
  function submit(to = S.to) {
    const v = $("in").value.trim(), model = S.models?.find(m => m.key === to); if (S.busy || !S.on) return;
    if (model?.why) { $("ask").hidden = false; $("ask").textContent = `${model.name} can't answer. ${model.why}`; return; }
    if (model && v) { S.to = to; try { localStorage.setItem("zpkt.chat.to", to); } catch { /* the next visit starts with the usual one */ } }
    if (!v) { if (model && S.about?.id && S.about.replies.every(r => r.by !== to || r.state !== "thinking")) tell(to, "", S.about); return; }
    $("in").value = ""; box(); if (matchMedia("(pointer: coarse)").matches) $("in").blur();
    if (/^(?:undo|revert)(?:\s+(?:the\s+)?(?:last|previous|that|this)(?:\s+(?:change|edit|move|turn|one))?)?[.!]?$/i.test(v) || /^take\s+(?:it|that)\s+back[.!]?$/i.test(v)) { said(v); undo(); }
    else if (/^(?:play|stop|pause)(?: it| this| that)?(?: again)?[.!]?$/i.test(v)) { if ((v[0].toLowerCase() === "p" && v[1].toLowerCase() === "l") !== (Player.playing || Player.wanted)) toggle(); }
    else if (model) tell(to, v);
    else send(v);
  }
  $("in").oninput = box; $("send").onclick = () => submit();
  $("in").onkeydown = e => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); if ($("in").value.trim()) submit(); } };

  Player.changed = () => { $("again").hidden = !Player.asks; document.body.classList.toggle("asks", Player.asks); if (Player.playing) S.listened = true; if (S.open) draw(S.open); };
  addEventListener("keydown", e => {   // with nothing typed: space plays, the arrows switch
    if (e.metaKey || e.ctrlKey || e.altKey || $("versions").open || $("newsong").open || $("reference").open || $("options").open || e.target.closest("input,select,[role=tab]") || (e.target.closest("button") && e.key === " ") || $("in").value) return;
    const t = S.open; if (!t || !t.live) return;
    if (e.key === " ") { e.preventDefault(); toggle(); }
    if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
      const all = t.keys.filter(k => t.versions[k.key]); if (all.length < 2) return;
      e.preventDefault(); choose(t, all[(all.findIndex(k => k.key === Player.on) + (e.key === "ArrowRight" ? 1 : -1) + all.length) % all.length].key);
    }
  });
  (function tick() {
    const t = S.open; if (t && t.live) { next(t); const [a, b] = t.loop, x = (Player.position() - a) / (b - a); t.parts.head.style.transform = `translateX(${Math.max(0, Math.min(1, x)) * t.parts.wave.clientWidth}px)`; }
    requestAnimationFrame(tick);
  })();
  function keepDialogFocusVisible() {
    const el = document.activeElement;
    const dlg = el && el.closest && el.closest("dialog[open]");
    if (!dlg) return;
    const form = el.closest("form");
    requestAnimationFrame(() => {
      if (form) form.scrollIntoView({ block: "end" });
      else el.scrollIntoView({ block: "nearest" });
      const sub = form && form.querySelector("button[type=submit]");
      if (sub) {
        const vh = window.visualViewport ? visualViewport.height : innerHeight;
        const sr = sub.getBoundingClientRect();
        if (sr.bottom > vh - 4) dlg.scrollTop += sr.bottom - vh + 12;
      }
    });
  }
  addEventListener("resize", () => { if (S.open) wave(S.open); keepDialogFocusVisible(); });
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => S.open && wave(S.open));
  if (window.visualViewport) {
    const syncViewport = () => {   // pin #app to the visual viewport so iOS Safari's keyboard pan never leaves a void
      const vv = visualViewport, h = vv.height, top = Math.max(0, vv.offsetTop), up = innerHeight - h > 120;
      const app = $("app");
      app.style.position = up ? "fixed" : "";
      app.style.left = up ? "0" : "";
      app.style.right = up ? "0" : "";
      app.style.top = up ? `${top}px` : "";
      app.style.height = up ? `${h}px` : "";
      document.documentElement.classList.toggle("short", up);
      if (up) down();
      keepDialogFocusVisible();
    };
    visualViewport.addEventListener("resize", syncViewport);
    visualViewport.addEventListener("scroll", syncViewport);
  }

  // ---- versions: the song as it was at some moments. Opening one saves what is there first.
  const called = v => v.name || `Version ${v.n}`;
  const when = s => new Date(s * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
  const tells = text => { $("vsays").textContent = text; };
  function still(on) { $("versions").querySelectorAll("#vsave button, #vlist button").forEach(b => { b.disabled = on; }); }
  async function shelf() {
    const of = S.song?.name; if (!of) return;
    const all = await ChatApi.versions(of);
    if (S.song?.name !== of) return;
    $("vlist").replaceChildren(...all.map(v => make("li", {}, make("div", {}, make("b", { textContent: called(v) }), make("small", { textContent: `${when(v.saved)}, ${v.edits} edit${v.edits === 1 ? "" : "s"}` })),
      v.now ? make("small", { textContent: "In the song now" }) : button("Open", () => put(v, of), { ariaLabel: `Open ${called(v)}` }))));
    if (!all.length) tells("None yet. A version keeps the song's settings, so it is small.");
  }
  async function sheet(work) {   // one thing at a time, and what goes wrong is said here
    still(true); try { await work(); } catch (e) { tells(e.message); } still(false);
  }
  const put = (v, of) => sheet(async () => {
    if (S.song?.name !== of) return $("versions").close();
    tells(`Opening ${called(v)}`); const got = await ChatApi.putBack(of, v.n);
    if (S.song?.name !== of) return;
    $("versions").close(); await begin(of);
    say([`Opened ${called(v)}.`, got.saved && `The song from before is saved as "${called(got.saved)}".`, ...got.notes.map(n => `${n}.`)].filter(Boolean).join(" "));
  });
  $("shelf").onclick = () => { if (!S.song) return; tells(""); $("vlist").replaceChildren(); $("versions").showModal(); $("versions").focus(); sheet(async () => { await shelf(); if (S.busy) tells("A message is worked on. Saving and opening wait for it."); else if (S.going) tells("A message is worked on. Opening a version puts its answer aside."); }); };
  $("vsave").onsubmit = e => { e.preventDefault(); sheet(async () => {
    const got = await ChatApi.save(S.song.name, $("vname").value.trim()); $("vname").value = ""; await shelf();
    tells(got.new ? `Saved: ${called(got)}` : `Saved already: ${called(got)}`);
  }); };
  $("vclose").onclick = () => $("versions").close();
  $("versions").onclick = e => { if (e.target === $("versions")) $("versions").close(); };   // a tap beside it

  // ---- new song sheet (/daw/chat/new)
  async function reloadSongs(pick) {
    const got = await ChatApi.songs();
    const list = got.songs || [];
    const chosen = pick && list.includes(pick) ? pick : list[0] || "";
    $("song").replaceChildren(...list.map(n => make("option", { value: n, textContent: n, selected: n === chosen })));
    return chosen;
  }
  function checkNewSongInputs() {
    const t = Number($("ntempo").value), b = Number($("nbars").value);
    const badT = !Number.isFinite(t) || t < 40 || t > 300;
    const badB = !Number.isFinite(b) || b < 1 || b > 512;
    $("ntempo").setAttribute("aria-invalid", badT ? "true" : "false");
    $("nbars").setAttribute("aria-invalid", badB ? "true" : "false");
    const msg = badT ? "Tempo must be between 40 and 300 BPM." : badB ? "Length must be between 1 and 512 bars." : "";
    $("nsays").textContent = msg;
    $("nsays").classList.toggle("bad", !!msg);
    return !msg;
  }
  $("ntempo").oninput = checkNewSongInputs;
  $("nbars").oninput = checkNewSongInputs;
  $("new-btn").onclick = () => { $("nsays").textContent = ""; $("nsays").classList.remove("bad"); $("nname").value = ""; $("ntempo").setAttribute("aria-invalid", "false"); $("nbars").setAttribute("aria-invalid", "false"); $("newsong").showModal(); $("nname").focus(); };
  $("nclose").onclick = () => $("newsong").close();
  $("newsong").onclick = e => { if (e.target === $("newsong")) $("newsong").close(); };
  $("nform").onsubmit = async e => {
    e.preventDefault();
    const name = $("nname").value.trim(); if (!name || !checkNewSongInputs()) return;
    const tempo = Number($("ntempo").value) || 128, bars = Number($("nbars").value) || 16, starter = $("nstarter").value || "electronic";
    const btn = $("nform").querySelector("button[type=submit]");
    btn.disabled = true; $("nsays").textContent = "Creating…"; $("nsays").classList.remove("bad");
    try {
      const got = await ChatApi.createSong(name, tempo, bars, starter);
      const made = got.song?.name || name;
      $("newsong").close();
      await reloadSongs(made);
      await begin(made);
    } catch (err) { $("nsays").textContent = err.message; $("nsays").classList.add("bad"); }
    finally { btn.disabled = false; }
  };

  // ---- reference track sheet (/daw/chat/reference)
  function showRef(data) {
    const on = !!(data && data.attached);
    $("ref-btn").classList.toggle("on", on);
    $("rinfo").hidden = !on;
    if (on) {
      $("rname").textContent = `Attached: ${data.name || "reference"}`;
      $("rcomp").textContent = data.comparison?.summary || "Attached. Tap Compare in chat to hear how this song stacks up.";
    } else {
      $("rname").textContent = ""; $("rcomp").textContent = "";
    }
  }
  async function loadRef(songName) {
    if (!songName) return showRef(null);
    try {
      const got = await ChatApi.reference(songName);
      if (S.song?.name === songName) showRef(got);
      return got;
    } catch { return null; }
  }
  $("ref-btn").onclick = async () => {
    if (!S.song) return;
    $("rsays").textContent = ""; $("rform").reset();
    $("reference").showModal(); $("reference").focus();
    const got = await loadRef(S.song.name);
    if (!got || !got.attached) $("rsays").textContent = "No reference attached yet. Paste a local WAV path below.";
  };
  $("rclose").onclick = () => $("reference").close();
  $("reference").onclick = e => { if (e.target === $("reference")) $("reference").close(); };
  $("rform").onsubmit = async e => {
    e.preventDefault();
    if (!S.song) return;
    const path = $("rpath").value.trim(); if (!path) return;
    const btn = $("rform").querySelector("button[type=submit]");
    btn.disabled = true; $("rsays").textContent = "Measuring reference…";
    try {
      const got = await ChatApi.setReference(S.song.name, path);
      showRef(got); $("rform").reset(); $("rsays").textContent = "Reference attached.";
    } catch (err) { $("rsays").textContent = err.message; }
    finally { btn.disabled = false; }
  };
  $("rclear").onclick = async () => {
    if (!S.song) return;
    $("rclear").disabled = true;
    try {
      await ChatApi.clearReference(S.song.name);
      showRef(null); $("rsays").textContent = "Reference removed.";
    } catch (err) { $("rsays").textContent = err.message; }
    finally { $("rclear").disabled = false; }
  };
  $("rcompare").onclick = () => {
    $("reference").close();
    $("in").value = "How does this compare to the reference?";
    box();
    submit();
  };

  // ---- options sheet (/daw/chat/options, /daw/chat/aliases)
  function showOptions(opts) {
    const smart = !!(opts && opts.cascade_smart_slow);
    const all = !!(opts && opts.ask_all_tiers);
    $("opt-smart-slow").checked = smart;
    $("opt-ask-all").checked = all;
    const tiers = ["Lightning", "Superfast", "Power", ...(smart ? ["Depth"] : [])];
    $("opt-chain").textContent = all
      ? `All at once: ${tiers.join(" + ")}`
      : `Cascade: ${tiers.join(" → ")}`;
    $("opt-all-note").textContent = all
      ? `Active: every message triggers ${tiers.join(" + ")} simultaneously, overriding negative pass signals.`
      : "Overrides negative pass signals and triggers every enabled tier simultaneously.";
  }
  function showAliases(data) {
    const ont = data?.ontology || [];
    $("ont-list").replaceChildren(...ont.flatMap(e => [make("dt", { textContent: e.term }), make("dd", { textContent: e.meaning })]));
    const rows = [
      ...Object.entries(data?.song || {}).map(([alias, target]) => ({ scope: "song", label: "This song", alias, target })),
      ...Object.entries(data?.global || {}).map(([alias, target]) => ({ scope: "global", label: "Global", alias, target })),
    ];
    if (!rows.length) {
      $("alist").replaceChildren();
      if (!$("asays").textContent) $("asays").textContent = "No aliases yet. Add one above or type alias 'tsss' = 'Hat Offbeat' in chat.";
      return;
    }
    $("alist").replaceChildren(...rows.map(r => make("li", {},
      make("div", { className: "amain" },
        make("b", { textContent: r.alias }),
        make("span", { textContent: ` → ${r.target}` }),
        make("span", { className: "atag", textContent: r.label })),
      button("Remove", async () => {
        $("asays").textContent = `Removing “${r.alias}”…`;
        try {
          const got = await ChatApi.removeAlias(S.song?.name || "", r.scope, r.alias);
          $("asays").textContent = `Removed ${r.scope} alias “${r.alias}”.`;
          showAliases(got);
        } catch (err) { $("asays").textContent = err.message; }
      }, { ariaLabel: `Remove ${r.scope} alias ${r.alias}` }))));
  }
  async function loadOptionsSheet() {
    $("osays").textContent = ""; $("osays").classList.remove("bad");
    $("asays").textContent = ""; $("asays").classList.remove("bad");
    const [oRes, aRes] = await Promise.allSettled([ChatApi.options(), ChatApi.aliases(S.song?.name || "")]);
    if (oRes.status === "fulfilled") showOptions(oRes.value);
    else { $("osays").textContent = oRes.reason?.message || "Could not load options."; $("osays").classList.add("bad"); }
    if (aRes.status === "fulfilled") showAliases(aRes.value);
    else { $("asays").textContent = aRes.reason?.message || "Could not load aliases."; $("asays").classList.add("bad"); }
  }
  $("opts-btn").onclick = () => {
    $("aform").reset();
    $("ascope").value = S.song ? "song" : "global";
    $("options").showModal(); $("options").focus();
    loadOptionsSheet();
  };
  $("oclose").onclick = () => $("options").close();
  $("options").onclick = e => { if (e.target === $("options")) $("options").close(); };
  $("aalias").onfocus = keepDialogFocusVisible;
  $("atarget").onfocus = keepDialogFocusVisible;
  $("opt-smart-slow").onchange = async () => {
    const wanted = $("opt-smart-slow").checked;
    $("opt-smart-slow").disabled = true; $("osays").textContent = "Saving…";
    try {
      const got = await ChatApi.setOptions({ cascade_smart_slow: wanted });
      showOptions(got);
      $("osays").textContent = got.cascade_smart_slow ? "Saved: Depth (TMS) enabled in cascade." : "Saved: cascade stops at Power (TM).";
    } catch (err) {
      $("opt-smart-slow").checked = !wanted;
      showOptions({ cascade_smart_slow: !wanted, ask_all_tiers: $("opt-ask-all").checked });
      $("osays").textContent = err.message;
    } finally { $("opt-smart-slow").disabled = false; }
  };
  $("opt-ask-all").onchange = async () => {
    const wanted = $("opt-ask-all").checked;
    $("opt-ask-all").disabled = true; $("osays").textContent = "Saving…";
    try {
      const got = await ChatApi.setOptions({ ask_all_tiers: wanted });
      showOptions(got);
      $("osays").textContent = got.ask_all_tiers
        ? "Saved: all enabled tiers trigger at once, overriding negative pass signals."
        : "Saved: normal cascade order restored.";
    } catch (err) {
      $("opt-ask-all").checked = !wanted;
      showOptions({ cascade_smart_slow: $("opt-smart-slow").checked, ask_all_tiers: !wanted });
      $("osays").textContent = err.message;
    } finally { $("opt-ask-all").disabled = false; }
  };
  $("aform").onsubmit = async e => {
    e.preventDefault();
    const alias = $("aalias").value.trim(), target = $("atarget").value.trim(), scope = $("ascope").value || "song";
    if (!alias || !target) return;
    const btn = $("aform").querySelector("button[type=submit]");
    btn.disabled = true; $("asays").textContent = "Saving alias…";
    try {
      const got = await ChatApi.addAlias(S.song?.name || "", scope, alias, target);
      $("aform").reset(); $("ascope").value = scope;
      $("asays").textContent = `Saved ${scope} alias “${alias}” → “${target}”.`;
      showAliases(got);
    } catch (err) { $("asays").textContent = err.message; }
    finally { btn.disabled = false; }
  };

  // ---- pagination for long conversations: render only the latest PAGE turns initially
  function showEarlier() {
    if (!S.older.length || !S.moreBtn) return;
    const thread = $("thread"), prevH = thread.scrollHeight;
    const batch = S.older.splice(-PAGE);
    const frag = document.createDocumentFragment();
    if (S.models) {
      const addedTurns = [], addedTakes = [];
      for (const take of batch) {
        const t = Object.assign(taken({ seconds: {}, ...take }), { truth: [take.used, take.picked] });
        t.box = make("div", { className: "answers", hidden: true });
        frag.append(make("div", { className: "said", textContent: t.message }), t.box);
        addedTurns.push(t);
        if (t.keys.length) { t.el = past(t); frag.append(t.el); addedTakes.push(t); }
      }
      S.turns.unshift(...addedTurns);
      S.takes.unshift(...addedTakes);
      addedTurns.forEach(answers);
    } else {
      for (const t of batch) {
        t.el = past(t);
        frag.append(make("div", { className: "said", textContent: t.message }), t.el);
      }
      S.takes.unshift(...batch);
    }
    S.moreBtn.after(frag);
    if (S.older.length) S.moreBtn.textContent = `Show earlier turns (${S.older.length} more)`;
    else { S.moreBtn.remove(); S.moreBtn = null; }
    thread.scrollTop += thread.scrollHeight - prevH;
  }

  // ---- a song
  let opening = 0;
  async function begin(name) {
    const mine = ++opening;
    if ($("versions").open) $("versions").close();
    if ($("newsong").open) $("newsong").close();
    if ($("reference").open) $("reference").close();
    if ($("options").open) $("options").close();
    Player.stop(); Object.assign(S, { takes: [], turns: [], older: [], moreBtn: null, open: null, about: null, busy: false, going: 0, line: Promise.resolve(), listened: false }); $("list").replaceChildren();
    try {
      const got = await ChatApi.open(name);
      if (mine !== opening) return;
      S.song = got.song; S.on = got.on; S.models = got.models || null; if (got.options) showOptions(got.options); pills(); if (typeof Whole !== "undefined") Whole.open(got.song); $("about").textContent = `${+got.song.tempo.toFixed(2)} bpm`; loadRef(got.song.name);
      try { localStorage.setItem("zpkt.chat.song", name); } catch { /* it opens the newest one then */ }
      const takes = got.takes.filter(t => t.keys.length).map(taken), song = blank(), last = takes.at(-1);
      song.start = last?.bars.length ? around(last.bars[0]) : 1;
      if (last) { song.el = past(song); $("list").append(song.el); } else open(song);
      if (S.models) {
        const now = S.song, at = takes.length ? last.id : 0;
        let split = Math.max(0, got.takes.length - PAGE);
        for (const one of got.jobs) {
          const idx = got.takes.findIndex(t => t.id === one.id);
          if (idx >= 0 && idx < split) split = idx;
        }
        S.older = got.takes.slice(0, split);
        if (S.older.length) {
          S.moreBtn = button(`Show earlier turns (${S.older.length} more)`, showEarlier, { id: "earlier", className: "earlier" });
          $("list").append(S.moreBtn);
        }
        for (const take of got.takes.slice(split)) { const t = turn(take); if (!t.keys.length) continue; S.takes.push(t); if (t.id === at) open(t); else { t.el = past(t); $("list").append(t.el); } }
        S.about = S.turns.at(-1) || null; S.turns.forEach(answers); down();
        for (const one of got.jobs) {
          const t = S.turns.find(t => t.id === one.id) || turn({ message: one.text }, { id: one.id });
          went(1); hear(t, one.job, one.to, now).catch(e => { if (S.song === now) lost(t, one.to, e.message); }).then(() => { if (S.song === now) went(-1); });
        }
      } else {
        const split = Math.max(0, takes.length - PAGE);
        S.older = takes.slice(0, split);
        if (S.older.length) {
          S.moreBtn = button(`Show earlier turns (${S.older.length} more)`, showEarlier, { id: "earlier", className: "earlier" });
          $("list").append(S.moreBtn);
        }
        for (const t of takes.slice(split)) { said(t.message); S.takes.push(t); if (t === last) open(t); else { t.el = past(t); $("list").append(t.el); } }
      }
      if (!got.on) say("The chat is off. Put daw_chat = true in ~/.config/zpkt/rig.toml and start the app again.");
      box(); if (!S.models && got.job) send(got.text || "…", got.job);
    } catch (e) { say(e.message, true); }
  }
  (async () => {
    try {
      try { S.to = localStorage.getItem("zpkt.chat.to") || S.to; } catch { /* no memory here */ }
      const got = await ChatApi.songs(); let was = ""; try { was = localStorage.getItem("zpkt.chat.song") || ""; } catch { /* no memory here */ }
      $("song").onchange = () => begin($("song").value);
      if (!got.songs.length) return say("No songs yet — tap + New to create one.");
      const first = got.songs.includes(was) ? was : got.songs[0];
      $("song").replaceChildren(...got.songs.map(n => make("option", { value: n, textContent: n, selected: n === first })));
      begin(first);
    } catch (e) { say(e.message, true); }
  })();
})();
