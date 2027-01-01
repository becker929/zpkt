//! Pure-Rust DSP, audio measurement, version restore, and DAW/Live boundary tests (zero pytest).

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

    fn ok(&self, args: &[&str]) -> String {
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
        let code = out.status.code().unwrap_or(-1);
        let stdout = String::from_utf8_lossy(&out.stdout).into_owned();
        let stderr = String::from_utf8_lossy(&out.stderr).into_owned();
        assert_eq!(code, 0, "zpkt {args:?} failed ({code}):\nstdout: {stdout}\nstderr: {stderr}");
        stdout
    }
}

fn write_stereo_tone(path: &Path, freq: f32, amp: f32, seconds: f32) {
    let frames = (seconds * RATE as f32) as usize;
    let mut samples = vec![0f32; frames];
    for (i, s) in samples.iter_mut().enumerate() {
        let t = i as f32 / RATE as f32;
        *s = amp * (2.0 * std::f32::consts::PI * freq * t).sin();
    }
    audio::write_wav(path, &[&samples, &samples], RATE).expect("write wav");
}

fn render_main(env: &CliEnv, song: &str) -> (Vec<Vec<f32>>, u32) {
    let rendered: Value = serde_json::from_str(&env.ok(&["daw", "render", song, "--json"])).unwrap();
    let wav_path = PathBuf::from(rendered["files"]["Main"]["file"].as_str().expect("Main file"));
    let (sides, info) = audio::read(&wav_path, 0, usize::MAX).expect("read rendered wav");
    (sides, info.rate)
}

fn rms_db(samples: &[f32]) -> f64 {
    if samples.is_empty() {
        return -120.0;
    }
    let ms = samples.iter().map(|&x| (x as f64) * (x as f64)).sum::<f64>() / samples.len() as f64;
    if ms <= 1e-12 { -120.0 } else { 10.0 * ms.log10() }
}

#[test]
fn dsp_level_mute_pan_and_version_restore_verified_in_audio() {
    let env = CliEnv::new("daw_dsp_verify");
    let song_dir = env.sets.join("mix");
    env.ok(&["daw", "new", "mix", "--tempo", "120", "--bars", "4", "--to", song_dir.to_str().unwrap()]);
    env.ok(&["daw", "set", "mix", "+track Tone audio"]);

    let tone_wav = env.scratch.0.join("tone.wav");
    write_stereo_tone(&tone_wav, 220.0, 0.4, 8.0);

    let proj_path = song_dir.join("project.json");
    let mut proj: Value = serde_json::from_str(&std::fs::read_to_string(&proj_path).unwrap()).unwrap();
    for trk in proj["tracks"].as_array_mut().unwrap() {
        if trk["name"] == "Tone" {
            trk["clips"] = json!([{
                "kind": "audio", "name": "Tone", "file": tone_wav.to_string_lossy(),
                "start": 0.0, "end": 16.0, "warped": false, "mode": 0,
                "from_s": 0.0, "to_s": 8.0, "gain": 1.0, "pitch": 0.0,
                "fade_in": 0.0, "fade_out": 0.0, "edge_in": false, "edge_out": false,
                "fades": false, "loop": false, "rel": 0.0, "bpm": null, "at_s": 0.0,
                "free": false, "stretchable": false, "plain": true,
            }]);
        }
    }
    std::fs::write(&proj_path, serde_json::to_string_pretty(&proj).unwrap()).unwrap();

    // Save baseline version 1
    env.ok(&["daw", "save", "mix", "baseline"]);
    let (base_sides, _rate) = render_main(&env, "mix");
    let base_db = rms_db(&base_sides[0]);
    assert!(base_db > -25.0 && base_db < 0.0, "unexpected base_db={base_db}");

    // 1. Gain -6 dB drops RMS by ~6 dB
    env.ok(&["daw", "set", "mix", "Tone.volume=-6dB"]);
    let (quiet_sides, _) = render_main(&env, "mix");
    let quiet_db = rms_db(&quiet_sides[0]);
    let drop = base_db - quiet_db;
    assert!((drop - 6.0).abs() < 0.3, "expected ~6 dB drop, got {drop:.2} dB");

    // 2. Mute produces exact digital silence
    env.ok(&["daw", "set", "mix", "Tone.on=off"]);
    let (muted_sides, _) = render_main(&env, "mix");
    assert!(muted_sides[0].iter().all(|&x| x == 0.0), "muted track should be silent");

    // 3. Unmute + hard left pan pushes energy cleanly into L over R
    env.ok(&["daw", "set", "mix", "Tone.on=on", "Tone.pan=-1"]);
    let (panned_sides, _) = render_main(&env, "mix");
    let left_db = rms_db(&panned_sides[0]);
    let right_db = rms_db(&panned_sides[1]);
    assert!(left_db - right_db > 20.0, "expected hard-left pan, L={left_db:.1} dB R={right_db:.1} dB");

    // 4. Version restore (`daw open mix 1`) restores baseline loudness exactly
    env.ok(&["daw", "open", "mix", "1"]);
    let (restored_sides, _) = render_main(&env, "mix");
    let restored_db = rms_db(&restored_sides[0]);
    assert!(
        (restored_db - base_db).abs() < 0.05,
        "version restore mismatch: base={base_db:.2} restored={restored_db:.2}"
    );
}

#[test]
fn daw_workspace_never_imports_ableton_live() {
    let manifest_dir = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
    let crates_dir = manifest_dir.parent().expect("crates dir");
    for entry in std::fs::read_dir(crates_dir).expect("read crates dir").flatten() {
        let src = entry.path().join("src");
        if !src.is_dir() {
            continue;
        }
        let mut stack = vec![src];
        while let Some(dir) = stack.pop() {
            for item in std::fs::read_dir(&dir).expect("read src").flatten() {
                let p = item.path();
                if p.is_dir() {
                    stack.push(p);
                } else if p.extension().and_then(|e| e.to_str()) == Some("rs") {
                    let text = std::fs::read_to_string(&p).unwrap_or_default();
                    assert!(
                        !text.contains("AbletonOSC") && !text.contains("Ableton Live.app") && !text.contains("9877"),
                        "Rust DAW crate file {} must not connect to or launch Ableton Live",
                        p.display()
                    );
                }
            }
        }
    }
}
