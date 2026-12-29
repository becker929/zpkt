//! Sound files: WAV and AIFF read as libsndfile reads them, WAV of 32-bit floats and numpy's arrays written as Python
//! writes them. A sound is a list of its sides, each a list of samples.

use std::fs::File;
use std::io::{Read, Seek, SeekFrom, Write};
use std::path::Path;

use crate::{Error, Result, packed};

pub type Sides = Vec<Vec<f32>>;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Info {
    pub frames: usize,
    pub rate: u32,
    pub channels: usize,
}

#[derive(Clone, Copy, Debug, PartialEq)]
enum Kind {
    Whole { bytes: usize, unsigned: bool },
    Float { bytes: usize },
}

struct Layout {
    info: Info,
    kind: Kind,
    big: bool,
    data: u64,
}

pub(crate) fn unreadable(path: &Path, why: &str) -> Error {
    Error(format!("{}: {why}", path.display()))
}

fn layout(path: &Path, file: &mut File) -> Result<Layout> {
    let long = file.metadata()?.len();
    let mut head = [0; 12];
    file.read_exact(&mut head).map_err(|_| unreadable(path, "not a sound file"))?;
    let aiff = &head[..4] == b"FORM";
    let big = aiff || &head[..4] == b"RIFX"; // a WAV with the first byte of a number first
    let (mut at, mut told, mut wide) = (12, None, None);
    while at + 8 <= long {
        let mut chunk = [0; 8];
        file.seek(SeekFrom::Start(at))?;
        file.read_exact(&mut chunk)?;
        let four = [chunk[4], chunk[5], chunk[6], chunk[7]];
        let mut size = u64::from(if big { u32::from_be_bytes(four) } else { u32::from_le_bytes(four) });
        let mut body = |most: u64| -> Result<Vec<u8>> {
            let mut body = vec![0; size.min(most) as usize];
            file.read_exact(&mut body)?;
            Ok(body)
        };
        match &chunk[..4] {
            b"ds64" => {
                let body = body(24)?;
                wide = body.get(8..16).and_then(|eight| Some(u64::from_le_bytes(eight.try_into().ok()?)));
            }
            b"fmt " => {
                told = Some(wave_format(&body(64)?, big).ok_or_else(|| unreadable(path, "a WAV of an unknown kind"))?)
            }
            b"COMM" => {
                told = Some(aiff_format(&body(64)?).ok_or_else(|| unreadable(path, "an AIFF of an unknown kind"))?)
            }
            b"data" | b"SSND" => {
                if size == u64::from(u32::MAX) {
                    size = wide.unwrap_or(size);
                }
                let skip = if aiff { 8 } else { 0 }; // an offset and a block size, both 0
                let data = at + 8 + skip;
                let Some((mut info, kind, big)) = told else {
                    if !aiff {
                        return Err(unreadable(path, "its sound comes before what it is"));
                    }
                    // An AIFF may say what it is after its sound.
                    at += 8 + size + size % 2;
                    let mut rest = rest_of_aiff(path, file, at, long)?;
                    rest.0.frames = rest.0.frames.min(((long - data) as usize) / frame_bytes(rest.0, rest.1));
                    return Ok(Layout { info: rest.0, kind: rest.1, big: rest.2, data });
                };
                let there = size.saturating_sub(skip).min(long.saturating_sub(data)) as usize / frame_bytes(info, kind);
                info.frames = if aiff { info.frames.min(there) } else { there };
                return Ok(Layout { info, kind, big, data });
            }
            _ => {}
        }
        at += 8 + size + size % 2;
    }
    Err(unreadable(path, "it holds no sound"))
}

fn rest_of_aiff(path: &Path, file: &mut File, mut at: u64, long: u64) -> Result<(Info, Kind, bool)> {
    while at + 8 <= long {
        let mut chunk = [0; 8];
        file.seek(SeekFrom::Start(at))?;
        file.read_exact(&mut chunk)?;
        let size = u64::from(u32::from_be_bytes([chunk[4], chunk[5], chunk[6], chunk[7]]));
        if &chunk[..4] == b"COMM" {
            let mut body = vec![0; size.min(64) as usize];
            file.read_exact(&mut body)?;
            return aiff_format(&body).ok_or_else(|| unreadable(path, "an AIFF of an unknown kind"));
        }
        at += 8 + size + size % 2;
    }
    Err(unreadable(path, "it does not say what it holds"))
}

fn frame_bytes(info: Info, kind: Kind) -> usize {
    let (Kind::Whole { bytes, .. } | Kind::Float { bytes }) = kind;
    bytes * info.channels.max(1)
}

fn wave_format(body: &[u8], big: bool) -> Option<(Info, Kind, bool)> {
    let two = |at: usize| {
        let bytes = body.get(at..at + 2)?.try_into().ok()?;
        Some(if big { u16::from_be_bytes(bytes) } else { u16::from_le_bytes(bytes) })
    };
    let rate = body.get(4..8)?.try_into().ok()?;
    let rate = if big { u32::from_be_bytes(rate) } else { u32::from_le_bytes(rate) };
    let (mut tag, channels, bytes) = (two(0)?, usize::from(two(2)?), usize::from(two(14)?.div_ceil(8)));
    if tag == 0xfffe {
        tag = two(24)?;
    }
    let kind = match (tag, bytes) {
        (1, 1..=4) => Kind::Whole { bytes, unsigned: bytes == 1 },
        (3, 4 | 8) => Kind::Float { bytes },
        _ => return None,
    };
    (channels > 0).then_some((Info { frames: 0, rate, channels }, kind, big))
}

fn aiff_format(body: &[u8]) -> Option<(Info, Kind, bool)> {
    let two = |at: usize| Some(u16::from_be_bytes(body.get(at..at + 2)?.try_into().ok()?));
    let channels = usize::from(two(0)?);
    let frames = u32::from_be_bytes(body.get(2..6)?.try_into().ok()?) as usize;
    let bytes = usize::from(two(6)?.div_ceil(8));
    // The rate is a float of 80 bits.
    let power = i32::from(two(8)? & 0x7fff) - 16383 - 63;
    let rate = u64::from_be_bytes(body.get(10..18)?.try_into().ok()?) as f64 * 2f64.powi(power);
    let info = Info { frames, rate: rate.round() as u32, channels };
    let whole = |bytes: usize| Kind::Whole { bytes, unsigned: false };
    let (kind, big) = match body.get(18..22) {
        None | Some(b"NONE" | b"twos") => (whole(bytes), true),
        Some(b"sowt") => (whole(bytes), false),
        Some(b"in24") => (whole(3), true),
        Some(b"in32") => (whole(4), true),
        Some(b"42n1" | b"42ni") => (whole(3), false),
        Some(b"23ni") => (whole(4), false),
        Some(b"raw ") if bytes == 1 => (Kind::Whole { bytes, unsigned: true }, true),
        Some(b"fl32" | b"FL32") => (Kind::Float { bytes: 4 }, true),
        Some(b"fl64" | b"FL64") => (Kind::Float { bytes: 8 }, true),
        _ => return None,
    };
    (channels > 0 && (1..=8).contains(&bytes)).then_some((info, kind, big))
}

/// The file, and whether its samples stand in it as they are: WAV or AIFF. Any other kind is for `packed`.
fn opened(path: &Path) -> Result<(File, bool)> {
    let mut file = File::open(path).map_err(|why| unreadable(path, &why.to_string()))?;
    let mut head = [0; 12];
    let whole = file.read_exact(&mut head).is_ok();
    file.rewind()?;
    let plain = match &head[..4] {
        b"FORM" => &head[8..] == b"AIFF" || &head[8..] == b"AIFC",
        b"RIFF" | b"RF64" | b"RIFX" => &head[8..] == b"WAVE",
        _ => false,
    };
    Ok((file, plain || !whole))
}

/// `soundfile.info`: how long the file is, its rate and its channels.
pub fn info(path: &Path) -> Result<Info> {
    let (mut file, plain) = opened(path)?;
    if !plain {
        return Ok(packed::read(path)?.1);
    }
    Ok(layout(path, &mut file)?.info)
}

/// Frames `start` to `stop` of the file (at most to its end), in double precision. A whole number of 24 bits or fewer is
/// the same in single precision.
pub fn read_f64(path: &Path, start: usize, stop: usize) -> Result<(Vec<Vec<f64>>, Info)> {
    let (mut file, plain) = opened(path)?;
    if !plain {
        let whole = packed::read(path)?;
        let part = start.min(whole.1.frames)..stop.clamp(start.min(whole.1.frames), whole.1.frames);
        let side = |side: &Vec<f32>| side[part.clone()].iter().map(|sample| f64::from(*sample)).collect();
        return Ok((whole.0.iter().map(side).collect(), whole.1));
    }
    let Layout { info, kind, big, data } = layout(path, &mut file)?;
    let stop = stop.min(info.frames);
    let frames = stop.saturating_sub(start);
    let size = frame_bytes(info, kind);
    let mut bytes = vec![0; frames * size];
    file.seek(SeekFrom::Start(data + (start * size) as u64))?;
    file.read_exact(&mut bytes)?;
    let each = size / info.channels;
    let mut out = vec![Vec::with_capacity(frames); info.channels];
    for frame in bytes.chunks_exact(size) {
        for (side, sample) in out.iter_mut().zip(frame.chunks_exact(each)) {
            side.push(sample_of(sample, kind, big));
        }
    }
    Ok((out, info))
}

/// The same in single precision.
pub fn read(path: &Path, start: usize, stop: usize) -> Result<(Sides, Info)> {
    let (sides, info) = read_f64(path, start, stop)?;
    Ok((sides.into_iter().map(|side| side.into_iter().map(|sample| sample as f32).collect()).collect(), info))
}

fn sample_of(bytes: &[u8], kind: Kind, big: bool) -> f64 {
    let mut little = [0; 8];
    let long = bytes.len();
    little[..long].copy_from_slice(bytes);
    if big {
        little[..long].reverse();
    }
    let word = u64::from_le_bytes(little);
    match kind {
        Kind::Float { bytes: 4 } => f64::from(f32::from_bits(word as u32)),
        Kind::Float { .. } => f64::from_bits(word),
        Kind::Whole { unsigned: true, .. } => (word as f64 - 128.0) / 128.0,
        Kind::Whole { bytes, .. } => {
            let shift = 64 - 8 * bytes;
            ((word << shift) as i64) as f64 / 2f64.powi(63)
        }
    }
}

/// What stands before the samples of a WAV of 32-bit floats, as libsndfile writes it, the loudest sample of each side
/// included.
pub fn wav_head(sides: &[&[f32]], rate: u32) -> Vec<u8> {
    let (channels, frames) = (sides.len() as u32, sides.first().map_or(0, |side| side.len()) as u32);
    let data = channels * frames * 4;
    let mut out = Vec::with_capacity(88);
    let words = |out: &mut Vec<u8>, words: &[u32]| words.iter().for_each(|word| out.extend(word.to_le_bytes()));
    out.extend(b"RIFF");
    words(&mut out, &[4 + 24 + 12 + 16 + 8 * channels + 8 + data]);
    out.extend(b"WAVEfmt ");
    words(&mut out, &[16, 3 | channels << 16, rate, rate * channels * 4, (channels * 4) | 32 << 16]);
    out.extend(b"fact");
    words(&mut out, &[4, frames]);
    out.extend(b"PEAK");
    let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map_or(0, |since| since.as_secs());
    words(&mut out, &[8 + 8 * channels, 1, now as u32]);
    out.extend(wav_peaks(sides));
    out.extend(b"data");
    words(&mut out, &[data]);
    out
}

/// The loudest sample of each side, and where it first is.
pub fn wav_peaks(sides: &[&[f32]]) -> Vec<u8> {
    let mut out = Vec::new();
    for side in sides {
        let (mut peak, mut at) = (0f32, 0u32);
        for (n, sample) in side.iter().enumerate() {
            if sample.abs() > peak {
                (peak, at) = (sample.abs(), n as u32);
            }
        }
        out.extend(peak.to_le_bytes());
        out.extend(at.to_le_bytes());
    }
    out
}

/// The samples of a WAV file: a frame after the other.
pub fn wav_frames(sides: &[&[f32]]) -> Vec<u8> {
    let frames = sides.first().map_or(0, |side| side.len());
    let mut out = Vec::with_capacity(frames * sides.len() * 4);
    for frame in 0..frames {
        for side in sides {
            out.extend(side[frame].to_le_bytes());
        }
    }
    out
}

/// `soundfile.write(path, sound, rate, subtype="FLOAT")`.
pub fn write_wav(path: &Path, sides: &[&[f32]], rate: u32) -> Result<()> {
    let mut file = File::create(path)?;
    file.write_all(&wav_head(sides, rate))?;
    file.write_all(&wav_frames(sides))?;
    Ok(())
}

// ---- numpy's arrays --------------------------------------------------------------------------------------------------

/// `numpy.save` of a sound: 32-bit floats, a side after the other.
pub fn write_npy(path: &Path, sides: &[&[f32]]) -> Result<()> {
    let frames = sides.first().map_or(0, |side| side.len());
    let said = format!("{{'descr': '<f4', 'fortran_order': False, 'shape': ({}, {frames}), }}", sides.len());
    let long = (10 + said.len() + 1).next_multiple_of(64);
    let mut out = Vec::with_capacity(long + sides.len() * frames * 4);
    out.extend(b"\x93NUMPY\x01\x00");
    out.extend(((long - 10) as u16).to_le_bytes());
    out.extend(said.as_bytes());
    out.resize(long - 1, b' ');
    out.push(b'\n');
    for side in sides {
        side.iter().for_each(|sample| out.extend(sample.to_le_bytes()));
    }
    std::fs::write(path, out)?;
    Ok(())
}

/// Frames `start` to `stop` (at most to its end) of an array that `write_npy` or numpy wrote.
pub fn read_npy(path: &Path, start: usize, stop: usize) -> Result<Sides> {
    let mut file = File::open(path).map_err(|why| unreadable(path, &why.to_string()))?;
    let (data, sides, frames) = npy_shape(path, &mut file)?;
    let stop = stop.min(frames);
    let count = stop.saturating_sub(start);
    let mut out = Vec::with_capacity(sides);
    for side in 0..sides {
        let mut bytes = vec![0; count * 4];
        file.seek(SeekFrom::Start(data + ((side * frames + start) * 4) as u64))?;
        file.read_exact(&mut bytes)?;
        out.push(bytes.as_chunks().0.iter().map(|four| f32::from_le_bytes(*four)).collect());
    }
    Ok(out)
}

/// How long a sound in an array is.
pub fn npy_frames(path: &Path) -> Result<usize> {
    Ok(npy_shape(path, &mut File::open(path)?)?.2)
}

fn npy_shape(path: &Path, file: &mut File) -> Result<(u64, usize, usize)> {
    let mut head = [0; 10];
    file.read_exact(&mut head)?;
    let mut said = vec![0; usize::from(u16::from_le_bytes([head[8], head[9]]))];
    file.read_exact(&mut said)?;
    let said = String::from_utf8_lossy(&said);
    let shape = said.split_once("'shape': (").and_then(|(_, rest)| rest.split_once(')')).map(|(shape, _)| shape);
    let numbers: Vec<usize> = shape.unwrap_or("").split(',').filter_map(|number| number.trim().parse().ok()).collect();
    match numbers[..] {
        [sides, frames] if said.contains("'<f4'") && said.contains("False") => {
            Ok((10 + said.len() as u64, sides, frames))
        }
        _ => Err(unreadable(path, "not a sound of 32-bit floats")),
    }
}
