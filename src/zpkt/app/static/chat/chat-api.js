// What the chat page asks of zpkt (zpkt.app.chat_page). A message and a pick are jobs: their news come one by one, and a
// phone that slept in between goes on where it was.
"use strict";
const ChatApi = (() => {
  const at = "/daw/chat", pause = ms => new Promise(r => setTimeout(r, ms));
  async function ask(path, body) {
    let r;
    try { r = await fetch(at + path, body ? { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) } : {}); }
    catch { throw Object.assign(new Error("The app can't be reached."), { away: true }); }
    const got = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(got.error || `The app gave no answer (${r.status}).`);
    return got;
  }
  async function follow(job, on) {
    let from = 0, tries = 0;
    for (;;) {
      let got;
      try { got = await ask(`/news?job=${job}&from=${from}`); tries = 0; }
      catch (e) { if (!e.away || ++tries > 60) throw e; await pause(1000); continue; }
      got.news.forEach(on); from = got.at;
      if (got.done) return;
    }
  }
  // One tap is one key, so a message that is sent again after a lost connection is still one message.
  const tap = () => `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
  async function once(path, body) {
    for (let tries = 0; ;) { try { return await ask(path, body); } catch (e) { if (!e.away || ++tries > 60) throw e; await pause(1000); } }
  }
  return {
    songs: () => ask("/songs.json"),
    open: song => ask("/open", { song }),
    createSong: (name, tempo, bars, starter) => ask("/new", { name, tempo, bars, starter }),
    reference: song => ask(`/reference?song=${encodeURIComponent(song)}`),
    setReference: (song, path) => ask("/reference", { song, path }),
    clearReference: song => ask("/reference", { song, clear: true }),
    options: () => ask("/options"),
    setOptions: patch => ask("/options", typeof patch === "boolean" ? { cascade_smart_slow: patch } : patch),
    aliases: song => ask(`/aliases?song=${encodeURIComponent(song || "")}`),
    addAlias: (song, scope, alias, target) => ask("/aliases", { song: song || "", scope, alias, target }),
    removeAlias: (song, scope, alias) => ask("/aliases", { song: song || "", scope, alias, remove: true }),
    buildQueue: () => ask("/build-queue"),
    decideBuild: (id, action) => ask("/build-queue", { id, action }),
    say: async (song, text, here, on) => follow((await ask("/say", { song, text, here })).job, on),
    send: (song, to, what, here) => once("/send", { song, to, ...what, here, key: tap() }),   // {job, id} of its turn. `what`: {text} or {of: turn}
    stop: (song, id, to) => ask("/stop", { song, id, to }),
    keep: async (song, id, name, heard, on) => follow((await ask("/keep", { song, id, name, heard })).job, on),
    pick: async (song, id, name, heard, base, on) => follow((await once("/keep", { song, id, name, heard, base, key: tap() })).job, on),
    why: (song, id, why) => ask("/why", { song, id, why }),
    versions: async song => (await ask(`/versions?song=${encodeURIComponent(song)}`)).versions,
    save: (song, name) => ask("/save", { song, name }),
    putBack: (song, n) => ask("/put-back", { song, n }),
    follow,
    whole: (song, had) => ask(`/whole?song=${encodeURIComponent(song)}&had=${had}`),
    outline: mark => ask(`/outline/${mark}.json`),
    async now(song) {
      for (let tries = 0; ;) {
        try { const got = await ask(`/now?song=${encodeURIComponent(song)}`); if (got.ready) return got.whole; tries = 0; }
        catch (e) { if (!e.away || ++tries > 60) throw e; await pause(1000); }
      }
    },
    loud: async (mark, tempo) => (await ask(`/sound/${mark}.json?tempo=${tempo}`)).loud,
    sound: (mark, bars, tempo) => `${at}/sound/${mark}.flac` + (bars ? `?bars=${bars[0]}-${bars[1]}&tempo=${tempo}` : ""),
  };
})();
