//! Pure-Rust end-to-end CLI tests for `zpkt daw` (zero pytest).
//!
//! Exercises the compiled `zpkt` binary directly against temporary scratch folders:
//! project creation, edits, saves/versions, audio rendering, time deletion, and rig isolation.

use std::path::{Path, PathBuf};
use std::process::Command;

use serde_json::{Value, json};
use zpkt_base::audio;
use zpkt_render::pool::Scratch;

const RATE: u32 = 44100;

struct CliEnv {
    scratch: Scratch,
    rig: PathBuf,
    data: PathBuf,
    sets: PathBuf,
}

impl CliEnv {
    fn new(tag: &str) -> Self {
        let scratch = Scratch::new(tag).expect("scratch dir");
        let data = scratch.0.join("data");
        let sets = scratch.0.join("sets");
        let rig = scratch.0.join("rig.toml");
        std::fs::create_dir_all(&data).expect("data dir");
        std::fs::create_dir_all(&sets).expect("sets dir");
        std::fs::write(
            &rig,
            format!("data_dir = \"{}\"\nprojects_dir = \"{}\"\ndaw_chat = false\n", data.display(), sets.display()),
        )
        .expect("write rig.toml");
        Self { scratch, rig, data, sets }
    }

    fn run(&self, args: &[&str]) -> (i32, String, String) {
        let out = Command::new(env!("CARGO_BIN_EXE_zpkt"))
            .args(args)
            .env("ZPKT_RIG_CONFIG", &self.rig)
            .env("ZPKT_DATA_DIR", &self.data)
            .env("ZPKT_SETS_DIR", &self.sets)
            .env("ZPKT_PROJECTS_DIR", &self.sets)
            .env("ZPKT_DAW_KEEP", "off")
            .env("ZPKT_DAW_RUST", "on")
            .env("ZPKT_PYTHON", "off")
            .output()
            .expect("spawn zpkt");
        (
            out.status.code().unwrap_or(-1),
            String::from_utf8_lossy(&out.stdout).into_owned(),
            String::from_utf8_lossy(&out.stderr).into_owned(),
        )
    }

    fn ok(&self, args: &[&str]) -> String {
        let (code, out, err) = self.run(args);
        assert_eq!(code, 0, "zpkt {args:?} failed ({code}):\nstdout: {out}\nstderr: {err}");
        out
    }
}

fn write_tone_wav(path: &Path, freq: f32, seconds: f32) {
    let frames = (seconds * RATE as f32) as usize;
    let mut samples = vec![0f32; frames];
    for (i, s) in samples.iter_mut().enumerate() {
        let t = i as f32 / RATE as f32;
        *s = 0.35 * (2.0 * std::f32::consts::PI * freq * t).sin();
    }
    audio::write_wav(path, &[&samples, &samples], RATE).expect("write wav");
}

#[test]
fn new_song_validation_edits_and_versions_end_to_end() {
    let env = CliEnv::new("daw_lifecycle_new");
    let song_dir = env.sets.join("night");

    // Validation errors
    let (code, out, err) = env.run(&["daw", "new", "night", "--tempo", "5"]);
    assert_ne!(code, 0);
    assert!((out + &err).contains("20 to 999"));

    let (code, out, err) = env.run(&["daw", "new", "night", "--tempo", "128", "--bars", "0"]);
    assert_ne!(code, 0);
    assert!((out + &err).contains("1 to 2000 bars"));

    // Create song
    let created = env.ok(&["daw", "new", "night", "--tempo", "128", "--bars", "8", "--to", song_dir.to_str().unwrap()]);
    assert!(created.contains("128 BPM, 8 bars"));

    // Duplicate refused
    let (code, out, err) = env.run(&["daw", "new", "Night", "--tempo", "120"]);
    assert_ne!(code, 0);
    assert!((out + &err).contains("already"));

    // List, add tracks, save version, modify bars, check versions
    let listed = env.ok(&["daw", "list"]);
    assert!(listed.contains("night"));

    env.ok(&["daw", "set", "night", "+track Kick audio", "+track Bass midi", "bars=16"]);
    let saved = env.ok(&["daw", "save", "night", "initial-16"]);
    assert!(saved.contains("saved as version 1"));

    let proj: Value = serde_json::from_str(&std::fs::read_to_string(song_dir.join("project.json")).unwrap()).unwrap();
    assert_eq!(proj["tempo"], 128.0);
    let names: Vec<&str> = proj["tracks"].as_array().unwrap().iter().filter_map(|t| t["name"].as_str()).collect();
    assert!(names.contains(&"Kick") && names.contains(&"Bass") && names.contains(&"Main"));

    // Render empty song -> silent wav of exact 16-bar duration (30.0s @ 128 BPM)
    let rendered: Value = serde_json::from_str(&env.ok(&["daw", "render", "night", "--json"])).unwrap();
    let wav_path = PathBuf::from(rendered["files"]["Main"]["file"].as_str().expect("Main file"));
    let (sides, info) = audio::read(&wav_path, 0, usize::MAX).expect("read rendered wav");
    let dur_s = sides[0].len() as f64 / info.rate as f64;
    assert!((dur_s - 30.0).abs() < 0.02, "expected 30.0s for 16 bars @ 128 BPM, got {dur_s}");
    assert!(sides[0].iter().all(|&x| x == 0.0));
}

#[test]
fn delete_time_and_keep_only_preserve_exact_audio_slice() {
    let env = CliEnv::new("daw_lifecycle_time");
    let song_dir = env.sets.join("slice");
    env.ok(&["daw", "new", "slice", "--tempo", "120", "--bars", "8", "--to", song_dir.to_str().unwrap()]);
    env.ok(&["daw", "set", "slice", "+track Tone audio"]);

    // 4-bar wav (8.0s @ 120 BPM) placed on bars 1-4 (220 Hz) and bars 5-8 (440 Hz)
    let low_wav = env.scratch.0.join("low.wav");
    let high_wav = env.scratch.0.join("high.wav");
    write_tone_wav(&low_wav, 220.0, 8.0);
    write_tone_wav(&high_wav, 440.0, 8.0);

    let proj_path = song_dir.join("project.json");
    let mut proj: Value = serde_json::from_str(&std::fs::read_to_string(&proj_path).unwrap()).unwrap();
    let clip = |name: &str, file: &Path, start: f64, end: f64| {
        json!({
            "kind": "audio", "name": name, "file": file.to_string_lossy(),
            "start": start, "end": end, "warped": false, "mode": 0,
            "from_s": 0.0, "to_s": 8.0, "gain": 1.0, "pitch": 0.0,
            "fade_in": 0.0, "fade_out": 0.0, "edge_in": false, "edge_out": false,
            "fades": false, "loop": false, "rel": 0.0, "bpm": null, "at_s": 0.0,
            "free": false, "stretchable": false, "plain": true,
        })
    };
    for trk in proj["tracks"].as_array_mut().unwrap() {
        if trk["name"] == "Tone" {
            trk["clips"] = json!([clip("low", &low_wav, 0.0, 16.0), clip("high", &high_wav, 16.0, 32.0)]);
        }
    }
    std::fs::write(&proj_path, serde_json::to_string_pretty(&proj).unwrap()).unwrap();

    // Render bars 5-8 (beats 16..32) before cutting
    let before_json: Value =
        serde_json::from_str(&env.ok(&["daw", "render", "slice", "--start", "16", "--end", "32", "--json"])).unwrap();
    let (before_sides, _) =
        audio::read(Path::new(before_json["files"]["Main"]["file"].as_str().unwrap()), 0, usize::MAX).unwrap();

    // Keep only bars 5-8 (beats 16..32) via -time but
    env.ok(&["daw", "set", "slice", "--", "-time but 16 32"]);
    let after_json: Value = serde_json::from_str(&env.ok(&["daw", "render", "slice", "--json"])).unwrap();
    let (after_sides, _) =
        audio::read(Path::new(after_json["files"]["Main"]["file"].as_str().unwrap()), 0, usize::MAX).unwrap();

    assert_eq!(before_sides[0].len(), after_sides[0].len());
    let max_diff = before_sides[0].iter().zip(&after_sides[0]).map(|(a, b)| (a - b).abs()).fold(0.0f32, f32::max);
    assert!(max_diff < 1e-4, "expected identical audio after -time but 16 32, max_diff={max_diff}");
}
