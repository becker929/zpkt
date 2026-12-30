# Handover: zpkt daw, Dec 30, 2026, 12:00 AM

For the agent that goes on with Anthony's zpkt daw while Claude's usage is out. Read `AGENTS.md` in the repo first.

## Where things are

- Repo: `becker929/zpkt` (public). On the Mac: `~/Desktop/zpkt`. The Rust code is in `zpkt-daw/`, and it is the one in use.
- The Mac runs main at `bf3e7686` (#650). Main on GitHub is ahead: #651 to #658 (`10395d5`).
- `zpkt pages 8985 8988` serves the chat page in a restart loop. End the process, and the loop starts the new build.
- The song is `song_HW003_drums`. Its files are on my_awesome_disk.
- LFM3 is `models/night-3-more.gguf`. DeepSeek goes by OpenRouter. Claude goes through Claude Code, so it stops while the usage is out.

## The song

- Version 16, "Before keeping 69-76": the broken state, bars 1 to 8 empty.
- Version 17, "Whole song Dec 29": the whole song without the wrong copies and moves. It renders.
- Version 18, "Bars 69 to 76": the song as it is now, 8 bars long, made at 11:12 PM. It renders, as loud as the old bars within 0.03 dB.
- Until #654 is on the Mac, an edit that changes the length can take the sound away.
- To go back: `zpkt daw open song_HW003_drums 17`.

To keep only bars 69 to 76 by hand: for each track with clips, once, `"T: move 272 304 to 0" "T: cut 32 400"`, and `"bars=8"` last, all in one `zpkt daw set`. A second move of the same track wipes the first. Curves (`moves`, `send_moves`, `automation`) do not move with the clips. In this song only Saw chord has one, and it is flat, so nothing was lost.

Shadow mode is on, so each `zpkt daw set` needs `--prompt "what the edit does"`, one for each thing.

## Done since 11:15 PM, in main, not on the Mac yet

- #654: the sound after an edit that changes the song's length. `put` in `seat.rs` read past the song's end.
- #655 and #656: every way of asking for a loop plays, "track 18" is the 18th of the list just shown, "unmute and solo X" does both, "Should I delete ...?" shows on the page.
- #657: a chain plays in another process where zpkt's own code fails.
- #658: DeepSeek and Claude are told what zpkt does by itself. Not tried with the real models yet.

## What is left, in this order

1. **Update the Mac.** Pull main, stop the keeper (`zpkt daw keep --stop`), `make rust`, restart the pages, run `scripts/chat_models.sh song_HW003_drums`. Anthony approved this for the passing on between models (#651): a message that a model isn't sure about goes to the next one (LFM3, DeepSeek, Claude). Without Claude, it ends at DeepSeek. To switch it off: `daw_chat_passes_on = false` in `~/.config/zpkt/rig.toml`, above its first table.
   The whole step, with its checks and the way back, is at the end of this file. It costs about 2 cents for DeepSeek. Without Claude's plan, its two Claude questions fail, and that is no fault of the build.
2. **"Keep only bars 69 to 76" and "delete bars 9 to 16" as time.** Branch `delete-time`, with `HANDOVER-delete-time.md` at its root. Every track goes along, muted and helper tracks too, and so do the curves and the song's length. One undo gives the exact song back.
3. **LFM3 on Anthony's own messages.** They put it off to noon on Dec 30, on the Mac only. Ask before you start.

Paused until Anthony says go: songs from nothing, the reference track, smaller Rust bugs, the synth test, COLDFIRE's copy, a rerun of the wider view (about 45 cents), a rules check with the real DeepSeek (about 5 cents).

## Anthony's rules

- Never open or print `~/openrouter.txt`. No paid run before they see the cost. DeepSeek in the chat stops at $1 a day.
- Ask before each update of the Mac. Save a version before any edit of the song that they didn't make.
- The repo is public. Track info and chats may go in. Audio, samples, keys and private links stay out.
- What newly goes to DeepSeek is asked first. Nothing is downloaded and no model is trained without their yes.
- Render only with Rust, never with `zpkt-python`. Never copy a song's renders. Leave Live closed.
- "the play and stop button should not be next to the chat input". "Always offer an AB against the previous."
- Keep HW003's cache, `night-3-more`, `.worktrees/rust-core-audit` and `zpkt-wt/rust-today`. Delete no merged branches and no "probably dead" code.
- Pull requests: ready for review, not drafts. They merge themselves on green checks. The Mac checkout has untracked folders of Gemini's own (`adapters`, `models`, `scripts/edit_dataset` and others), so leave them. Plain words, 15 or fewer a sentence, one idea each.
- Check any sound of the page with `afconvert`, since an iPhone reads FLAC as that does.

## How a version is checked

- `make test` for the Python side, `cargo test` in `zpkt-daw/` for Rust, and the page tests in the repo's checks.
- After a change of the sound: render on the Mac before and after, and compare the two files.

## The Mac step, word for word

```
Update zpkt on this Mac: long songs render again, loops and solos play, an unsure model passes on. About 5 minutes, about 2 cents for DeepSeek, two questions of the Claude plan. No song changes, no sound is played, Live stays closed, push nothing. Never open ~/openrouter.txt. Leave Gemini's files, ports 7777 and 8080, shadow mode and rig.toml.

In ~/Desktop/zpkt. Wait while a zpkt test runs, or the chat was used in the last 5 minutes.
1. Note the commit. git pull --ff-only origin main. git log has to show (#651), (#652), (#654), (#655), (#656), (#657) and (#658), else stop.
2. .venv/bin/zpkt daw keep --stop; make rust
3. End "zpkt pages 8985 8988"; its loop starts the new one.
4. Note the sha of song_HW003_drums's project.json. Then scripts/chat_models.sh song_HW003_drums
5. With a cookie from the page and "Origin: http://127.0.0.1:8985", as in chat_models.sh, POST to U=http://127.0.0.1:8985/daw/chat
a) $U/send {"song":"song_HW003_drums","to":"lfm3","text":"Which music style fits this song? Answer in words, make no edit.","key":"pass-1"}
b) the same with "to":"deepseek","text":"Loop 4 bars starting at 3","key":"loop-1"
c) the same with "text":"Let me feel how the second half goes when it keeps coming back","key":"loop-2"
Follow GET "$U/news?job=JOB&from=0" until "done". a) "replies": lfm3 "passed":"deepseek", then deepseek's words. b) "plays" is from 3 to 6, by zpkt, no model asked. c) no edit is made: "plays" or "then" names bars, or "keys" offers versions.
6. The sha has to be the same as in 4.
7. ps axo ppid,command | grep -c '[z]pkt --seat'

Go back, if the build or a check fails twice: check out the noted commit, then 2 and 3. To switch only the passing off: daw_chat_passes_on = false in ~/.config/zpkt/rig.toml, above its first [table], then 3.

Report: the commit, the output of 4, both "replies" and "plays" of 5 word for word, both shas, the number of 7, cost, errors.
```
