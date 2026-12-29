//! Plays a sound through the distortion and tells how long that took:
//!
//!     play settings.txt in.f32 out.f32 [how many times]
//!
//! A sound is 44.1 kHz in 32-bit numbers, all of its left side and then all of its right. The settings are lines of a
//! name and numbers; those after a `stage` are of that stage.

use std::time::Instant;
use std::{env, error, fs};

use zpkt_drive::curve::{Curve, Shape};
use zpkt_drive::filter::Filter;
use zpkt_drive::{Drive, Limit, Path, Settings, Stage};

const RATE: f64 = 44_100.0;
const BLOCK: usize = 512;

fn filter(words: &[&str]) -> Result<Filter, Box<dyn error::Error>> {
    let n = numbers(&words[1..])?;
    Ok(match (words[0], &n[..]) {
        ("low_cut", &[hz]) => Filter::LowCut(hz),
        ("high_cut", &[hz]) => Filter::HighCut(hz),
        ("low_cut_2", &[hz, q]) => Filter::LowCut2 { hz, q },
        ("high_cut_2", &[hz, q]) => Filter::HighCut2 { hz, q },
        ("low_shelf_2", &[low, hz]) => Filter::LowShelf2 { low, hz },
        ("shelf", &[low, high, hz]) => Filter::Shelf { low, high, hz },
        _ => return Err(format!("no such filter: {words:?}").into()),
    })
}

fn shape(words: &[&str]) -> Result<Shape, Box<dyn error::Error>> {
    let n = numbers(&words[1..])?;
    Ok(match (words[0], &n[..]) {
        ("straight", []) => Shape::Straight,
        ("sine", &[size, speed]) => Shape::Sine { size, speed },
        ("turn", &[gain, center, slope]) => Shape::Turn { gain, center, slope },
        ("wrap", &[size, speed]) => Shape::Wrap { size, speed },
        ("steps", &[size, growth, most, hold, turn]) => {
            Shape::Steps { size, growth, most, hold: hold as usize, turn: turn as usize }
        }
        ("coil", &[small, big, power]) => Shape::Coil { small, big, power },
        ("bend", points) => Shape::Bend(curve(points)?),
        ("mean", points) => Shape::Mean(curve(points)?),
        ("slow", [pull, points @ ..]) => Shape::Slow { pull: *pull, next: curve(points)? },
        _ => return Err(format!("no such shape: {}", words[0]).into()),
    })
}

/// Where its first point lies, then a value and a slope at 0, at each point above it, and at each below.
fn curve(numbers: &[f64]) -> Result<Curve, Box<dyn error::Error>> {
    let [first, y, slope, points @ ..] = numbers else { return Err("a curve has at least three numbers".into()) };
    let pairs: Vec<[f64; 2]> = points.as_chunks().0.to_vec();
    let (up, down) = pairs.split_at(pairs.len() / 2);
    Ok(Curve::through(*first, [*y, *slope], up, down))
}

fn numbers(words: &[&str]) -> Result<Vec<f64>, std::num::ParseFloatError> {
    words.iter().map(|word| word.parse()).collect()
}

fn settings(text: &str) -> Result<Settings, Box<dyn error::Error>> {
    let mut all = Settings::default();
    let gain = |db: f64| 10f64.powf(db / 20.0);
    for line in text.lines().filter(|line| !line.trim().is_empty()) {
        let words: Vec<&str> = line.split_whitespace().collect();
        let first = || numbers(&words[1..2]).map(|n| n[0]);
        match words[0] {
            "in_db" => all.gain_in = gain(first()?),
            "out_db" => all.gain_out = gain(first()?),
            "tilt" => all.tilt = first()?,
            "mix" => all.mix = first()?,
            "no_limit" => all.limit = None,
            "limit" => all.limit = Some(Limit { from: first()?, bend: numbers(&words[2..3])?[0] }),
            "beside" => all.path = Path::Beside,
            "row" => all.path = Path::Row,
            "bands" => all.path = Path::Bands(first()?),
            "stage" => all.stages.push(Stage { level: gain(first()?), ..Stage::default() }),
            word => {
                let stage = all.stages.last_mut().ok_or(format!("no stage yet for {word}"))?;
                match word {
                    "before" => stage.before.push(filter(&words[1..])?),
                    "after" if words[1] == "gain" => stage.level *= gain(numbers(&words[2..3])?[0]),
                    "after" => stage.after.push(filter(&words[1..])?),
                    "wait" => stage.wait = first()?.max(0.0),
                    "past" => stage.past = first()?,
                    "shape" => stage.shape = shape(&words[1..])?,
                    _ => return Err(format!("no such setting: {word}").into()),
                }
            }
        }
    }
    Ok(all)
}

fn main() -> Result<(), Box<dyn error::Error>> {
    let args: Vec<String> = env::args().skip(1).collect();
    let [with, from, to, ..] = &args[..] else { return Err("play settings.txt in.f32 out.f32 [times]".into()) };
    let settings = settings(&fs::read_to_string(with)?)?;
    let bytes = fs::read(from)?;
    let given: Vec<f32> = bytes.as_chunks().0.iter().map(|four| f32::from_le_bytes(*four)).collect();
    let frames = given.len() / 2;
    let mut quickest = f64::INFINITY;
    let mut sound = Vec::new();
    for _ in 0..args.get(3).map_or(Ok(1), |times| times.parse())? {
        sound.clone_from(&given);
        let mut drive = Drive::new(&settings, RATE);
        let (left, right) = sound.split_at_mut(frames);
        let began = Instant::now();
        for (left, right) in left.chunks_mut(BLOCK).zip(right.chunks_mut(BLOCK)) {
            drive.run(left, right);
        }
        quickest = quickest.min(began.elapsed().as_secs_f64());
    }
    fs::write(to, sound.iter().flat_map(|x| x.to_le_bytes()).collect::<Vec<u8>>())?;
    println!("{:.1} s of sound in {:.2} ms", frames as f64 / RATE, quickest * 1e3);
    Ok(())
}
