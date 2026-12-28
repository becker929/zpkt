# contrib

My own setup around the core. These parts run on my Mac every day, but they are tied to my
site, my accounts and my rig. They are here to read and borrow from, not to install as they are.

My own guidance for agents is [`guidance.md`](guidance.md): on my Mac they work only in `zpkt daw`. It is no rule of
zpkt's. `make local-guidance FROM=contrib/guidance.md` turns it on for one checkout.

| Folder | What it is | Tied to |
|---|---|---|
| [`harness/`](harness/) | The Mac end of my phone: Gemini CLI sessions, the HW002 lab, the artist agent's API, behind a password on my tailnet. | anthonybecker.me, Keychain secrets, Hammerspoon |
| [`mixdesk/`](mixdesk/) | The HW002 finishing desk: the Live set's mix on one screen and on the MiniLab 3, A/B/C monitoring, history, recipes. | my HW002 set, MiniLab 3 |
| [`arranger/`](arranger/) | The HW002 arranger: loops bounced from Live arranged on a phone page, with transitions, mix and kick pages. Writes the arrangement file the mix desk adds to. | my HW002 set |
| [`humming/`](humming/) | A humming transcriber: a hummed idea to notes, tempo and key. Research; no CLI. | — |
| [`studio/`](studio/) | My music studio's home page: every page and project behind one address, served by the app (`zpkt.app.adapters.studio`). | my projects in my home folder |
| [`walkthrough/`](walkthrough/) | A cold agent plays a producer who makes a track through the app and keeps a journal. | my Mac, Live |
| [`monkey/`](monkey/) | A monkey test of the app on a lab copy of a project, run only while I'm away. | my Mac, Live |
| [`aligneval/`](aligneval/) | Scores ways of finding where known words start in speech and singing. Research. | — |

One part left on 24 November 2026 for a private repo of its own, with its history. `becker929/zpkt-demo` holds the
tools that made the 33-second zpkt demo video from a screen recording of Live. It uses zpkt as a dependency.

My workflow, the design notes for these parts and a dated journal are in [`docs/`](docs/). The security model they share
(loopback only, a secret on everything) is in [`SECURITY.md`](../SECURITY.md).

Tests: `make test-all` from the repo root runs every part here that has a suite.
