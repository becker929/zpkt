//! What zpkt plays in place of Live's own (`zpkt_project::near`), by `zpkt daw render` itself, on made-up songs.

use std::path::Path;
use std::sync::{Arc, Mutex};

use serde_json::{Value, json};
use zpkt_base::rig::Rig;
use zpkt_base::{Project, audio};
use zpkt_project::args;
use zpkt_render::command::{self, Talk};
use zpkt_render::pool::Scratch;

const RATE: f64 = 44100.0;

struct Song {
    folder: Scratch,
    rig: Rig,
}

impl Song {
    fn new(name: &str, tracks: impl FnOnce(&Project, &Path) -> Vec<Value>) -> Song {
        let folder = Scratch::new(name).unwrap();
        let home = folder.0.to_string_lossy().into_owned();
        let rig = Rig::load(&|name| match name {
            "ZPKT_RIG_CONFIG" => Some(format!("{home}/none")),
            "ZPKT_DATA_DIR" | "HOME" => Some(home.clone()),
            _ => None,
        });
        let mut project = Project::new(folder.0.join("song"), "song", 120.0).unwrap();
        let mut rows = tracks(&project, &folder.0);
        rows.push(track(&project, 1000, "Main", "main", json!([]), json!([])));
        project.data["tracks"] = rows.into();
        project.save().unwrap();
        Song { folder, rig: rig.unwrap() }
    }

    /// Render the Main. Answers the left side, or why not, and what was said.
    fn render(&self, more: &[&str]) -> (Result<Vec<f32>, String>, String) {
        let song = self.folder.0.join("song").to_string_lossy().into_owned();
        let words = ["render", &song].into_iter().chain(more.iter().copied());
        let args = args::parse(&words.map(str::to_owned).collect::<Vec<_>>()).unwrap_or_else(|_| panic!("the words"));
        let said = Arc::new(Mutex::new(Vec::<String>::new()));
        let say: zpkt_render::render::Say = {
            let said = said.clone();
            Arc::new(move |line: &str| said.lock().unwrap().push(line.to_owned()))
        };
        let made = command::render(&self.rig, &args, &Talk { out: say.clone(), err: say, events: false }, None);
        let said = said.lock().unwrap().clone();
        let file = said.iter().find_map(|line| line.strip_prefix("Main").and_then(|line| line.split_once(": ")));
        let sound = match made {
            Ok(_) => Ok(audio::read(Path::new(file.expect("a file").1), 0, usize::MAX).unwrap().0.swap_remove(0)),
            Err(why) => Err(why.0),
        };
        (sound, said.join("\n"))
    }
}

fn track(project: &Project, id: i64, name: &str, kind: &str, clips: Value, devices: Value) -> Value {
    json!({
        "id": id, "name": name, "kind": kind, "group": -1, "out": "main", "volume": 1.0, "pan": 0.0, "on": true,
        "sends": [], "clips": clips, "devices": devices, "flags": [], "print": name,
        "xml": project.put(b"<Track/>").unwrap(),
    })
}

/// A file with a click every half second, from 0.25 s on, each as loud as its number.
fn clicks(folder: &Path, count: usize) -> String {
    let mut side = vec![0f32; (count as f64 * 0.5 * RATE) as usize];
    for click in 0..count {
        let at = ((0.25 + 0.5 * click as f64) * RATE) as usize;
        for n in 0..300 {
            side[at + n] = 0.5 * (1.0 - n as f32 / 300.0) * (n as f32 * 0.5).sin();
        }
    }
    let file = folder.join("clicks.wav");
    audio::write_wav(&file, &[&side, &side], RATE as u32).unwrap();
    file.to_string_lossy().into_owned()
}

/// Where the clicks are: seconds.
fn heard(sound: &[f32]) -> Vec<f64> {
    let mut out: Vec<f64> = Vec::new();
    for (at, sample) in sound.iter().enumerate() {
        let at = at as f64 / RATE;
        if sample.abs() > 0.15 && out.last().is_none_or(|last| at - last > 0.1) {
            out.push(at);
        }
    }
    out
}

/// A track with one clip of 16 beats, the clicks as fast as they are for 4 s, then half as fast.
fn slower(project: &Project, folder: &Path, mode: i64, pitch: f64) -> Value {
    let file = clicks(folder, 12);
    let marks = [(0.0, 0.0), (4.0, 8.0), (6.0, 16.0)];
    let marks: String =
        marks.iter().map(|(second, beat)| format!("<WarpMarker SecTime='{second}' BeatTime='{beat}'/>")).collect();
    let xml = format!(
        "<AudioTrack><DeviceChain><MainSequencer><Sample><ArrangerAutomation><Events><AudioClip Time='0'>\
         <Name Value='clicks'/><SampleRef><FileRef><Path Value='{file}'/></FileRef></SampleRef>\
         <WarpMarkers>{marks}</WarpMarkers></AudioClip></Events></ArrangerAutomation></Sample></MainSequencer>\
         </DeviceChain></AudioTrack>"
    );
    let clip = json!({
        "kind": "audio", "name": "clicks", "file": file, "start": 0.0, "end": 16.0, "warped": true, "mode": mode,
        "from_s": 0.0, "to_s": 16.0, "gain": 1.0, "pitch": pitch, "fade_in": 0.0, "fade_out": 0.0, "edge_in": true,
        "edge_out": true, "fades": true, "loop": false, "rel": 0.0, "bpm": null, "at_s": 0.0, "free": false,
        "stretchable": false, "plain": false,
    });
    let mut out = track(project, 1, "Voice", "audio", json!([clip]), json!([]));
    out["xml"] = project.put(xml.as_bytes()).unwrap().into();
    out
}

#[test]
fn a_clip_with_more_than_one_speed_keeps_its_time() {
    let want = [0.25, 0.75, 1.25, 1.75, 2.25, 2.75, 3.25, 3.75, 4.5, 5.5, 6.5, 7.5];
    let check = |mode: i64, pitch: f64| {
        let song = Song::new("bent", |project, folder| vec![slower(project, folder, mode, pitch)]);
        let (sound, said) = song.render(&[]);
        let found = heard(&sound.unwrap());
        assert_eq!(found.len(), want.len(), "mode {mode}, {pitch}: {found:?}");
        for (found, want) in found.iter().zip(want) {
            assert!((found - want).abs() < 0.015, "mode {mode}, {pitch}: {found} and not {want}");
        }
        assert!(said.contains("Voice: a stretched clip"), "{said}");
    };
    std::thread::scope(|scope| {
        for (mode, pitch) in [(0, 0.0), (3, 0.0), (4, 0.0), (6, -3.0), (0, 5.0)] {
            scope.spawn(move || check(mode, pitch));
        }
    });
}

#[test]
fn a_cut_clip_goes_on_as_it_would_have() {
    let song = Song::new("cut", |project, folder| {
        let mut voice = slower(project, folder, 4, 0.0);
        let clip = &mut voice["clips"][0];
        (clip["start"], clip["from_s"]) = (json!(6.0), json!(6.0));
        vec![voice]
    });
    let found = heard(&song.render(&[]).0.unwrap());
    let want = [3.25, 3.75, 4.5, 5.5, 6.5, 7.5];
    assert_eq!(found.len(), want.len(), "{found:?}");
    assert!(found.iter().zip(want).all(|(found, want)| (found - want).abs() < 0.015), "{found:?}");
}

#[test]
fn without_stand_ins_it_still_says_what_is_missing() {
    let song = Song::new("without", |project, folder| vec![slower(project, folder, 4, 0.0)]);
    let why = song.render(&["--no-substitutes"]).0.unwrap_err();
    assert!(why.contains("Voice: a stretched audio clip"), "{why}");
}
