# zpkt: the core (zpkt.app, zpkt.ableton_live, zpkt.audio) is one uv project at the repo root; contrib and prototypes are their own.
PYTEST   := uv run pytest -q -p no:cacheprovider

.PHONY: setup rust rust-fmt rust-check qa-test remote-script local-guidance format lint types test test-legacy-python test-legacy-all check quick fuzz fuzz-corpus

setup: remote-script  ## install the core's environment (every extra) and the Live Remote Script
	uv sync -q --all-extras
	@echo "Now restart Live and pick AbletonLiveMCP as a Control Surface (docs/getting-started.md)."

DSP := libzpkt_dsp.$(if $(filter Darwin,$(shell uname)),dylib,so)
# Each copy gets a new name first: a Mac ends a program whose file was written over in place.
# `zpkt` starts without a Python then. Should `uv sync` put its own back there, that one starts zpkt-rust (zpkt.start).
rust:  ## `zpkt` in Rust (zpkt-daw/, needs cargo), and its sound code for Python (zpkt.daw.dsp). The old one is zpkt-python
	cargo build -q --release --locked --manifest-path zpkt-daw/Cargo.toml
	cp zpkt-daw/target/release/$(DSP) .venv/lib/$(DSP).new && mv -f .venv/lib/$(DSP).new .venv/lib/$(DSP)
	cp zpkt-daw/target/release/zpkt .venv/bin/zpkt-rust.new && mv -f .venv/bin/zpkt-rust.new .venv/bin/zpkt-rust
	ln -s zpkt-rust .venv/bin/zpkt.new && mv -f .venv/bin/zpkt.new .venv/bin/zpkt

rust-fmt:  ## format the Rust workspace (zpkt-daw/)
	cargo fmt --manifest-path zpkt-daw/Cargo.toml --all

rust-check:  ## Rust CI check locally: fmt, clippy (-D warnings) and workspace tests
	cargo fmt --manifest-path zpkt-daw/Cargo.toml --all --check
	cargo clippy --manifest-path zpkt-daw/Cargo.toml --locked --all-targets -- -D warnings
	cargo test --manifest-path zpkt-daw/Cargo.toml --locked --workspace

qa-test:  ## zero-pytest stdlib unit tests for the containerized Xvfb chaos QA harness
	python3 -m unittest discover -s tools/qa -p 'test_*.py' -v

remote-script:
	src/zpkt/ableton_live/remote_scripts/install.sh

# Links, not copies, so an edit of FROM counts at once. Claude Code reads CLAUDE.local.md, the others AGENTS.local.md.
local-guidance:  ## your own guidance for agents, on top of AGENTS.md: make local-guidance FROM=contrib/guidance.md
	@test -f "$(FROM)" || { echo "Say which file: make local-guidance FROM=path/to/file.md"; exit 2; }
	@for name in AGENTS.local.md CLAUDE.local.md; do \
		if [ -e $$name ] && [ ! -L $$name ]; then echo "$$name is a file of its own: move it first."; exit 2; fi; done
	@for name in AGENTS.local.md CLAUDE.local.md; do ln -sfn "$(FROM)" $$name; done
	@echo "Agents that start here now read $(FROM) too."

RUFF     := uvx ruff@0.14.6
# Tests that time real threads and sockets: run alone after the parallel run (about 5 s), never under its load.
TIMED    := tests/app/test_midi_adapter.py tests/app/test_ask_service.py tests/app/test_ask_http.py
PARALLEL := uv run --all-extras pytest -q -p no:cacheprovider -n auto

format:  ## apply the one style (ruff.toml) to every maintained Python part
	$(RUFF) check --fix -q .
	$(RUFF) format -q .

lint:  ## check style without changing anything
	$(RUFF) check -q .
	$(RUFF) format --check -q .

types:  ## mypy on the core, the mix desk and the arranger
	uv run --all-extras mypy
	uv run --all-extras mypy --config-file contrib/mixdesk/mypy.ini
	uv run --all-extras mypy --config-file contrib/arranger/mypy.ini

quick: lint rust-check qa-test  ## everyday zero-pytest check: ruff + Rust fmt/clippy/tests + QA harness unit tests

fuzz:  ## the app's legacy Python fuzzers (tests/app/test_fuzz*.py)
	FUZZ_EXAMPLES=1500 $(PARALLEL) tests/app/test_fuzz.py tests/app/test_fuzz_history.py

fuzz-corpus:  ## record the commands the tests send, as the seeds the bus fuzzer mutates
	rm -f tests/app/fuzz_corpus.raw.jsonl
	FUZZ_CORPUS=$(CURDIR)/tests/app/fuzz_corpus.raw.jsonl $(PARALLEL) tests/app --deselect tests/app/test_fuzz.py || true
	uv run python tests/app/fuzz_corpus.py tests/app/fuzz_corpus.raw.jsonl tests/app/fuzz_corpus.jsonl
	rm -f tests/app/fuzz_corpus.raw.jsonl

check: lint rust-check qa-test  ## full zero-pytest check for active Rust DAW, /daw/chat, and QA harness

test: rust-check qa-test  ## zero-pytest tests: Rust workspace (zpkt-daw/) + QA harness stdlib unittest

test-legacy-python:  ## legacy Python pytest suite (offline, no Live)
	$(PARALLEL) $(addprefix --ignore=,$(TIMED))
	uv run --all-extras pytest -q -p no:cacheprovider $(TIMED)

test-legacy-all: test-legacy-python  ## legacy Python pytest suite including contrib and prototypes
	cd contrib/harness && uv run --extra dev pytest -q -p no:cacheprovider
	uv run --all-extras pytest -q -p no:cacheprovider contrib/arranger/tests
	uv run --all-extras pytest -q -p no:cacheprovider contrib/mixdesk/tests
	cd prototypes/audio-browser && $(PYTEST) --ignore tests/test_segment.py
