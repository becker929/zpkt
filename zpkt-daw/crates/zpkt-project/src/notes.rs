//! The notes that clips play, with their loops played out (`render.expand_notes`).

use serde_json::{Value, json};
use zpkt_base::Result;
use zpkt_base::project::{list, text, yes};

use crate::importer::sort_notes;
use crate::py::Num;

/// Every note that the MIDI clips play in [start, end), with its beat counted from `start`: [pitch, beat, beats,
/// velocity] each.
pub fn expand<'a>(clips: impl IntoIterator<Item = &'a Value>, start: Num, end: Num) -> Result<Vec<Value>> {
    let mut out = Vec::new();
    for clip in clips {
        if text(clip, "kind") != "midi" {
            continue;
        }
        let of = |key: &str| Num::of(clip, key);
        let (from, until, turn, begin) = (of("start")?, of("end")?, of("loop_end")?, of("loop_start")?);
        let round = turn - begin;
        let offset = begin + of("start_rel")?; // the clip-time that sounds at the clip's first beat
        let looped = yes(clip, "loop_on");
        let length = until - from;
        let rounds = if looped && round.get() > 0.0 {
            ((length + of("start_rel")?).get() / round.get()).ceil() as i64 + 1
        } else {
            1
        };
        for k in 0..rounds {
            for note in list(clip, "notes") {
                let one = |at: usize| Num::read(&note[at]).unwrap_or(Num::Float(0.0));
                let at = one(1);
                if looped && at.get() < begin.get() && k > 0 {
                    continue; // a note before the loop is heard only on the way in, in the first round
                }
                if looped && at.get() >= turn.get() && (k > 0 || offset.get() < turn.get()) {
                    continue; // the clip turns back at the loop's end and never gets to it
                }
                let song = from + (at - offset) + Num::Int(k) * round;
                let stop = (song + one(2)).min(until);
                let when = song.get();
                if when < from.get() || when >= until.get() || when >= end.get() || when < start.get() {
                    continue;
                }
                out.push(json!([note[0], Value::from(song - start), Value::from(stop - song), note[3]]));
            }
        }
    }
    sort_notes(&mut out);
    Ok(out)
}
