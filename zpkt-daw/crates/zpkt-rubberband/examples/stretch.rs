//! `stretch RATE FASTER SEMITONES`: two sides one after the other as 32-bit floats on standard input, and the same out.

use std::io::{Read, Write};

fn main() {
    let args: Vec<f64> = std::env::args().skip(1).map(|text| text.parse().expect("a number")).collect();
    let mut said = Vec::new();
    std::io::stdin().read_to_end(&mut said).expect("a sound");
    let all: Vec<f32> = said.as_chunks::<4>().0.iter().map(|four| f32::from_le_bytes(*four)).collect();
    let (left, right) = all.split_at(all.len() / 2);
    let made = zpkt_rubberband::stretch(&[left.to_vec(), right.to_vec()], args[0] as u32, args[1], args[2]);
    let out: Vec<u8> = made.iter().flatten().flat_map(|sample| sample.to_le_bytes()).collect();
    std::io::stdout().write_all(&out).expect("somebody who reads");
}
