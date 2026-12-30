//! Plug-ins in processes of their own, with the toy plug-in of the Python tests (`tests/daw/toy_vst2.c`). What the
//! processes do is tested there too, with either end of the line in Python (`tests/daw/test_kept.py`).
#![cfg(target_os = "linux")]

use std::path::{Path, PathBuf};
use std::process::Command;
use std::sync::atomic::{AtomicBool, Ordering::Relaxed};
use std::sync::{Arc, OnceLock};
use std::time::Duration;

use serde_json::{Value, json};
use zpkt_host::compare::{Piece, apart_db, part, piece};
use zpkt_host::crew::Crew;
use zpkt_host::hosted::{Play, no_racks, open_chain, run_chain};
use zpkt_host::kept::{KeptPlugin, Way};
use zpkt_host::listening::{Listening, Stretch};
use zpkt_host::model::{Note, Sound, moves};

const RATE: usize = 44100;
const SONG_S: usize = 40;

/// The toy, as an effect or as an instrument, and a folder for its settings.
fn toy(instrument: bool) -> PathBuf {
    static BUILT: [OnceLock<PathBuf>; 2] = [OnceLock::new(), OnceLock::new()];
    zpkt_host::use_program(env!("CARGO_BIN_EXE_zpkt-seat").into(), Vec::new());
    BUILT[usize::from(instrument)]
        .get_or_init(|| {
            let folder = PathBuf::from(env!("CARGO_TARGET_TMPDIR")).join(format!("toy-{instrument}"));
            std::fs::create_dir_all(&folder).unwrap();
            let source = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../tests/daw/toy_vst2.c");
            let made = folder.join("toy.so");
            let kind = if instrument { "-DINSTRUMENT" } else { "-DEFFECT" };
            let args = [kind, "-O2", "-shared", "-fPIC", "-o"];
            assert!(Command::new("cc").args(args).arg(&made).arg(source).arg("-lm").status().unwrap().success());
            made
        })
        .clone()
}

struct Toy {
    device: Value,
    blobs: PathBuf,
}

/// The toy with these settings: feedback, motion, the delay in samples, and what else `toy_vst2.c` has.
fn device(instrument: bool, feedback: f32, motion: f32, delay: u32) -> Toy {
    let path = toy(instrument);
    let mut state = vec![0u8; 28];
    for value in [feedback, motion, (delay as f32 - 1.0) / 99999.0, 0.0, 0.0, 0.0, 0.0] {
        state.extend(value.to_le_bytes());
    }
    let name = format!("toy-{feedback}-{motion}-{delay}");
    let blobs = path.parent().unwrap().to_owned();
    std::fs::write(blobs.join(&name), state).unwrap();
    Toy { device: json!({"kind": "vst2", "name": "toy", "path": path, "state": name, "index": 0}), blobs }
}

impl Toy {
    fn keep(&self) -> Arc<KeptPlugin> {
        KeptPlugin::new(&self.device, &self.blobs, RATE as u32, 3, None).unwrap()
    }

    /// Opened for this, and run in one piece.
    fn fresh(&self, moves: Value, lag: usize, audio: Option<&Sound>, notes: &[Note]) -> Sound {
        let mut device = self.device.clone();
        device["moves"] = moves;
        let mut chain = open_chain(&[device], &self.blobs, RATE as u32, &no_racks).unwrap();
        chain[0].set_lag(lag);
        chain[0].run(audio, &Play::new(SONG_S * RATE, 120.0, 0.0, notes)).unwrap()
    }
}

fn song() -> Sound {
    let mut x = 7u64;
    let mut noise = || {
        x = x.wrapping_mul(6_364_136_223_846_793_005).wrapping_add(1_442_695_040_888_963_407);
        ((x >> 40) as f32 / (1 << 24) as f32 - 0.5) * 0.3
    };
    [0, 1].map(|_| (0..SONG_S * RATE).map(|_| noise()).collect())
}

fn times(sound: &mut Sound, from_s: usize, to_s: usize, by: f32) {
    sound.iter_mut().for_each(|side| side[from_s * RATE..to_s * RATE].iter_mut().for_each(|x| *x *= by));
}

fn close(right: Piece, made: Piece) -> bool {
    apart_db(right, made).unwrap() < -90.0
}

fn play(fx: &KeptPlugin, audio: Option<&Sound>, notes: &[Note], way: Way) -> Sound {
    fx.run(audio, &Play::new(SONG_S * RATE, 120.0, 0.0, notes), way).unwrap()
}

fn at(last: &serde_json::Map<String, Value>, what: &str) -> f64 {
    last[what].as_f64().unwrap() / RATE as f64
}

#[test]
fn only_what_changed_is_rendered() {
    let toy = device(false, 0.5, 0.0, 3000);
    let (fx, mut sound) = (toy.keep(), song());
    let way = Way::default();
    assert!(close(piece(&toy.fresh(Value::Null, 0, Some(&sound), &[])), piece(&play(&fx, Some(&sound), &[], way))));
    assert_eq!(fx.last()["stretches"], 3);
    times(&mut sound, 20, 21, 0.5);
    let right = toy.fresh(Value::Null, 0, Some(&sound), &[]);
    assert!(close(piece(&right), piece(&play(&fx, Some(&sound), &[], way))));
    let last = fx.last();
    assert_eq!(last["how"], "from marks");
    assert!((15.0..=20.0).contains(&at(&last, "from")) && at(&last, "to") <= 25.0);
    let again = play(&fx, Some(&sound), &[], way);
    assert_eq!(fx.last()["how"], "nothing changed");
    // While nobody waits it is played in one piece, and is then the same to the last bit.
    let enough = AtomicBool::new(true);
    let afresh = Way { afresh: Some(&enough), ..way };
    let said = fx.run(Some(&sound), &Play::new(SONG_S * RATE, 120.0, 0.0, &[]), afresh).unwrap_err();
    assert!(said.0.contains("somebody waits"));
    assert!(play(&fx, Some(&sound), &[], way) == again);
    enough.store(false, Relaxed);
    assert!(play(&fx, Some(&sound), &[], afresh) == right && fx.is_exact());
    let found = fx.check(true).unwrap();
    assert!(found["apart_db"].as_f64().unwrap() < -200.0 && found["at_fault"] == false);
}

/// A sound put into a pause of the song and taken out again: the marks before it have only heard the pause.
#[test]
fn a_pause_that_is_silent_again_keeps_its_marks() {
    let toy = device(false, 0.3, 0.0, 2000);
    let (fx, mut sound) = (toy.keep(), song());
    let way = Way::default();
    let noise = sound.clone();
    times(&mut sound, 3, 36, 0.0);
    let mut filled = sound.clone();
    for (side, noise) in filled.iter_mut().zip(&noise) {
        side[26 * RATE..27 * RATE].copy_from_slice(&noise[26 * RATE..27 * RATE]);
    }
    times(&mut filled, 1, 2, 0.5);
    times(&mut filled, 37, 38, 0.5);
    play(&fx, Some(&filled), &[], way);
    let back = play(&fx, Some(&sound), &[], way);
    assert!(close(piece(&toy.fresh(Value::Null, 0, Some(&sound), &[])), piece(&back)));
    assert!(fx.last()["rested"].as_f64().unwrap() > 0.0, "{:?}", fx.last());
    times(&mut filled, 1, 2, 2.0);
    let again = play(&fx, Some(&filled), &[], way);
    let last = fx.last();
    assert!(at(&last, "from") >= 20.0, "{last:?}"); // the mark at 24 s
    assert!(close(piece(&toy.fresh(Value::Null, 0, Some(&filled), &[])), piece(&again)));
}

#[test]
fn a_knob_is_turned_behind_a_delay() {
    let toy = device(false, 0.2, 0.5, 2000); // its motion runs from the start
    let (fx, sound) = (toy.keep(), song());
    let knob = |points: Value| json!([{"path": null, "param": 0, "events": points, "range": [0.0, 1.0]}]);
    for (drawn, from) in [
        (json!([[0, 0.4]]), 0.0..=0.1),
        (json!([[0, 0.4], [40, 0.4], [40, 0.1], [44, 0.1], [44, 0.4]]), 15.0..=20.0), // 20 to 22 s
        (json!([[0, 0.4], [40, 0.4], [40, 0.1], [42, 0.1], [42, 0.4]]), 15.0..=21.0),
    ] {
        let (lag, drawn) = (700, knob(drawn));
        let turned = moves(&json!({"moves": drawn})).unwrap();
        let made = play(&fx, Some(&sound), &[], Way { moves: &turned, lag, ..Way::default() });
        assert!(close(piece(&toy.fresh(drawn, lag, Some(&sound), &[])), piece(&made)));
        assert!(from.contains(&at(&fx.last(), "from")), "{:?}", fx.last());
    }
}

#[test]
fn a_long_note_is_struck_once_however_often_the_song_is_edited() {
    let toy = device(true, 0.0, 0.0, 1);
    let fx = toy.keep();
    let mut notes: Vec<Note> =
        vec![[36.0, 1.0, 70.0, 100.0], [60.0, 20.0, 1.0, 100.0], [62.0, 40.0, 1.0, 100.0], [64.0, 56.0, 1.0, 100.0]];
    play(&fx, None, &notes, Way::default());
    while notes.len() > 1 {
        notes.remove(1);
        let made = play(&fx, None, &notes, Way::default());
        assert!(close(piece(&toy.fresh(Value::Null, 0, None, &notes)), piece(&made)));
        assert_eq!(fx.last()["how"], "from marks");
    }
}

fn stretch(begin_s: usize) -> Stretch {
    let begin = begin_s * RATE;
    Stretch { begin, heed: begin, frames: SONG_S * RATE, most: 64, ..Stretch::default() }
}

fn heard(one: &Listening, edited: &Sound, begin_s: usize, until: usize) -> Sound {
    let begin = begin_s * RATE;
    one.onward(Some(&part(piece(edited), begin, until).map(<[f32]>::to_vec)), until - begin, 120.0).unwrap()
}

#[test]
fn a_plug_in_that_is_as_before_again_rests_and_goes_on_where_it_has_to() {
    let toy = device(false, 0.5, 0.0, 2000);
    let (fx, sound) = (toy.keep(), song());
    let was = play(&fx, Some(&sound), &[], Way::default());
    let mut edited = sound.clone();
    times(&mut edited, 5, 6, 0.0);
    times(&mut edited, 25, 26, 0.0); // after it rests: it has to go on after all
    let one = Listening::new(fx.clone(), stretch(4)).unwrap();
    one.over.store(6 * RATE, Relaxed);
    one.settles.store(true, Relaxed);
    let made = heard(&one, &edited, 4, 20 * RATE);
    assert!(one.goes_on(2.0));
    let right = toy.fresh(Value::Null, 0, Some(&edited), &[]);
    let song = |sound: &Sound, from: usize, to: usize| part(piece(sound), from * RATE, to * RATE).map(<[f32]>::to_vec);
    assert!(close(piece(&song(&right, 5, 19)), piece(&song(&made, 1, 15))));
    assert!(song(&made, 8, 15) == song(&was, 12, 19)); // to the last bit
    let made = heard(&one, &edited, 4, 28 * RATE);
    assert!(!one.goes_on(20.0));
    assert!(close(piece(&song(&right, 5, 27)), piece(&song(&made, 1, 23))));
    one.close();
}

#[test]
fn a_plug_in_that_has_to_run_in_says_why() {
    let toy = device(false, 0.3, 0.0, 2000);
    let (fx, sound) = (toy.keep(), song());
    let one = Listening::new(fx.clone(), stretch(9)).unwrap();
    heard(&one, &sound, 9, 11 * RATE);
    let why = one.cold().unwrap().unwrap();
    assert!(why.starts_with("it had not heard the song yet, open for "), "{why}");
    one.close();
    play(&fx, Some(&sound), &[], Way::default());
    let mut edited = sound.clone();
    times(&mut edited, 10, 11, 0.0);
    let one = Listening::new(fx, stretch(9)).unwrap();
    heard(&one, &edited, 9, 11 * RATE);
    assert_eq!(one.cold().unwrap(), None);
    one.close();
}

#[test]
fn what_was_listened_to_is_not_played_again() {
    let toy = device(false, 0.3, 0.0, 2000);
    let (fx, sound) = (toy.keep(), song());
    play(&fx, Some(&sound), &[], Way::default());
    let mut edited = sound.clone();
    times(&mut edited, 10, 11, 0.0);
    let one = Listening::new(fx.clone(), stretch(9)).unwrap();
    one.over.store(11 * RATE, Relaxed);
    one.settles.store(true, Relaxed);
    for until in [11, 12, 13, 15, 17, 20] {
        heard(&one, &edited, 9, until * RATE);
    }
    assert!(one.cold().unwrap().is_none() && one.goes_on(2.0) && one.accept().unwrap());
    let made = play(&fx, Some(&edited), &[], Way::default());
    assert_eq!(fx.last()["how"], "nothing changed");
    assert!(close(piece(&toy.fresh(Value::Null, 0, Some(&edited), &[])), piece(&made)));
}

#[test]
fn who_stops_a_plug_in_that_plays_does_not_wait_for_ever() {
    let toy = device(false, 0.5, 0.0, 3000);
    let fx = toy.keep();
    let long = song().map(|side| side.repeat(12));
    fx.wait().unwrap();
    let plays = {
        let fx = fx.clone();
        std::thread::spawn(move || {
            fx.run(Some(&long), &Play::new(long[0].len(), 120.0, 0.0, &[]), Way::default()).map(|_| ())
        })
    };
    while fx.holds() == 0 {
        std::thread::sleep(Duration::from_millis(1));
    }
    std::thread::sleep(Duration::from_millis(60));
    fx.stop();
    assert!(plays.join().unwrap().unwrap_err().0.contains("its process ended"));
    assert!(fx.is_broken() && !fx.lives());
}

#[test]
fn a_crew_opens_its_chains_ahead_and_says_what_is_wrong() {
    let toy = device(false, 0.3, 0.0, 700);
    let folder = PathBuf::from(env!("CARGO_TARGET_TMPDIR")).join("crew");
    std::fs::create_dir_all(&folder).unwrap();
    let sound = song();
    zpkt_base::audio::write_npy(&folder.join("in.npy"), &piece(&sound)).unwrap();
    let job = |name: &str, devices: &[&Value]| {
        json!({
            "rate": RATE, "frames": SONG_S * RATE, "tempo": 120.0, "start_beat": 0.0, "notes": [], "keys": {},
            "devices": devices, "input": folder.join("in.npy"), "blobs": toy.blobs,
            "output": folder.join(format!("{name}.npy")),
        })
    };
    let gone = json!({"kind": "vst3", "name": "Gone", "path": "/nowhere/gone.vst3"});
    let crew = Crew::new(1);
    let (a, b, c) = (job("a", &[&toy.device]), job("b", &[&toy.device, &toy.device]), job("c", &[&gone]));
    for (name, job) in [("a", &a), ("b", &b), ("c", &c)] {
        crew.expect(name, job["devices"].as_array().unwrap(), &toy.blobs, RATE as u32).unwrap();
    }
    // Three chains named, one process: the others wait their turn and still run when they are asked for first.
    let (c, b) = (crew.run("c", &c).unwrap(), crew.run("b", &b).unwrap());
    let a = crew.run("a", &a).unwrap().recv().unwrap().unwrap();
    assert!(c.recv().unwrap().unwrap_err().0.contains("no plug-in at"));
    assert_eq!(b.recv().unwrap().unwrap()["devices"].as_array().unwrap().len(), 2);
    assert_eq!((&a["devices"][0]["kind"], &a["devices"][0]["name"]), (&json!("vst2"), &json!("toy")));
    let mut chain = open_chain(&[toy.device.clone(), toy.device.clone()], &toy.blobs, RATE as u32, &no_racks).unwrap();
    run_chain(&job("here", &[&toy.device, &toy.device]), &mut chain).unwrap();
    assert!(std::fs::read(folder.join("b.npy")).unwrap() == std::fs::read(folder.join("here.npy")).unwrap());

    crew.stop(); // nobody wants any more of it: so nothing starts that somebody would have to wait for
    let why = crew.run("d", &job("d", &[&toy.device])).err().unwrap();
    assert!(why.0.contains("told to stop"), "{}", why.0);
}

/// The toy as a file of this name, so that the processes that hold it can be told from those of the other tests.
fn alone(toy: &Toy, name: &str) -> Value {
    let (mine, mut device) = (toy.blobs.join(name), toy.device.clone());
    std::fs::copy(toy.device["path"].as_str().unwrap(), &mine).unwrap();
    device["path"] = mine.to_str().unwrap().into();
    device
}

/// How many processes have this file open, beside this one.
fn holding(name: &str) -> usize {
    let maps = std::fs::read_dir("/proc").unwrap().flatten().map(|row| row.path().join("maps"));
    let me = Path::new("/proc").join(std::process::id().to_string()).join("maps");
    maps.filter(|file| *file != me && std::fs::read_to_string(file).is_ok_and(|text| text.contains(name))).count()
}

/// Each mark is a process. After any edits and listens there is one for the plug-in and one for each mark that it knows of.
#[test]
fn no_mark_is_forgotten_however_often_the_song_is_edited() {
    let toy = device(false, 0.4, 0.0, 2000);
    let fx = KeptPlugin::new(&alone(&toy, "marks.so"), &toy.blobs, RATE as u32, 3, None).unwrap();
    let sound = song();
    let mut x = 1u64;
    let mut dice = |n: usize| {
        x = x.wrapping_mul(6_364_136_223_846_793_005).wrapping_add(1_442_695_040_888_963_407);
        (x >> 33) as usize % n
    };
    for _ in 0..12 {
        let mut edited = sound.clone();
        let from = dice(SONG_S - 4);
        times(&mut edited, from, from + 1 + dice(3), [0.0, 0.5, 0.8][dice(3)]);
        if dice(2) == 0 {
            let begin = dice(30);
            let one = Listening::new(fx.clone(), stretch(begin)).unwrap();
            one.over.store((begin + 3) * RATE, Relaxed);
            one.settles.store(dice(2) == 0, Relaxed);
            heard(&one, &edited, begin, (begin + 2) * RATE);
            heard(&one, &edited, begin, (begin + 4 + dice(5)) * RATE);
            let _ = one.accept(); // it may not have settled
        }
        play(&fx, Some(&edited), &[], Way::default());
        all_there(1 + fx.thin(usize::MAX).unwrap());
    }
    // It lets go of as many as it is told to, and goes on from what it has left.
    for most in [3, 1, 0] {
        assert_eq!(fx.keep(most).unwrap(), most);
        all_there(1 + most);
        let mut edited = sound.clone();
        times(&mut edited, 30, 31, 0.5 / (1 + most) as f32);
        let made = play(&fx, Some(&edited), &[], Way::default());
        assert!(close(piece(&toy.fresh(Value::Null, 0, Some(&edited), &[])), piece(&made)));
    }
}

/// So many processes are there, once those that ended are gone.
fn all_there(right: usize) {
    let began = std::time::Instant::now();
    while holding("marks.so") != right {
        assert!(began.elapsed() < Duration::from_secs(3), "{} processes, and {right} are known", holding("marks.so"));
        std::thread::sleep(Duration::from_millis(5));
    }
}

#[test]
fn nothing_is_left_when_it_is_closed() {
    let toy = device(false, 0.1, 0.0, 1000);
    let fx = KeptPlugin::new(&alone(&toy, "mine.so"), &toy.blobs, RATE as u32, 2, None).unwrap();
    play(&fx, Some(&song()), &[], Way::default());
    drop(fx);
    std::thread::sleep(Duration::from_millis(50));
    assert_eq!(holding("mine.so"), 0);
}

#[test]
fn one_that_is_stopped_ends_whatever_it_is_doing() {
    let toy = device(false, 0.2, 0.0, 1500);
    let sound = song();
    // At once, while it is loaded, while it is opened anew after its first render, and at rest.
    for wait_ms in [0, 5, 40, 300, 700, 900, 1300] {
        let fx = toy.keep();
        let plays = {
            let (fx, sound) = (fx.clone(), sound.clone());
            std::thread::spawn(move || {
                let _ = fx.run(Some(&sound), &Play::new(SONG_S * RATE, 120.0, 0.0, &[]), Way::default());
            })
        };
        std::thread::sleep(Duration::from_millis(wait_ms));
        fx.stop();
        let began = std::time::Instant::now();
        while fx.lives() {
            assert!(began.elapsed() < Duration::from_secs(3), "still there, stopped after {wait_ms} ms");
            std::thread::sleep(Duration::from_millis(1));
        }
        plays.join().unwrap();
    }
}
