# Handover: delete time from a song

Goal: "keep only bars 69 to 76" and "delete bars 9 to 16" from the chat, as one edit with one undo.
Every track goes along, muted ones and helpers too, and so do the curves. Branch `delete-time`, from main 17d8f761.

## Done
- `zpkt-daw/crates/zpkt-project/src/time.rs`: the edit itself, with 8 unit tests that pass.
  `-time 32 64` deletes beats and closes up. `-time but 272 304` keeps only those beats. Four beats are a bar.
- Hooks for it in `edits.rs`, `parts.rs`, `near.rs` and `lib.rs` of the same crate.
- `as_before` in `time.rs` turns later edit lines back, so an undo works with other edits in between.

## Unfinished
- `zpkt-daw/crates/zpkt-chat/src/time.rs` is a first draft. It was never compiled, and `lib.rs` doesn't name it yet.
  It uses `Kind::tells`, which doesn't exist yet. Its regexes and helper names need a check.

## Next steps, in order
1. Add `mod time` to `zpkt-chat/src/lib.rs`, `Times` to `kinds::every()`, and `tells` to the `Kind` trait. Compile.
2. `chat/pool.rs` `by_zpkt` and `chat.rs` `done()`: call `time::said` before any model. Where it is open, offer both.
3. `chat.rs` `make()`: compare the song's end too, not only the tracks. Add what `tells` says to the answer.
4. `chat.rs` `sound()` and `there()`: play the old song at the unmapped place (`time::before`).
5. `chat.rs` `take_out()`: replay later lines through `time::as_before`. If it refuses, keep the edit and say why.
6. Move named parts and rules with bars to their new bars (`time::now`). Tell the model that bars have new numbers (`time::since`).
7. `page.rs` and `chat.js`: send the song's new length. Then `uv run python -m tests.daw.chat_ported COMMIT`.
8. `src/zpkt/daw/edits.py`: add `-time\s` to `IN_RUST` and the docstring. Add both lines to `src/zpkt/daw/README.md`.
9. Prove it: render the kept bars before and after, and compare. Test undo to the byte, also with an edit in between.
10. Rebase on main, delete this file, open the pull request. Then write the check for the Mac, on a copy of a project file.

## Tests to run
- In `zpkt-daw`: `cargo test -p zpkt-project time::`, `cargo test --locked --workspace`, `cargo fmt --check`,
  `cargo clippy --locked --all-targets -- -D warnings`. Only the first has run on this branch.
- With `ZPKT_RUST_PROGRAM` set to the built `zpkt`: `uv run pytest tests/daw/test_*_in_rust.py tests/app/test_*_in_rust.py`.

## Decisions
- "Delete bars 9 to 16" closes up. "Clear bars 9 to 16" leaves silence. "Cut bars 9 to 16" offers both.
- "Cut the clap in bars 9 to 16" stays a plain cut. Vague places like "around 69" go to the model.
- Known differences at the edges: reverb and delay tails are lost, held notes start anew, a cut fade is gone.
  Tempo-synced effects follow the song's position, so they can start elsewhere in their round.
