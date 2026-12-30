// The Song tab: the whole song beside the chat, drawn by the timeline of the app (static/shell/timeline.js). It shows the
// project as it is now, so it follows every edit, undo and version, also those that were not made on this page.
//
// The two tabs lie over each other and both stay as they are: the sound goes on, and what you typed is still there.
// A tap beside the clips goes there. A tap on a clip opens it.
"use strict";
const Whole = (() => {
  const $ = id => document.getElementById(id);
  const EVERY = 2000, ROW = 13;   // ms between two looks at the song; the least height of a track whose name can be read
  const L = { song: null, state: {}, view: null, rows: null, clips: {}, peaks: new Map(), marks: [], notes: [], lanes: [], pins: [] };
  let name = "", rev = "", shown = false, asks = 0, next = null, sounds = false;   // next: the beat to play from, once you tap play

  const second = beat => beat * 60 / L.state.tempo;
  const T = zpktTimeline(L, {
    async command(kind, { file } = {}) {
      if (kind === "arrangement.clips") return { ok: true, body: { clips: L.inside } };
      for (let tries = 0; ; tries++) {   // a phone that slept in between asks again
        try { return { ok: true, body: await ChatApi.outline(file) }; } catch (e) { if (!e.away || tries > 30) return { ok: false }; }
        await new Promise(r => setTimeout(r, 1000));
      }
    },
    facts: (first, last) => `Bars ${first} to ${last}`,
    seek(beat) {   // in the part that is loaded at once. Another part is fetched when it has to sound
      const [a, b] = Player.deck?.loop || [0, 0], s = second(beat); next = null;
      if (s >= a && s < b) Player.seek(s);
      else if (Player.playing || Player.wanted) play(beat);
      else next = beat;
    },
  });
  const play = beat => { next = null; Whole.play(Math.floor(beat / T.per()) + 1); };

  function says(text) { $("wsays").hidden = !text; $("wsays").textContent = text; }
  // Asks for the song. Nothing is drawn when it is as it was.
  async function look() {
    const mine = ++asks, of = name; if (!of) return;
    let got; try { got = await ChatApi.whole(of, rev); } catch (e) { if (mine === asks && !L.song) says(e.message); return; }
    if (mine !== asks || of !== name || got.same) return;
    const first = !L.song;
    rev = got.rev; L.song = got; L.clips = L.inside = got.clips; L.state.tempo = got.tempo; says("");
    if (first) fit(); else if (L.rows) T.setRows(...L.rows);
    T.loadClips();
  }
  function fit() {   // all tracks at once, or as many as can be read. A drag goes to the others
    T.draw(); const tall = document.querySelector("#tlrows .trks").clientHeight, all = T.shownTracks().length;
    if (all * ROW > tall) T.setRows(0, tall / ROW);
  }
  function open(song) {
    if (song.name === name) { if (shown) look(); return; }   // another version of it: you still look at the same bars
    name = song.name; rev = ""; next = null; T.closeClip();
    Object.assign(L, { song: null, view: null, rows: null, clips: {}, inside: {} }); L.peaks.clear(); $("tlrows").replaceChildren(); $("tlbar").replaceChildren();
    if (shown) look();
  }
  function show(on) {
    shown = on; $("chat").inert = on; $("whole").inert = !on;
    $("tab-chat").setAttribute("aria-selected", !on); $("tab-whole").setAttribute("aria-selected", on);
    $("tab-chat").tabIndex = on ? -1 : 0; $("tab-whole").tabIndex = on ? 0 : -1;
    if (on) { $("in").blur(); if (L.song) T.draw(); look(); }
  }
  $("tab-chat").onclick = () => show(false); $("tab-whole").onclick = () => show(true);
  $("tabs").onkeydown = e => { if (e.key === "ArrowLeft" || e.key === "ArrowRight") { show(!shown); $(shown ? "tab-whole" : "tab-chat").focus(); } };
  $("hear").onclick = () => { if (Player.playing || Player.wanted) Player.stop(); else if (next !== null || !Player.deck) play(next ?? 0); else Player.play(); };

  setInterval(() => { if (shown && !document.hidden) look(); }, EVERY);
  addEventListener("resize", () => { if (shown && L.song) { T.draw(); T.clipPanel(); } });
  (function tick() {
    if (shown && L.song) {
      const on = Player.playing || Player.wanted, pos = next !== null && !on ? next : Player.deck ? Player.position() / second(1) : 0;
      if (pos !== L.state.pos) { L.state.pos = pos; T.head(); }
      if (on !== sounds) { sounds = on; $("hear").querySelector("path").setAttribute("d", on ? "M6 6h12v12H6z" : "M8 5v14l11-7z"); $("hear").setAttribute("aria-pressed", on); $("hear").setAttribute("aria-label", on ? "Stop" : "Play"); }
    }
    requestAnimationFrame(tick);
  })();
  return { open, play: () => {}, get shown() { return shown; } };
})();
