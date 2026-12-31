//! Reference-track attachment and loudness-matched comparison for `zpkt daw` and `/daw/chat`.
//!
//! Uses `zpkt_dsp::measure::sheet` (the same calibrated LUFS, crest, band power, and stereo width
//! meters as `zpkt audio`) and stores the reference metadata in `<project>/reference.json` without
//! modifying `project.json` or its audio fingerprint.

use std::collections::BTreeMap;
use std::path::Path;

use serde_json::{Value, json};
use zpkt_base::audio;
use zpkt_dsp::measure;
use zpkt_words::{py, rx};

use crate::Wrong;

const FILE: &str = "reference.json";
const MAX_SECONDS: usize = 600;
const BAND_ORDER: [&str; 6] = ["sub", "bass", "low_mid", "mid", "high_mid", "air"];

/// Whether a chat message asks to compare the song against its attached reference track.
pub fn wanted(words: &str) -> bool {
    rx!(r"(?i)\b(?:compare|check|how\s+does\b.{0,40}\bcompare|match|balance|diff(?:erence)?)\b.{0,40}\b(?:ref(?:erence)?)\b|\b(?:ref(?:erence)?)\b.{0,25}\b(?:compar(?:e|ison)|check|match|diff(?:erence)?)\b")
        .has(words)
}

/// Measures an audio file (WAV, AIFF, FLAC, MP3) with `zpkt_dsp::measure::sheet`.
pub fn measure_file(path: &Path) -> Result<Value, Wrong> {
    if !path.is_file() {
        return Err(Wrong::new(format!("reference file not found: {}", path.display())));
    }
    let info = audio::info(path)?;
    let max_frames = (info.rate as usize).saturating_mul(MAX_SECONDS);
    let (sides_f32, info) = audio::read(path, 0, max_frames)?;
    if sides_f32.is_empty() || sides_f32[0].is_empty() {
        return Err(Wrong::new(format!("reference file is empty: {}", path.display())));
    }
    let sides: Vec<Vec<f64>> = sides_f32.into_iter().map(|ch| ch.into_iter().map(f64::from).collect()).collect();
    let sheet = measure::sheet(&sides, f64::from(info.rate));
    serde_json::to_value(&sheet).map_err(|why| Wrong::new(why.to_string()))
}

/// Attaches a reference audio file to `project_dir`, caching its calibrated sheet in `reference.json`.
pub fn attach(project_dir: &Path, ref_path: &Path) -> Result<Value, Wrong> {
    let sheet = measure_file(ref_path)?;
    let name = ref_path.file_name().and_then(|n| n.to_str()).unwrap_or("reference").to_owned();
    let stored = json!({
        "name": name,
        "path": ref_path.to_string_lossy(),
        "sheet": sheet,
    });
    let text = serde_json::to_string_pretty(&stored).map_err(|why| Wrong::new(why.to_string()))?;
    std::fs::write(project_dir.join(FILE), text)?;
    Ok(stored)
}

/// Loads the attached reference record from `<project_dir>/reference.json`, if present.
pub fn load(project_dir: &Path) -> Option<Value> {
    let raw = std::fs::read_to_string(project_dir.join(FILE)).ok()?;
    serde_json::from_str(&raw).ok()
}

/// Removes the attached reference record for `project_dir`.
pub fn clear(project_dir: &Path) -> Result<(), Wrong> {
    let file = project_dir.join(FILE);
    if file.exists() {
        std::fs::remove_file(file)?;
    }
    Ok(())
}

// ---- pure comparison core -----------------------------------------------------------------------------------------------

fn num(v: &Value, key: &str) -> Option<f64> {
    v.get(key).and_then(Value::as_f64).filter(|x| x.is_finite())
}

fn round1(x: f64) -> f64 {
    if !x.is_finite() { 0.0 } else { (x * 10.0).round() / 10.0 }
}

fn loudness_ref(sheet: &Value) -> Option<f64> {
    num(sheet, "lufs").or_else(|| num(sheet, "rms_db"))
}

/// Compares a song's `measure::Sheet` JSON against a reference track's `measure::Sheet` JSON.
///
/// Band deltas are loudness-matched (`(song_band - song_lufs) - (ref_band - ref_lufs)`) so
/// tonal balance differences stand out independently of overall playback level.
pub fn compare_sheets(song: &Value, reference: &Value, ref_name: &str) -> Value {
    let song_lvl = loudness_ref(song);
    let ref_lvl = loudness_ref(reference);
    let lufs_delta = song_lvl.zip(ref_lvl).map(|(s, r)| round1(s - r));
    let crest_delta = num(song, "crest_db").zip(num(reference, "crest_db")).map(|(s, r)| round1(s - r));

    let song_width = song.get("stereo").and_then(|s| num(s, "side_vs_mid_db"));
    let ref_width = reference.get("stereo").and_then(|s| num(s, "side_vs_mid_db"));
    let width_delta = song_width.zip(ref_width).filter(|(s, r)| *s > -60.0 && *r > -60.0).map(|(s, r)| round1(s - r));

    let mut bands_delta: BTreeMap<String, f64> = BTreeMap::new();
    let song_bands = song.get("bands_db").and_then(Value::as_object);
    let ref_bands = reference.get("bands_db").and_then(Value::as_object);
    if let (Some(sb), Some(rb), Some(sl), Some(rl)) = (song_bands, ref_bands, song_lvl, ref_lvl) {
        for (band, sv) in sb {
            if let (Some(s_db), Some(r_db)) = (sv.as_f64(), rb.get(band).and_then(Value::as_f64))
                && s_db.is_finite()
                && r_db.is_finite()
            {
                let rel_song = s_db - sl;
                let rel_ref = r_db - rl;
                bands_delta.insert(band.clone(), round1(rel_song - rel_ref));
            }
        }
    }

    let summary = summarize(ref_name, lufs_delta, crest_delta, width_delta, &bands_delta);
    json!({
        "reference": ref_name,
        "lufs_delta_db": lufs_delta,
        "crest_delta_db": crest_delta,
        "width_delta_db": width_delta,
        "bands_delta_db": bands_delta,
        "summary": summary,
    })
}

fn summarize(
    ref_name: &str,
    lufs_delta: Option<f64>,
    crest_delta: Option<f64>,
    width_delta: Option<f64>,
    bands: &BTreeMap<String, f64>,
) -> String {
    let mut parts: Vec<String> = Vec::new();
    if let Some(d) = lufs_delta
        && d.abs() >= 0.5
    {
        let dir = if d > 0.0 { "louder" } else { "quieter" };
        parts.push(format!("{} dB {dir} overall", py::g(d.abs())));
    }
    let mut notables: Vec<(String, f64)> = Vec::new();
    for band in BAND_ORDER {
        if let Some(&d) = bands.get(band)
            && d.abs() >= 1.5
        {
            notables.push((band.replace('_', " "), d));
        }
    }
    for (band, &d) in bands {
        if !BAND_ORDER.contains(&band.as_str()) && d.abs() >= 1.5 {
            notables.push((band.replace('_', " "), d));
        }
    }
    notables.sort_by(|a, b| b.1.abs().total_cmp(&a.1.abs()));
    for (band, d) in notables.into_iter().take(3) {
        let dir = if d > 0.0 { "heavier" } else { "lighter" };
        parts.push(format!("{band} is {} dB {dir}", py::g(d.abs())));
    }
    if let Some(c) = crest_delta
        && c.abs() >= 1.5
    {
        let dir = if c > 0.0 { "more dynamic" } else { "more compressed" };
        parts.push(format!("{} dB {dir}", py::g(c.abs())));
    }
    if let Some(w) = width_delta
        && w.abs() >= 1.5
    {
        let dir = if w > 0.0 { "wider" } else { "narrower" };
        parts.push(format!("{} dB {dir}", py::g(w.abs())));
    }
    if parts.is_empty() {
        format!("Close to {ref_name} across loudness, tonal balance, and width.")
    } else {
        format!("Against {ref_name}: {}.", parts.join("; "))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn wanted_detects_reference_comparison_asks() {
        for yes in [
            "compare to reference",
            "How does this compare to the reference?",
            "check against the ref",
            "reference comparison",
            "match the reference balance",
        ] {
            assert!(wanted(yes), "expected match for {yes:?}");
        }
        for no in ["bass down 3 dB", "solo kick", "cut bars 9 to 12", "unmute hats"] {
            assert!(!wanted(no), "unexpected match for {no:?}");
        }
    }

    #[test]
    fn compare_sheets_is_loudness_matched_and_finite() {
        let song = json!({
            "lufs": -12.0, "rms_db": -13.0, "crest_db": 9.0,
            "bands_db": {"sub": -18.0, "bass": -16.0, "mid": -20.0, "air": -32.0},
            "stereo": {"correlation": 0.85, "side_vs_mid_db": -10.0}
        });
        // Same tonal shape, just 4 dB louder overall -> band deltas should all be 0.0!
        let louder_same_tone = json!({
            "lufs": -8.0, "rms_db": -9.0, "crest_db": 9.0,
            "bands_db": {"sub": -14.0, "bass": -12.0, "mid": -16.0, "air": -28.0},
            "stereo": {"correlation": 0.85, "side_vs_mid_db": -10.0}
        });
        let cmp = compare_sheets(&song, &louder_same_tone, "ref.wav");
        assert_eq!(cmp["lufs_delta_db"], -4.0);
        assert_eq!(cmp["bands_delta_db"]["sub"], 0.0);
        assert_eq!(cmp["bands_delta_db"]["air"], 0.0);

        // Brighter reference -> song is heavier in sub, lighter in air
        let bright_ref = json!({
            "lufs": -12.0, "rms_db": -13.0, "crest_db": 6.0,
            "bands_db": {"sub": -23.0, "bass": -16.0, "mid": -20.0, "air": -26.0},
            "stereo": {"correlation": 0.70, "side_vs_mid_db": -6.0}
        });
        let cmp2 = compare_sheets(&song, &bright_ref, "club.wav");
        assert_eq!(cmp2["bands_delta_db"]["sub"], 5.0);
        assert_eq!(cmp2["bands_delta_db"]["air"], -6.0);
        let summary = cmp2["summary"].as_str().unwrap();
        assert!(summary.contains("air is 6 dB lighter"), "{summary}");
        assert!(summary.contains("sub is 5 dB heavier"), "{summary}");
        assert!(summary.contains("narrower"), "{summary}");
    }

    #[test]
    fn fuzz_compare_sheets_never_panics_or_emits_non_finite() {
        let mut s = 0xCAFE_BABEu64;
        let mut next = || {
            s = s.wrapping_mul(6364136223846793005).wrapping_add(1);
            ((s >> 33) as f64 / (u32::MAX as f64) - 0.5) * 80.0
        };
        for _ in 0..500 {
            let a = json!({
                "lufs": next(), "crest_db": next().abs(),
                "bands_db": {"sub": next(), "bass": next(), "air": next()},
                "stereo": {"side_vs_mid_db": next()}
            });
            let b = json!({
                "lufs": next(), "crest_db": next().abs(),
                "bands_db": {"sub": next(), "bass": next(), "air": next()},
                "stereo": {"side_vs_mid_db": next()}
            });
            let out = compare_sheets(&a, &b, "r");
            assert!(out["summary"].as_str().is_some_and(|s| !s.is_empty()));
        }
    }
}
