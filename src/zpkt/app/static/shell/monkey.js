// The monkey test's strip across the top of every page (Anthony, 8 December 2026: "I need a clear indicator that the
// monkey is running, stopping, and stopped on the app"). It reads GET /api/monkey (zpkt.app.monkey) every few
// seconds and shows one of four states; nothing at all when no monkey has run lately:
//   running  - lime, a pulsing dot: it is testing a lab copy
//   stopping - amber, turning: you came back, it is undoing its own edits and putting your set back
//   stopped  - quiet, a tick: done (for 30 minutes, or until you close it)
//   silent   - red: it said it was running and has not been heard from since
// Tapping it opens the monkey's own progress page. A page puts the strip first in #line, #app or the body.
(function () {
  "use strict";
  const EVERY_MS = 4000;
  const ICON = {
    running: '<circle cx="12" cy="12" r="5" fill="currentColor"/>',
    stopping: '<path d="M12 4a8 8 0 1 0 8 8" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round"/>',
    stopped: '<path d="m5 12.5 4.5 4.5L19 7.5" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round"/>',
    silent: '<path d="M12 4 2.5 20h19z" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linejoin="round"/><path d="M12 10v4.5M12 17.2v.1" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"/>',
  };
  const NAME = {running: "Monkey testing", stopping: "Monkey stopping", stopped: "Monkey stopped", silent: "Monkey silent"};
  const CLOSE = '<svg width="14" height="14" viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"/></svg>';
  const OPEN = '<svg width="14" height="14" viewBox="0 0 24 24" aria-hidden="true"><path d="M9 6l6 6-6 6" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/></svg>';

  const strip = document.createElement("div");
  strip.id = "monkey";
  strip.setAttribute("role", "status");
  strip.setAttribute("aria-live", "polite");
  strip.hidden = true;
  const host = document.getElementById("line") || document.getElementById("app") || document.body;
  host.insertBefore(strip, host.firstChild);

  const esc = s => String(s).replace(/[&<>"]/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c]));
  const clock = t => new Date(t * 1000).toLocaleTimeString([], {hour: "2-digit", minute: "2-digit"});
  const closedKey = "zpkt-monkey-closed";
  let shown = "";

  // The strip's height as --monkey-h on the page, for what a page places at a fixed top (the Songs sheet on /line/)
  function room() { document.documentElement.style.setProperty("--monkey-h", strip.hidden ? "0px" : `${strip.offsetHeight}px`); }

  function draw(m) {
    const closed = sessionStorage.getItem(closedKey);
    if (!m || (m.state === "stopped" && closed === String(m.since))) { strip.hidden = true; shown = ""; room(); return; }
    const key = JSON.stringify([m.state, m.what, m.since, m.page_port]);
    if (key === shown) return;
    shown = key;
    const when = m.state === "stopped" ? ` ${clock(m.since)}` : m.state === "silent" ? ` since ${clock(m.since)}` : "";
    const page = m.page_port ? `${location.protocol}//${location.hostname}:${m.page_port}/` : "";
    const body = `<svg class="mk-i" width="14" height="14" viewBox="0 0 24 24" aria-hidden="true">${ICON[m.state] || ""}</svg>`
      + `<b>${NAME[m.state] || esc(m.state)}${when}</b><span class="mk-what">${esc(m.what || "")}</span>`;
    strip.dataset.state = m.state;
    strip.innerHTML = (page
      ? `<a class="mk-go" href="${esc(page)}" target="_blank" rel="noopener" aria-label="${NAME[m.state] || ""}: open its progress page">${body}${OPEN}</a>`
      : `<span class="mk-go">${body}</span>`)
      + (m.state === "stopped" ? `<button type="button" class="mk-x" aria-label="Close">${CLOSE}</button>` : "");
    const x = strip.querySelector(".mk-x");
    if (x) x.onclick = () => { sessionStorage.setItem(closedKey, String(m.since)); draw(m); };
    strip.hidden = false;
    room();
  }

  async function look() {
    if (document.hidden) return;
    try {
      const r = await fetch("/api/monkey", {cache: "no-store"});
      if (r.ok) draw((await r.json()).monkey);
    } catch (e) { /* the app is restarting: keep what is shown */ }
  }
  look();
  setInterval(look, EVERY_MS);
  document.addEventListener("visibilitychange", look);
  window.addEventListener("resize", room);
  window.zpktMonkey = {draw, look};
})();
