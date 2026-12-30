# Handover: the chat's loops, solos, track numbers, and the render fault

Delete this file before a pull request. This branch has what is in pull request #655 (branch `chat-loops`), and this file.

## Done
- The render fault, in main as #654. `put()` in `zpkt-host/src/seat.rs` read past the song's end when a plug-in answers late.
- Loops, "track 18", an edit said twice, a move of nothing: #655. It merges by itself on green checks.
- The Mac step for both: `daw/mac-next.txt` in the project's files. It needs #654 and #655 in main.

## Still wanted, in this order
1. "Should I delete ...?" is never shown on the page. It is in `turn.said`, and without keys there is no card (`page.rs take()`, `chat.js`).
   Put it into the reply's `said` when no lines were made. A "Yes" button would help. So for "It is like that already".
2. "Unmute and solo X and Y" does both; "unsolo" ends the listening; a muted track is heard alone all the same.
   `solo.rs wanted()` refuses a message that also unmutes. `render --track=X --variant "X.on=true"` plays a muted track alone.
   Its lines read `X [label]: file`, so `each_alone` in `chat.rs` has to know them.
3. The models are told what zpkt does itself (play, loop, solo, undo). They may hand a message back: `{"do":"zpkt","say":"loop bars 9 to 16"}`.
   `rules.txt` has to equal Python's, so put new words in a constant of their own, like `NAMING` in `words.rs`.
4. "Unmute all other tracks" leaves alone what the message before it muted (`state["lately"]`).
5. `Keepers::run` in `zpkt-render/src/house.rs` should catch a panic of `play` and go on to a process of its own. `pool.rs` swallows it now.
6. `keeper.rs` should rename an old keep.log and not overwrite it. That log had the line of the fault.
7. The command line (`chat.rs done()`) still makes a copy at once for a message that only listens. The page doesn't.

## Tests
- `cd zpkt-daw && cargo fmt --check && cargo clippy --locked --all-targets -- -D warnings && cargo test --locked --workspace`
- `uv run --all-extras pytest -q -n auto tests/daw/test_*_in_rust.py tests/app/test_*_in_rust.py` with the variables of `.github/workflows/ci.yml`.
- `tests/daw/test_chat_in_rust.py` holds Rust against Python: take out sentences that Rust reads otherwise now.
