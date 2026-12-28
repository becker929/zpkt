---
name: listening-rounds
description: >-
  How to run a listening round in zpkt: make versions of a few bars in Live, let a person pick one by ear on the rounds
  page, and turn the pick into the next step. Use when making, checking or sending a round (round.new, round.take,
  round.ready), when acting on a verdict, or when someone asks for versions, variations or options of a sound, loop,
  section or arrangement to choose between.
---

# Listening rounds

A round asks one question, answered by ear. The person's listening time and patience are what is scarce, not renders.
The commands and files are in the docstring of `src/zpkt/app/rounds.py`. This is how to use them well.

## Before building

1. **Know which sound they mean.** If their words could fit more than one sound, clip or slice, do not guess, and do not
   go off and analyse the audio. Ask, or send a round of the candidates, each alone. Never remove or replace a sound on a
   guess: undoing a wrong guess costs a whole round.
2. **Read the notes of the last few rounds.** What was kept, dropped or called too much still holds. A rule they gave for
   one section may not hold in another; if a rule matters to the question, make one version that breaks it and say so.
3. **Decide the kind of round.**

| Kind | Versions |
|---|---|
| Choose a method, part or arrangement | about nine, far apart |
| Tune one setting of a chosen method | the same method in all; sweep the setting both ways, extremes first, then small steps around the pick |
| Which sound do you mean? | one per candidate, each alone |
| Order of a whole piece | few (about four), since each one is long |
| A fix they asked for by name | one |

## Building

4. **Start sparse.** Version A is the barest that answers the question; the others add one thing at a time. "Too busy"
   is the most common complaint, and it is cheaper to add later than to find what to take away.
5. **Keep the versions far apart**, so a no to one does not rule out the rest. If one fault (a sound, a level, a clash)
   would sink most of them, put it in one or two.
6. **Leave `focus` empty** unless the question is about one sound. Each focus track is another render of every version,
   so one focus track about doubles the rendering.
7. **Check pitch and timing of any sound cut from a recording** before putting it against the others: its tuning against
   the chord, its notes against the grid, which stretches fit the key, and, for a
   drum loop, that it starts on its own beat 1.
8. **Set levels by what a sound adds in the mix**, not by its loudness alone: a full chord hides a sound that measures
   just as loud as another. When the ear and the meter disagree, the ear is right; find out what the meter missed.
9. **Work where nothing else is.** Lay versions on lanes you own or on bars past the last clip in the set. Do not move or
   delete the person's own clips.
10. **Render every version in one export.** An export costs about 13 s before any audio; nine versions taken one by one,
    with a few tries at each level, is ten minutes of someone waiting. `round.spread {n}` copies the round's bars once
    per version past the last clip and answers where each copy begins; change each copy there; `round.levels {n, what}`
    gives every version's loudness from one export, so set the clips' gains once, not by trying; `round.take_all {n}`
    renders, cuts and saves them all. Use `round.take` only for versions that differ in a fader, mute, device or
    automation, which the copies share.
11. **Time a drum sound before building on it, whole.** Its click must be on the beat. Judge a kick with all its layers
    and its rumble: in hard techno the low end often peaks well after the click, and a layer heard alone can seem late
    when the finished sound is not.
12. **Build from a script kept with the project**, one per round, reusing the last ones. The next round starts from it.

## Versions made by the DAW of our own (no Live)

When the versions are edits or substitutes rendered by `zpkt daw` (seconds each, no export), the round is the same
round on the same page; only the taking differs. Never put such versions on another page: the rounds page hides what
each is, loops the bars and keeps the pick (Anthony, 27 December 2026: "you should have used the ABC rounds testing
interface with looped playback and all").

```bash
zpkt daw round new SET spec.json            # {"question", "bars": [first, last], "versions": {"A": {"reveal"}}}
zpkt daw render PROJECT --substitutes --start B0 --end B1     # each version, cut to the round's bars
zpkt daw round take SET N KEY mix.wav --note how.json         # how.json: the edits or substitutes, to make it again
zpkt daw round ready SET N --url LINK
zpkt daw round read SET N --wait            # the pick, when it comes
```

`SET` is the set the app is on (its page shows that set's rounds). Live's own print of the same bars can be one of
the versions when the question is "does ours sound like Live's".

## Checking and sending

13. Take every version, then run the check. It fails on a missing or silent render and on two versions that sound the same:

    ```bash
    uv run python agent/skills/listening-rounds/scripts/check_round.py ROUND_FOLDER
    ```

    `ROUND_FOLDER` is the `folder` that `round.new` returned. Also check what the round claims: that a sound said to be
    gone is gone, and that sections start where they should.
14. Send it with `round.ready`, then check the page as the phone gets it: the same command with `--page URL`.
15. **Start a background wait for `ROUND_FOLDER/verdict.json` in the same turn.** Nothing else tells you about the pick.
    If the answer comes in the chat, stop the wait.
16. Tell them: the full link, a short table of what each version is, the one thing to listen for, and the quickest order
    to listen in. Name anything you changed that they did not ask for.

## After the pick

17. Write their exact words in the project's diary before acting on them, then what they settle: kept, dropped, for later.
18. **Take the words literally and act on the whole comment.** "Only bars 4 and 5" means those bars, as they sounded.
    A pick with "the others can be the build-up" is a decision about all of the versions.
19. A comment about all versions ("too chaotic") means the shared part is wrong. Find what they share first, and
    remove more than the one thing named if the measurements point to more.
20. Keep a list of the sounds and what is decided for each. When a loop is approved, go through that list for what is
    still open before starting the next round.

## Looking back

Every ten rounds or so, or when asked, count the rounds that only repaired an earlier one and why. `round.json`,
`take.json` and `verdict.json` hold the build, render and listening times. A cause seen twice becomes a line in this skill
or a check in the script. What is true of one song only goes in that song's notes, not here.
