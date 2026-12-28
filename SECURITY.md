# Security

zpkt drives Ableton Live, which can run arbitrary Python as the user. Anything
that can reach a control surface can run code on the Mac. The rule is simple:
**every service listens on loopback only and requires a secret**.

## Services and their guards

| Service | Default bind | Guard | Secret |
|---|---|---|---|
| the app's pages (`zpkt app`) | 127.0.0.1:8985, on the tailnet through `tailscale serve` | answers only for its own names (`web.host_allowed`); a write needs the cookie its own pages carry, or a caller's token | a page secret and one token per kind of caller, in files only you can read |
| the app's API (`zpkt app`) | 127.0.0.1:8984 | every call but `/health` needs a caller's token, and the token says who asked | the same token files, in `~/.config/zpkt/` |
| AbletonLiveMCP remote script (in Live) | 127.0.0.1:16619 | raw TCP, loopback only | — |
| audio-browser API (`prototypes/audio-browser`) | 127.0.0.1:8090 | CORS limited to localhost, tailnet and `*.ts.net` origins | — |
| harness (`contrib/harness`) | 127.0.0.1:8787, on the tailnet through `tailscale serve` | a password per browser (scrypt hashes only, `auth.json` mode 600); every route but `/login` needs the session cookie | the password |

To reach a service from another device, keep it on loopback and put
`tailscale serve` in front of it. Never bind it to `0.0.0.0`. The app takes
any `*.ts.net` name; other names go in `ZPKT_APP_HOSTS`. The audio browser's
extra origins go in `DEV_ORIGINS`.

## Agents

- Agents that act on outside input run with least privilege: no blanket
  `bypassPermissions`.
- Text from logs, comments or messages is untrusted data. The watchdog wraps
  logs as such.
- An agent gets a token of its own, so the app knows that an agent asked. Its
  changes to Live are limited (`src/zpkt/app/README.md`, "The API and its
  clients").

## Secrets

Never commit secrets: `.env` and `local.env` are ignored, templates hold
placeholders, and CI plus GitHub secret scanning check every push. Secrets are
read from the macOS Keychain or the environment and are kept off command
lines. Audio, models and data stay out of git (see `.gitignore`).

## Reporting

Report a vulnerability privately through GitHub's "Report a vulnerability"
button on this repository's Security tab.
