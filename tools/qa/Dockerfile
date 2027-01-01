# Space-time containerized Xvfb QA image for zpkt (/daw/chat + zpkt pages).
# Zero pytest: runs real Chromium on Xvfb :99 against the real Rust zpkt binary.

FROM rust:1-bookworm AS builder
WORKDIR /src

COPY zpkt-daw ./zpkt-daw
COPY src/zpkt/daw/static ./src/zpkt/daw/static
COPY src/zpkt/app/static ./src/zpkt/app/static

RUN cargo build --release --locked --no-default-features \
    --manifest-path zpkt-daw/Cargo.toml --bin zpkt

FROM debian:bookworm-slim

ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    chromium \
    ffmpeg \
    fonts-dejavu-core \
    procps \
    pulseaudio \
    pulseaudio-utils \
    python3 \
    xvfb \
    && rm -rf /var/lib/apt/lists/*

COPY --from=builder /src/zpkt-daw/target/release/zpkt /usr/local/bin/zpkt
COPY tools/qa/container /qa

ENV PYTHONUNBUFFERED=1
WORKDIR /qa
ENTRYPOINT ["python3", "/qa/run_instance.py"]
