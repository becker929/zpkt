//! `audio FILE START STOP OUT`: a stretch of a sound file as OUT.wav and OUT.npy, to hold against Python's.
use std::path::Path;

use zpkt_base::audio;

fn main() -> zpkt_base::Result<()> {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let (start, stop) = (args[1].parse().unwrap_or(0), args[2].parse().unwrap_or(usize::MAX));
    let (sides, info) = audio::read(Path::new(&args[0]), start, stop)?;
    let sides: Vec<&[f32]> = sides.iter().map(Vec::as_slice).collect();
    audio::write_wav(Path::new(&format!("{}.wav", args[3])), &sides, info.rate)?;
    audio::write_npy(Path::new(&format!("{}.npy", args[3])), &sides)?;
    println!("{} {} {}", info.frames, info.rate, info.channels);
    Ok(())
}
