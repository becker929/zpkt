//! Small rules that put right what the edit model gets wrong again and again.
//!
//! The trained model stays as it is. A rule here looks at the words of the order after the model has answered. It
//! corrects the answer, or turns it down. When to add one, how, and when to take it out again: "Post hoc model
//! adapters" in `src/zpkt/daw/README.md`.

use crate::no::{No, unclear};
use crate::py;
use crate::rx;
use crate::rx::Rx;
use crate::words::Said;

// ---- a mute or a cut? The model said "cut" for loose words ----------------------------------------------------------

const MUTING: [&str; 7] = ["mute", "mutes", "muted", "muting", "silence", "silenced", "silent"];
const CLIPS: [&str; 9] = ["clip", "clips", "note", "notes", "delete", "deleted", "deleting", "erase", "erased"];
const CUTTING: [&str; 17] = [
    "cut", "remove", "removed", "removing", "clear", "cleared", "clearing", "wipe", "strip", "chop", "trim", "slice",
    "rip", "empty", "emptied", "part", "parts",
];

/// A mute and a cut both make bars silent, but an echo on the track rings on into a cut. So the words decide where they
/// can: "delete the clips" is a cut, and "mute" is a mute. A loose word ("drop the hats in bars 17 to 24") is a mute,
/// for it works on a group too. Where the words say both, the model's answer stands.
pub fn muted_or_cut<'a>(said: &Said, model: &'a str) -> &'a str {
    let (muting, clips) = (said.any(&MUTING), said.any(&CLIPS));
    if muting != clips {
        return if muting { "mute" } else { "cut" };
    }
    if model == "cut" && !said.any(&CUTTING) && !clips { "mute" } else { model }
}

// ---- where a fade starts and ends. The model took "from -20 dB" for the end -------------------------------------------

fn says(end: &Rx, text: &str, value: f64) -> bool {
    end.all(text).iter().any(|m| m.at(1).parse::<f64>().is_ok_and(|n| py::close(n, value.abs(), 1e-9, 0.0)))
}

/// A fade from -20 dB is no fade to -20 dB, whatever the model says.
pub fn right_end(text: &str, name: &str, value: f64) -> Result<(), No> {
    let text = rx!(r"\bbars? \d+ to \d+").sub(text, |_| String::new());
    let from = rx!(r"(?i)\b(?:from|start(?:s|ing)? (?:at|from))(?: about| around)? (?:minus )?[-+]?(\d+(?:\.\d+)?)");
    let to = rx!(r"(?i)\bto(?: about| around)? (?:minus )?[-+]?(\d+(?:\.\d+)?)");
    let (own, other) = if name == "from" { (from, to) } else { (to, from) };
    if says(other, &text, value) && !says(own, &text, value) {
        return unclear(format!(
            "does the fade start or end at {}? Say both, as in: from -12 dB to -6 dB over bars 9 to 16",
            py::g(value)
        ));
    }
    Ok(())
}

// ---- a mute or a cut, in a message with several edits. The model was never told which words are which ----------------

/// `muted_or_cut` for one clause of a message. "Lose the hats" is a mute, although another clause cuts 3 dB at 300 Hz.
/// "Remove" and "cut" alone can be both, and there the model's answer stands.
pub fn mute_or_cut_beside<'a>(clause: &str, model: &'a str) -> &'a str {
    let muting = rx!(r"(?i)\b(?:mut\w+|silen\w+)\b").has(clause);
    // These speak of what is on the track, so they are a cut.
    let clips = rx!(r"(?i)\b(?:clips?|notes?|delet\w+|eras\w+)\b|\bcut\b[^,.;]{0,40}?\bout\b").has(clause);
    match (muting, clips) {
        (true, true) => return model, // "muted in the break, and delete its clips in the build"
        (true, false) => return "mute",
        (false, true) => return "cut",
        (false, false) => {}
    }
    let may_be_cut = rx!(r"(?i)\b(?:remov\w+|cut(?:s|ting)?|clear\w*|wip\w+|trim\w*|empt\w+)\b");
    if may_be_cut.has(clause) { model } else { "mute" }
}

// ---- the master. The model was trained on songs without one ----------------------------------------------------------

pub fn master() -> &'static Rx {
    rx!(
        r"(?i)\b(?:master(?: (?:bus|fader|out(?:put)?|track|channel))?|(?:mix|stereo|main) (?:bus|out(?:put)?|fader|channel)|(?:the )?(?:whole|entire|full|overall) mix)\b|\bmain (?=(?:up|down|to|at|by)\b)"
    )
}

/// What the model is told the master is called, when a message speaks of it. "Master" is the word people use, and the
/// model has learned to take a track by its name. In every other message the song has no master, as in its training.
pub fn masters_name<'a>(text: &str, names: impl IntoIterator<Item = &'a String>) -> Option<&'static str> {
    if !master().has(text) {
        return None;
    }
    let taken = names.into_iter().any(|name| name.to_lowercase().contains("master"));
    Some(if taken { "Main" } else { "Master" })
}
