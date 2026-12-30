//! The whole song as the pages draw it: its tracks as lanes, and what plays in each clip (static/shell/timeline.js).
//!
//! ```text
//! view(project)    {"tempo", "bars", "beats_per_bar", "locators", "tracks", "clips", "files"}
//!     tracks       [{"id", "name", "color", "muted", "hush", "regions": [{"id", "start", "end", "name", "color", "muted"}]}]
//!     clips        {region's id: what plays in it}: a file and how it lies on the beats, or notes
//!     files        the files of the audio clips. The page must not see them: whoever serves this gives each another name
//! ```
//!
//! It comes from the project alone, and Live has no part in it.
//!
//! What is silent looks silent, also where the track's own switch is on: who is heard, and why not, says `crate::ears`, as in the
//! chat. A clip that is heard in some of its bars only is drawn in pieces, and each piece has the clip's id.

use std::collections::BTreeSet;
use std::io::Read;
use std::path::Path;

use serde_json::{Value, json};
use zpkt_base::audio;
use zpkt_base::project::{get, id, list, number, text, truthy};
use zpkt_words::words::BAR;
use zpkt_words::{Project, Row};

use crate::ears;

/// Notes of one clip.
const MAX_NOTES: usize = 2000;
/// A track's colour is a number in its set. These are the colours that Live shows for them, in its order.
const COLORS: &str = concat!(
    "ff94a6 ffa529 cc9927 f7f47c bffb00 1aff2f 25ffa8 5cffe8 8bc5ff 5480e4 92a7ff d86ce4 e553a0 ffffff ",
    "ff3636 f66c03 99724b fff034 87ff67 3dc300 00bfaf 19e9ff 10a4ee 007dc0 886ce4 b677c6 ff39d4 d0d0d0 ",
    "e2675a ffa374 d3ad71 edffae d2e498 bad074 9bc48d d4fde1 cdf1f8 b9c1e3 cdbbe4 ae98e5 e5dce1 a9a9a9 ",
    "c6928b b78256 99836a bfba69 a6be00 7db04d 88c2ba 9bb3c4 85a5c2 8393cc a595b5 bf9fbe bc7196 7b7b7b ",
    "af3333 a95131 724f41 dbc300 85961f 539f31 0a9c8e 236384 1a2f96 2f52a2 624bad a34bad cc2e6e 3c3c3c"
);

/// The colour that a track has in its set. It stands near the top, before the clips.
fn color(file: &Path) -> String {
    const MARK: &[u8] = b"<Color Value=\"";
    let mut head = Vec::new();
    let read = std::fs::File::open(file).and_then(|held| held.take(16384).read_to_end(&mut head));
    let number = |at: usize| {
        let digits = head[at + MARK.len()..].iter().take_while(|byte| byte.is_ascii_digit());
        let digits: String = digits.map(|byte| char::from(*byte)).collect();
        let behind = head.get(at + MARK.len() + digits.len());
        digits.parse::<usize>().ok().filter(|_| behind == Some(&b'"'))
    };
    let mut marks = (0..head.len()).filter(|at| head[*at..].starts_with(MARK));
    let found = read.ok().and_then(|_| marks.find_map(number));
    found.and_then(|n| COLORS.split(' ').nth(n)).map(|color| format!("#{color}")).unwrap_or_default()
}

/// The file, and where in it the clip is: `sm` is the clip's own place at its start, `markers` are [second, place].
fn audio_clip(clip: &Value, tempo: f64) -> Value {
    let from = number(clip, "from_s");
    let mut out = json!({"kind": "audio", "file": clip["file"], "warping": false, "sm": from, "looping": false});
    if !truthy(get(clip, "warped")) {
        let speed = 2f64.powf(number(clip, "pitch") / 12.0);
        if speed != 1.0 {
            // Another pitch runs through the file at another speed
            out["warping"] = true.into();
            out["markers"] = json!([[0.0, 0.0], [speed * 60.0 / tempo, 1.0]]);
            out["sm"] = (from * tempo / 60.0 / speed).into();
        }
        return out;
    }
    let looping = truthy(get(clip, "loop"));
    // Of a clip that is stretched unevenly the project has no markers: its file is drawn at the song's tempo then
    let own = Some(number(clip, "bpm")).filter(|bpm| *bpm != 0.0);
    let (beat, at) = (60.0 / own.unwrap_or(tempo), number(clip, "at_s"));
    out["warping"] = true.into();
    out["markers"] = json!([[at, 0.0], [at + beat, 1.0]]);
    out["looping"] = looping.into();
    out["sm"] = (from + if looping { number(clip, "rel") } else { 0.0 }).into();
    out["ls"] = from.into();
    out["le"] = clip["to_s"].clone();
    out
}

fn midi_clip(clip: &Value) -> Value {
    let notes = list(clip, "notes");
    json!({
        "kind": "midi", "looping": clip["loop_on"], "sm": number(clip, "loop_start") + number(clip, "start_rel"),
        "ls": clip["loop_start"], "le": clip["loop_end"], "notes": notes[..notes.len().min(MAX_NOTES)],
    })
}

/// The clip from beat to beat, and whether that part is silent.
fn pieces(clip: &Value, heard: &BTreeSet<i64>) -> Vec<(f64, f64, bool)> {
    let (start, end) = (number(clip, "start"), number(clip, "end"));
    if truthy(get(clip, "off")) {
        return vec![(start, end, true)];
    }
    let mut out: Vec<(f64, f64, bool)> = Vec::new();
    let first = (start / BAR).floor() as i64 + 1;
    for bar in first..=first.max((end / BAR).ceil() as i64) {
        let (silent, until) = (!heard.contains(&bar), end.min(bar as f64 * BAR));
        match out.last_mut() {
            Some(last) if last.2 == silent => last.1 = until,
            Some(last) => {
                let begin = last.1;
                out.push((begin, until, silent));
            }
            None => out.push((start, until, silent)),
        }
    }
    out
}

pub fn view(project: &Project) -> Row {
    let (tempo, mut tracks, mut clips, mut files) = (project.tempo(), Vec::new(), Row::new(), BTreeSet::new());
    for (track, row) in project.tracks().iter().zip(ears::heard(project)) {
        let (lane, mut regions) = (format!("t{}", id(track)), Vec::new());
        let xml = text(track, "xml");
        let color = if xml.is_empty() { String::new() } else { color(&project.dir.join("blobs").join(xml)) };
        for (n, clip) in list(track, "clips").iter().enumerate() {
            let ident = format!("{lane}.{n}");
            let mut inside = if text(clip, "kind") == "midi" { midi_clip(clip) } else { audio_clip(clip, tempo) };
            inside["start"] = clip["start"].clone();
            inside["end"] = clip["end"].clone();
            if inside["kind"] == "audio" {
                files.insert(text(clip, "file").to_owned());
            }
            clips.insert(ident.clone(), inside);
            for (start, end, silent) in pieces(clip, &row.bars) {
                regions.push(json!({
                    "id": ident, "start": start, "end": end, "name": clip["name"], "color": color, "muted": silent,
                }));
            }
        }
        tracks.push(json!({
            "id": lane, "name": track["name"], "color": color, "muted": row.bars.is_empty(), "hush": row.why,
            "regions": regions,
        }));
    }
    let bars = ((project.end_beat() / BAR).ceil() as i64).max(1);
    let out = json!({
        "tempo": tempo, "beats_per_bar": BAR, "bars": bars, "locators": [], "tracks": tracks, "clips": clips, "files": files,
    });
    out.as_object().cloned().unwrap_or_default()
}

/// The outline of a sound file: the loudest sample of each 1/`rate` s of it (all channels), 0..255, and its length in seconds.
pub fn outline(file: &Path, rate: u32) -> zpkt_base::Result<Value> {
    let (sides, info) = audio::read(file, 0, usize::MAX)?;
    let (step, frames) = ((info.rate / rate).max(1) as usize, sides.first().map_or(0, Vec::len));
    let loudest = |begin: usize| {
        let end = frames.min(begin + step);
        let most = sides.iter().flat_map(|side| &side[begin..end]).fold(0f32, |most, x| x.abs().max(most));
        // a whole step is reckoned in single precision, and the rest at the end in double, as numpy does it
        let level = if end - begin == step {
            f64::from((most * 255.0).round_ties_even())
        } else {
            (f64::from(most) * 255.0).round_ties_even()
        };
        level.min(255.0) as i64
    };
    let peaks: Vec<i64> = (0..frames).step_by(step).map(loudest).collect();
    let rate = f64::from(info.rate);
    Ok(json!({"rate": rate / step as f64, "seconds": frames as f64 / rate, "peaks": peaks}))
}
