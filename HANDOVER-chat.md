# Handover: the chat's loops, solos, track numbers, and the render fault

Delete this file before a pull request. The code is on the branches named below, not here.

## Done
- The render fault (#654) and loops, "track 18", an edit said twice, a move of nothing (#655): both in main.
- #656, branch `chat-solo`: "unmute and solo X", a muted track alone, "unsolo", "Should I delete ...?" on the page.
- #657, branch `player-goes-on`: a failure in zpkt's own code goes on in another process, and the log before the last one stays.
- Branch `chat-knows-zpkt`, on top of `chat-solo`: the models hand back what zpkt does itself (`ITSELF` in `words.rs`).
  Also there: "unmute all other tracks" leaves alone what the message before it muted (`checks.rs is_no_other`).
  Its tests are in `tests/app/test_the_chat_loops_in_rust.py`. Once #656 is in main, rebase it onto main and open its pull request.
- The Mac step: `daw/mac-next.txt` in the project's files. It names the pull requests that have to be in main.

## Still wanted
1. No real model has read the words of `ITSELF` yet. Such a test costs money, so Anthony sees its cost first.
2. The command line (`chat.rs done()`) still makes a copy at once for a message that only listens. The page doesn't.
3. A "Yes" button under "Should I delete ...?" would help. Typing "yes" works.

## Tests
- `cd zpkt-daw && cargo fmt --check && cargo clippy --locked --all-targets -- -D warnings && cargo test --locked --workspace`
- `uv run --all-extras pytest -q -n auto tests/daw/test_*_in_rust.py tests/app/test_*_in_rust.py` with the variables of `.github/workflows/ci.yml`.
- After a change of `chat.js`: `uv run python -m tests.daw.chat_ported COMMIT`, or the tests against Python step aside.
