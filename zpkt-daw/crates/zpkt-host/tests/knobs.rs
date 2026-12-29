//! The knobs of plug-ins, read from the toys of the Python tests: a VST2 (`tests/daw/toy_vst2.c`) and a VST3 in two halves
//! (`tests/daw/toy_vst3.c`).
#![cfg(target_os = "linux")]

use std::path::{Path, PathBuf};
use std::process::Command;

use serde_json::{Value, json};
use zpkt_base::scale::Scale;
use zpkt_host::knobs::{ask, ask_way, known_as};

fn folder() -> PathBuf {
    zpkt_host::use_program(env!("CARGO_BIN_EXE_zpkt-seat").into(), Vec::new());
    PathBuf::from(env!("CARGO_TARGET_TMPDIR"))
}

fn built(source: &str, to: &Path) -> String {
    built_with(source, to, "-DAS_IT_IS")
}

fn built_with(source: &str, to: &Path, flag: &str) -> String {
    let source = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../tests/daw").join(source);
    std::fs::create_dir_all(to.parent().unwrap()).unwrap();
    let made = Command::new("cc").args(["-O2", "-shared", "-fPIC", flag, "-o"]).arg(to).arg(source).arg("-lm").status();
    assert!(made.unwrap().success());
    to.to_str().unwrap().to_owned()
}

/// What each knob shows, and the ends of its way.
fn told(found: &Value) -> Vec<String> {
    let one = |row: &Value| {
        let scale = Scale::from_json(&row["scale"]);
        let group = row["group"].as_str().unwrap_or_default();
        format!("{} {group}/{}: {}, {}", row["param"], row["name"].as_str().unwrap(), row["shows"], scale.range())
    };
    found["knobs"].as_array().unwrap().iter().map(one).collect()
}

#[test]
fn a_vst2_says_its_knobs_where_the_state_has_them() {
    let folder = folder().join("knobs-2");
    let path = built("toy_vst2.c", &folder.join("toy.so"));
    let mut state = vec![0u8; 28];
    for value in [0.25f32, 0.0, 0.5, 0.0, 1.0, 0.0, 0.0] {
        state.extend(value.to_le_bytes());
    }
    std::fs::write(folder.join("state"), state).unwrap();
    let device = json!({"kind": "vst2", "name": "toy", "path": path, "state": "state"});
    let found = ask(&device, &folder, 44100, true).unwrap();
    let right = [
        "0 /Feedback: \"25.0 %\", 0.0 % to 100 %",
        "1 /Motion: \"0.0 %\", 0.0 % to 100 %",
        "2 /Delay: \"50000 smp\", 1 smp to 100000 smp",
        "3 /Alone: \"Off\", Off, On",
        "4 /Sleeps: \"On\", Off, On",
    ];
    assert_eq!(told(&found)[..5], right);
    assert_eq!(found["agrees"], json!({"right": 35, "of": 35, "wrong": []}));
    let mut other = device.clone();
    other["state"] = "other".into();
    assert_ne!(known_as(&device), known_as(&other));
    assert!(ask(&other, &folder, 44100, false).unwrap_err().0.contains("its saved state other"));
}

#[test]
fn a_vst3_says_them_once_its_halves_have_met() {
    let folder = folder().join("knobs-3");
    let bundle = folder.join("toy3.vst3");
    built("toy_vst3.c", &bundle.join(format!("Contents/{}-linux/toy3.so", std::env::consts::ARCH)));
    let state: Vec<u8> = [0.5f64, 0.5, 0.5, 0.0, 1.0].iter().flat_map(|value| value.to_le_bytes()).collect();
    std::fs::write(folder.join("state"), state).unwrap();
    let device = json!({"kind": "vst3", "name": "toy3", "path": bundle, "state": "state"});
    let found = ask(&device, &folder, 44100, true).unwrap();
    let right = [
        "100 /Drive: \"50 %\", 0 % to 100 %",
        "101 /Cutoff: \"632 Hz\", 20 Hz to 20.0 kHz",
        "102 /Type: \"Soft\", Off, Soft, Hard",
        "103 Late/Tone: \"0\", 0 to 100",
        "104 Late/Size: \"100\", 0 to 100",
    ];
    assert_eq!(told(&found), right);
    assert_eq!((&found["less"], &found["agrees"]["right"]), (&json!(2), &json!(25)));
}

#[test]
fn a_knob_that_is_told_is_checked_against_a_state_that_has_it() {
    let folder = folder().join("knobs-way");
    let toy = |name: &str, flag: &str| {
        let bundle = folder.join(name);
        built_with("toy_vst3.c", &bundle.join(format!("Contents/{}-linux/toy3.so", std::env::consts::ARCH)), flag);
        bundle
    };
    let (plain, forgets) = (toy("plain/toy3.vst3", "-DAS_IT_IS"), toy("forgets/toy3.vst3", "-DFORGETS"));
    let state: Vec<u8> = [0.5f64, 1.0, 0.0, 0.0, 0.0].iter().flat_map(|value| value.to_le_bytes()).collect();
    std::fs::write(folder.join("state"), state).unwrap();
    let way = |bundle: &Path, param: i64, at: f64| {
        let knobs = json!([{"param": param, "value": at}]);
        let device = json!({"kind": "vst3", "name": "toy3", "path": bundle, "state": "state", "knobs": knobs});
        let said = ask_way(&device, &folder, 44100).unwrap();
        let heard = said["heard"].as_bool().unwrap();
        assert_eq!(heard, said["turned_db"].as_f64().unwrap() > -40.0, "{said}");
        (said["by_state"].as_bool().unwrap(), heard)
    };
    assert_eq!(way(&plain, 100, 0.9), (false, true)); // Drive is heard at once
    assert_eq!(way(&plain, 103, 0.9), (true, true)); // Tone, only out of a state
    assert_eq!(way(&plain, 102, 0.1), (false, false)); // Type is still off: that says nothing of how it is taken
    assert_eq!(way(&forgets, 100, 0.9), (false, true)); // its state would take the turn back
}

#[test]
fn a_plug_in_that_cannot_be_opened_is_told() {
    let folder = folder();
    let said = |device: Value| ask(&device, &folder, 44100, false).unwrap_err().0;
    assert!(
        said(json!({"kind": "vst3", "name": "gone", "path": "/gone.vst3"})).starts_with("gone: its knobs could not")
    );
    assert!(said(json!({"kind": "au", "name": "unit", "path": "/x"})).contains("is an au device"));
}
