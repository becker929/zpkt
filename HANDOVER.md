# Handover: zpkt daw, Dec 29, 2026, 11:15 PM

For the agent that goes on with Anthony's zpkt daw while Claude's usage is out. Read `AGENTS.md` in the repo first.

## Where things are

- Repo: `becker929/zpkt` (public). On the Mac: `~/Desktop/zpkt`. The Rust code is in `zpkt-daw/`, and it is the one in use.
- The Mac runs main at `bf3e7686` (#650). Main on GitHub is ahead: #651, #652 and #653.
- `zpkt pages 8985 8988` serves the chat page in a restart loop. End the process, and the loop starts the new build.
- The song is `song_HW003_drums`. Its files are on my_awesome_disk.
- LFM3 is `models/night-3-more.gguf`. DeepSeek goes by OpenRouter. Claude goes through Claude Code, so it stops while the usage is out.

## The song

- Version 16, "Before keeping 69-76": the broken state, bars 1 to 8 empty.
- Version 17, "Whole song Dec 29": the whole song without the wrong copies and moves. It renders.
- Version 18, "Bars 69 to 76": the song as it is now, 8 bars long, made at 11:12 PM. It renders, as loud as the old bars within 0.03 dB.
- Until the fix below is on the Mac, an edit that changes the length can take the sound away.
- To go back: `zpkt daw open song_HW003_drums 17`.

To keep only bars 69 to 76 by hand: for each track with clips, once, `"T: move 272 304 to 0" "T: cut 32 400"`, and `"bars=8"` last, all in one `zpkt daw set`. A second move of the same track wipes the first. Curves (`moves`, `send_moves`, `automation`) do not move with the clips. In this song only Saw chord has one, and it is flat, so nothing was lost.

Shadow mode is on, so each `zpkt daw set` needs `--prompt "what the edit does"`, one for each thing.

## First: no sound after an edit that changes the song's length

`put` in `zpkt-daw/crates/zpkt-host/src/seat.rs`, line 246, reads past the end when the fed sound is shorter than the held one by more than a block. The Mac's `keep.log` says "range start index 6935040 out of range for slice of length 6934941". The chat shows it as "a plug-in chain's worker died".

Likely fix, read and not tested: `&new[a.min(over)..c.min(over)]`. It is on the branch `plugin-worker-again`, and may be in main already, so look first.

## Then, in this order

1. **Update the Mac.** Pull main, stop the keeper (`zpkt daw keep --stop`), `make rust`, restart the pages, run `scripts/chat_models.sh song_HW003_drums`. Anthony approved this for the passing on between models (#651): a message that a model isn't sure about goes to the next one (LFM3, DeepSeek, Claude). Without Claude, it ends at DeepSeek. To switch it off: `daw_chat_passes_on = false` in `~/.config/zpkt/rig.toml`, above its first table.
2. **The chat's misreadings.** Branch `chat-hears-loops`, with `HANDOVER-chat.md` at its root:
   - "Loop 69 thru 76" and "Loop 8 bars starting at 69" have to play, never copy. See `place()` in `zpkt-chat/src/play.rs`.
   - "Track 18" is the 18th of the list just shown.
   - "Unmute and solo X" does both.
   - DeepSeek and Claude have to know that zpkt can play, loop, solo and undo.
   - The same edit twice in one answer is made once. A move of an empty place doesn't clear its goal.
   - "Should I delete ...?" was never shown on the page.
3. **"Keep only bars 69 to 76" and "delete bars 9 to 16" as time.** Branch `delete-time`, with `HANDOVER-delete-time.md` at its root. Every track goes along, muted and helper tracks too, and so do the curves and the song's length. One undo gives the exact song back.
4. **LFM3 on Anthony's own messages.** He put it off to noon on Dec 30, on the Mac only. Ask before you start.

Paused until Anthony says go: songs from nothing, the reference track, smaller Rust bugs, the synth test, COLDFIRE's copy, a rerun of the wider view (about 45 cents), a rules check with the real DeepSeek (about 5 cents).

## Anthony's rules

- Never open or print `~/openrouter.txt`. No paid run before he sees the cost. DeepSeek in the chat stops at $1 a day.
- Ask before each update of the Mac. Save a version before any edit of the song that he didn't make.
- The repo is public. Track info and chats may go in. Audio, samples, keys and private links stay out.
- What newly goes to DeepSeek is asked first. Nothing is downloaded and no model is trained without his yes.
- Render only with Rust, never with `zpkt-python`. Never copy a song's renders. Leave Live closed.
- "the play and stop button should not be next to the chat input". "Always offer an AB against the previous."
- Keep HW003's cache, `night-3-more`, `.worktrees/rust-core-audit` and `zpkt-wt/rust-today`. Delete no merged branches and no "probably dead" code.
- Pull requests: ready for review, not drafts. They merge themselves on green checks. The Mac checkout has untracked folders of Gemini's own (`adapters`, `models`, `scripts/edit_dataset` and others), so leave them. Plain words, 15 or fewer a sentence, one idea each.
- Check any sound of the page with `afconvert`, since an iPhone reads FLAC as that does.

## How a version is checked

- `make test` for the Python side, `cargo test` in `zpkt-daw/` for Rust, and the page tests in the repo's checks.
- After a change of the sound: render on the Mac before and after, and compare the two files.
