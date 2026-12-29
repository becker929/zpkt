//! `hits`: what a track plays, on made-up sounds whose answer is known.

use std::f64::consts::PI;

use zpkt_dsp::hits::plays;

const RATE: f64 = 44100.0;

/// Four bars with this sound (its seconds since the hit) at these sixteenths of each.
fn four_bars(bpm: f64, steps: &[usize], sound: impl Fn(f64) -> f64) -> (Vec<Vec<f64>>, f64) {
    let bar = 240.0 / bpm;
    let mut out = vec![0.0; (4.0 * bar * RATE) as usize];
    for hit in (0..4).flat_map(|n| steps.iter().map(move |step| (n as f64 + *step as f64 / 16.0) * bar)) {
        for (n, sample) in out.iter_mut().enumerate().skip((hit * RATE) as usize).take((0.4 * RATE) as usize) {
            *sample += sound(n as f64 / RATE - hit);
        }
    }
    (vec![out], bar)
}

fn kick(t: f64) -> f64 {
    let hz = 50.0 + 150.0 * (-t * 40.0).exp();
    0.8 * (2.0 * PI * hz * t).sin() * (-t * 14.0).exp()
}

/// Noise that is the same each time: numbers without a pattern.
fn noise(t: f64) -> f64 {
    let x = ((t * RATE).round() * 12.9898).sin() * 43758.5453;
    2.0 * (x - x.floor()) - 1.0
}

fn hat(t: f64) -> f64 {
    0.2 * (noise(t) - noise(t - 1.0 / RATE)) * (-t * 60.0).exp()
}

fn told(bpm: f64, steps: &[usize], sound: impl Fn(f64) -> f64) -> (String, &'static str) {
    let (sides, bar) = four_bars(bpm, steps, sound);
    let found = plays(&sides, RATE, bar).expect("it is no silence");
    (found.beat(), found.kind)
}

#[test]
fn a_kick_on_every_beat() {
    for bpm in [90.0, 124.0, 140.0, 174.0] {
        assert_eq!(told(bpm, &[0, 4, 8, 12], kick), ("on every beat".into(), "kick"), "{bpm}");
    }
    assert_eq!(told(124.0, &[0, 4, 8, 12, 15], kick).0, "on every beat"); // with one more
    assert_eq!(told(124.0, &[0, 6, 8, 14], kick), ("4 hits a bar".into(), "kick")); // a broken beat
}

#[test]
fn hats_claps_and_bass() {
    assert_eq!(told(128.0, &[2, 6, 10, 14], hat), ("between the beats".into(), "hats"));
    assert_eq!(told(128.0, &[0, 2, 4, 6, 8, 10, 12, 14], hat), ("in eighths".into(), "hats"));
    assert_eq!(told(128.0, &(0..16).collect::<Vec<_>>(), hat), ("in sixteenths".into(), "hats"));
    let clap = |t: f64| 0.5 * (2.0 * PI * 1400.0 * t).sin() * (-t * 30.0).exp() + 0.1 * noise(t) * (-t * 40.0).exp();
    assert_eq!(told(128.0, &[4, 12], clap), ("on beats 2 and 4".into(), "clap or snare"));
    let bass = |t: f64| 0.5 * (2.0 * PI * 55.0 * t).sin() * (-t * 12.0).exp();
    assert_eq!(told(128.0, &[2, 6, 10, 14], bass), ("between the beats".into(), "bass"));
}

#[test]
fn a_long_sound_has_no_hits() {
    let n = (RATE * 8.0) as usize;
    let pad: Vec<f64> = (0..n).map(|n| 0.3 * (2.0 * PI * 330.0 * n as f64 / RATE).sin()).collect();
    let found = plays(&[pad.clone(), pad], RATE, 2.0).expect("it is no silence");
    assert_eq!((found.kind, found.steps.len()), ("long notes", 0));
    assert!(plays(&[vec![0.0; n]], RATE, 2.0).is_none());
}
