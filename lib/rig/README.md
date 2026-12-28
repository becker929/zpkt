# lib/rig

Brings Live up on a headless Mac. I run zpkt on a Mac mini with no screen attached; this is the
script that makes that dependable. On a laptop with Live already open you do not need it.

- `start_headless.sh` — starts BetterDisplay and Caffeine, launches Live,
  waits for the AbletonLiveMCP port, places the window on the virtual
  display, and checks MCP control and the audio clock. A frozen clock
  means no audio device, which makes every render silent. Live's output
  is whatever is available (an external interface if connected, else the
  built-in output); renders work on either.
- `me.anthonybecker.zpkt-watch.plist` — the rig's watchdog (`zpkt ableton_live rig watch`, zpkt.ableton_live.rigwatch) as a
  LaunchAgent template: one look every 120 s (StartInterval; KeepAlive false, and launchd never starts a run
  while the last one is still going). It reports and pages through ntfy; it never restarts Live or presses
  anything. Status: `~/Library/Logs/zpkt/watch.json` (latest) and `watch.jsonl` (one line per run), with the
  agent's stdout and stderr beside them. Runbook: "When the watchdog pages you" in `src/zpkt/ableton_live/README.md`.

  Install it once, on the rig, from the zpkt checkout (the topic goes in the Keychain, never in a file):

  ```sh
  security add-generic-password -s zpkt-ntfy-topic -a zpkt -w   # asks for the ntfy topic
  mkdir -p ~/Library/Logs/zpkt ~/.config/zpkt
  sed -e "s#__ZPKT__#$PWD#g" -e "s#__HOME__#$HOME#g" lib/rig/me.anthonybecker.zpkt-watch.plist \
    > ~/Library/LaunchAgents/me.anthonybecker.zpkt-watch.plist
  launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/me.anthonybecker.zpkt-watch.plist
  ```

  Pause it while working on music with `touch ~/.config/zpkt/working-on-music` (remove the file to resume);
  stop it with `launchctl bootout gui/$(id -u)/me.anthonybecker.zpkt-watch`.

The failure modes it guards against are listed in
`agent/skills/ableton-guide/SKILL.md` (silent bounces, §0 and §2).
