# The words zpkt uses

One word for one thing, on the screens, in the commands and in the docs. Anthony chose these on 28 December 2026.
`tests/test_words.py` checks that no screen and no help text goes back to an old word.

| Word | What it means | The old word |
|---|---|---|
| **page** | A set of up to 24 controls, on the app's Desk and on the MiniLab. | surface |
| **sound test** | One instrument on a test track, with a riff and the knobs to play it with. Over the set's own tracks: a mix test. | panel |
| **checkpoint** | The whole mix, saved: every fader, send, mute and device value. | state |
| **option** | One of the settings to switch between on a page with a compare, one pad each. | compare state |
| **renderer** | The part of `zpkt daw` that makes the sound itself, with no Live. | engine |
| **MotL** | The separate program that `zpkt build --motl` hands a song spec to. | engine |
| **assistant** | Claude or Gemini, in Ask. | engine |
| **MiniLab link** | The script inside Live that connects the MiniLab to the app. | pager |

An old command still works. It is the same command under its old name, and the help no longer lists it.

An old word stays where changing it would break something that is already saved:

- **surface**: the folder `<sets_dir>/surfaces/`, the files in it, and the old desk's routes (`/api/surface/...`).
  The code that reads those files keeps the word too (`zpkt.app.surfaces`).
- **panel**: a sound test's track in Live (`panel NAME`), its file (`NAME.panel.json`) and the first line it prints,
  which Zpkt web reads. Saved songs name those tracks. The modules keep the word too (`zpkt.ableton_live.panel`).
- **state**: the folder of the checkpoints (`<sets_dir>/state/`), `compare.states` in a page's file, and the code that
  reads them (`zpkt.ableton_live.state`). A control's name, such as `Kick bus/volume`, is still a state key.
- **engine**: `rendered_by` in a build's `build.json`, the audio log's source and Ask's saved conversations. The
  modules keep the word too (`zpkt.engine` for MotL, `zpkt.app.ask.engines`). Live's **audio engine** is Ableton's
  own name for it.
- **pager**: the script's file (`contrib/mixdesk/pager.py`) and its name inside Live (`zpkt_mixdesk_pager`). With a
  new name there, a running Live would hold two scripts, and both would take the MiniLab. The code around it keeps
  the word too (`zpkt.ableton_live.desk_pager`). In the app's page code, a pager is a row of keys that turns pages.
