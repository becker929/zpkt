//! How much of listening to an edit is the way of the sound between two processes, and not the plug-in?
//! cargo run --release --example time_line -- SEAT_PROGRAM PLUGIN.so
use std::time::Instant;
use zpkt_host::hosted::Play;
use zpkt_host::kept::{KeptPlugin, Way};
use zpkt_host::listening::{Listening, Stretch};

fn main() {
    let args: Vec<String> = std::env::args().collect();
    zpkt_host::use_program(args[1].clone().into(), Vec::new());
    let rate = 44100;
    let frames = 60 * rate;
    let sound = [0, 1].map(|_| (0..frames).map(|i| ((i * 7919) % 1000) as f32 / 1e4 - 0.05).collect::<Vec<f32>>());
    let device = serde_json::json!({"kind": "vst2", "name": "x", "path": args[2]});
    let fx = KeptPlugin::new(&device, "/tmp".as_ref(), rate as u32, 3, None).unwrap();
    let run = |sound: &zpkt_host::model::Sound| {
        let began = Instant::now();
        fx.run(Some(sound), &Play::new(frames, 120.0, 0.0, &[]), Way::default()).unwrap();
        began.elapsed().as_secs_f64() * 1e3
    };
    println!("first {:.1} ms", run(&sound));
    std::thread::sleep(std::time::Duration::from_secs(1));
    let mut edited = sound.clone();
    for round in 0..5 {
        edited.iter_mut().for_each(|side| side[20 * rate..21 * rate].iter_mut().for_each(|x| *x *= 0.9));
        println!("edit {:.2} ms: {:?}", run(&edited), fx.last().get("how"));
        if round > 2 {
            continue;
        }
        edited.iter_mut().for_each(|side| side[30 * rate..31 * rate].iter_mut().for_each(|x| *x *= 0.9));
        let begin = 29 * rate;
        let stretch = Stretch { begin, heed: begin, frames, most: 64, ..Stretch::default() };
        let one = Listening::new(fx.clone(), stretch).unwrap();
        let mut took = Vec::new();
        for n in 1..=8 {
            let until = begin + n * 2 * rate;
            let piece = edited.each_ref().map(|side| side[begin..until].to_vec());
            let began = Instant::now();
            one.onward(Some(&piece), until - begin, 120.0).unwrap();
            took.push(format!("{:.2}", began.elapsed().as_secs_f64() * 1e3));
        }
        one.close();
        println!("2 s pieces, ms: {}", took.join(" "));
    }
}
