# Handover: the chat's loops, solos, track numbers, and the render fault

Delete this file before the pull request. Two branches:
- `plugin-worker-again`: only the render fault. Its fix is small and comes first.
- `chat-hears-loops`: the same, and the start of the chat work. It does not build yet.

## The render fault: found
- Text: "a plug-in chain's worker died". No process ended. zpkt's own code panicked.
- Place: `zpkt-daw/crates/zpkt-host/src/seat.rs`, `put()`, line 246: "range start index 6935040 out of range for slice of length 6934941".
- Cause: a plug-in that answers late has room past the song's end. For some song lengths a whole block of 512 lies past it.
- It fails from the second render of that length on. HW003 with 100 bars has such a length. With 84 it plays.
- Fixed in `put()` on both branches. Still to do: a test in `zpkt-host/tests/kept.rs` (run twice with frames % 512 near 511 and a delay of 3000).
- Then: `Keepers::run` in `zpkt-render/src/house.rs` should catch a panic of `play` and go on to "a process of its own". `pool.rs` swallows it now.
- Then: `keeper.rs` should rename an old keep.log and not overwrite it. That log had the line above.

## The chat: what is wanted
1. Every way of asking for a loop is playback, and no model is asked. Never a copy in the song.
2. If such a message still reaches a model, its copies are only offered (`land()` in `chat/pool.rs`), also where an edit has a doubt.
3. The models are told what zpkt does itself (play, loop, solo, undo), and can hand a message back with `{"do":"zpkt","say":"loop bars 9 to 16"}`.
4. "Track 18" means the 18th of the list just shown: `COUNTED` in `order.rs` lacks "track".
5. "Unmute and solo X and Y" does both; "unsolo" ends the listening; a muted track is heard alone all the same (`render --variant "X.on=true"`).
6. "Should I delete ...?" is never shown on the page: it is in `turn.said`, and without keys there is no card (`page.rs take()`, `chat.js`).
7. Drop an edit that one answer says twice. A move of an empty place must not clear its goal.

## What is there
- `zpkt-chat/src/play.rs` is rewritten with its tests in the file: that night's messages, 50 other ways, and what stays an edit.
- Not yet: `Hit::at_name` (or use `name(..).unwrap_or_default()`), and the callers: `chat.rs` near 1013, `chat/pool.rs` near 575, `examples/chat_door.rs` near 137.
  They have to hand in `play::Now`: the bars heard (`here.bars`, `here.at`), and the bars last asked for if the turn before only played.

## Tests
- `cd zpkt-daw && cargo fmt --check && cargo clippy --locked --all-targets -- -D warnings && cargo test --locked --workspace`
- `uv run --all-extras pytest -q -n auto tests/daw/test_*_in_rust.py tests/app/test_*_in_rust.py` with the variables of `.github/workflows/ci.yml`.
- `tests/daw/test_chat_in_rust.py` holds Rust against Python: take out sentences that Rust reads otherwise now.
