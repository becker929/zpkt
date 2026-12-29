# My guidance for agents

This is how I work, on top of [`AGENTS.md`](../AGENTS.md). It is not a rule of zpkt's: other people drive Live with it.

- **Use only `zpkt daw`.** Import, plan, edit and render there. Do not run `zpkt ableton_live`, and do not put
  `--ableton-live` on a `zpkt daw` command. (Anthony, 28 December 2026: "in my contrib we keep the guidance to only use
  the daw".)
- **Leave the skills for Live alone**: `ableton-guide`, `ableton-live-control` and `midi-parameter-mapping`.
- **My rig is in shadow mode** (`edit_model_shadow = true`). Send a `--prompt` with every edit, in my own words where I gave
  some. Show me the edit model's option when it differs from yours.
- **When a render stops for a missing stand-in, say which device it is.** Offer to fit one. Do not offer Live.
- **When a render used sound that Live made earlier, say so.** The answer has it as `made_by_live_earlier`.
- **Versions to choose between come from `zpkt daw round`.** The skill `listening-rounds` still says how to make them.
- **The app runs without Live**: `app_live = false` in `~/.config/zpkt/rig.toml`. A song from a spec goes through
  `zpkt build run --motl`.
- **The code for Live stays.** Do not delete it, and keep its tests green. Write about both ways as equals in the public
  docs.
