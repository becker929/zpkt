//! `resample IN OUT SIDES FROM TO`: raw 32-bit floats, a side after the other, to hold against Python's soxr.
fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let bytes = std::fs::read(&args[0]).expect("a file");
    let samples: Vec<f32> = bytes.as_chunks().0.iter().map(|four| f32::from_le_bytes(*four)).collect();
    let sides: usize = args[2].parse().expect("a number");
    let sides: Vec<Vec<f32>> = samples.chunks(samples.len() / sides).map(<[f32]>::to_vec).collect();
    let made = zpkt_soxr::resample(&sides, args[3].parse().expect("a rate"), args[4].parse().expect("a rate"));
    let out: Vec<u8> = made.expect("a sound").concat().iter().flat_map(|sample| sample.to_le_bytes()).collect();
    std::fs::write(&args[1], out).expect("room");
}
