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

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Kind {
    Whole { bytes: usize, unsigned: bool },
    Float { bytes: usize },
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct Layout {
    info: Info,
    kind: Kind,
    big: bool,
    data: u64,
}

pub(crate) fn unreadable(path: &Path, why: &str) -> Error {
    Error(format!("{}: {why}", path.display()))
}

// ---- pure core -------------------------------------------------------------------------------------------------------

/// Does this 12-byte header identify a plain WAV or AIFF container?
fn is_plain_header(head: &[u8]) -> bool {
    if head.len() < 12 {
        return false;
    }
    match &head[..4] {
        b"FORM" => &head[8..12] == b"AIFF" || &head[8..12] == b"AIFC",
        b"RIFF" | b"RF64" | b"RIFX" => &head[8..12] == b"WAVE",
        _ => false,
    }
}

/// Extract a 32-bit chunk payload size from an 8-byte RIFF/IFF chunk header.
fn chunk_size(chunk: [u8; 8], big: bool) -> u64 {
    let four = [chunk[4], chunk[5], chunk[6], chunk[7]];
    u64::from(if big { u32::from_be_bytes(four) } else { u32::from_le_bytes(four) })
}

/// Advance to the next word-aligned chunk offset without overflowing `u64`.
fn next_chunk_offset(at: u64, size: u64) -> Option<u64> {
    let pad = size % 2;
    at.checked_add(8)?.checked_add(size)?.checked_add(pad)
}

/// Clamp `[start, stop)` to `[0, total]`, returning `(clamped_start, frame_count)`.
fn slice_range(start: usize, stop: usize, total: usize) -> (usize, usize) {
    let start = start.min(total);
    let stop = stop.clamp(start, total);
    (start, stop - start)
}

/// Shortest channel length across `sides` (0 if there are no channels).
fn min_frames(sides: &[&[f32]]) -> usize {
    sides.iter().map(|side| side.len()).min().unwrap_or(0)
}

fn frame_bytes(info: Info, kind: Kind) -> Option<usize> {
    let (Kind::Whole { bytes, .. } | Kind::Float { bytes }) = kind;
    let total = bytes.checked_mul(info.channels.max(1))?;
    (total > 0).then_some(total)
}

fn parse_layout<R: Read + Seek>(path: &Path, reader: &mut R, long: u64) -> Result<Layout> {
    let mut head = [0; 12];
    reader.read_exact(&mut head).map_err(|_| unreadable(path, "not a sound file"))?;
    let aiff = &head[..4] == b"FORM";
    let big = aiff || &head[..4] == b"RIFX"; // a WAV with the first byte of a number first
    let (mut at, mut told, mut wide) = (12u64, None, None);
    while at.checked_add(8).is_some_and(|end| end <= long) {
        let mut chunk = [0; 8];
        reader.seek(SeekFrom::Start(at))?;
        reader.read_exact(&mut chunk)?;
        let mut size = chunk_size(chunk, big);
        let mut body = |most: u64| -> Result<Vec<u8>> {
            let take = size.min(most).min(long.saturating_sub(at + 8)) as usize;
            let mut body = vec![0; take];
            reader.read_exact(&mut body)?;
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
                let skip = if aiff { 8u64 } else { 0u64 }; // an offset and a block size, both 0
                let data = at.checked_add(8 + skip).ok_or_else(|| unreadable(path, "corrupt chunk offset"))?;
                let Some((mut info, kind, big)) = told else {
                    if !aiff {
                        return Err(unreadable(path, "its sound comes before what it is"));
                    }
                    // An AIFF may say what it is after its sound.
                    let Some(next) = next_chunk_offset(at, size) else {
                        return Err(unreadable(path, "it does not say what it holds"));
                    };
                    let mut rest = find_aiff_comm(path, reader, next, long)?;
                    let fb = frame_bytes(rest.0, rest.1).ok_or_else(|| unreadable(path, "invalid frame size"))?;
                    let avail = (long.saturating_sub(data) as usize) / fb;
                    rest.0.frames = rest.0.frames.min(avail);
                    return Ok(Layout { info: rest.0, kind: rest.1, big: rest.2, data });
                };
                let fb = frame_bytes(info, kind).ok_or_else(|| unreadable(path, "invalid frame size"))?;
                let there = (size.saturating_sub(skip).min(long.saturating_sub(data)) as usize) / fb;
                info.frames = if aiff { info.frames.min(there) } else { there };
                return Ok(Layout { info, kind, big, data });
            }
            _ => {}
        }
        let Some(next) = next_chunk_offset(at, size) else { break };
        at = next;
    }
    Err(unreadable(path, "it holds no sound"))
}

fn find_aiff_comm<R: Read + Seek>(path: &Path, reader: &mut R, mut at: u64, long: u64) -> Result<(Info, Kind, bool)> {
    while at.checked_add(8).is_some_and(|end| end <= long) {
        let mut chunk = [0; 8];
        reader.seek(SeekFrom::Start(at))?;
        reader.read_exact(&mut chunk)?;
        let size = chunk_size(chunk, true);
        if &chunk[..4] == b"COMM" {
            let take = size.min(64).min(long.saturating_sub(at + 8)) as usize;
            let mut body = vec![0; take];
            reader.read_exact(&mut body)?;
            return aiff_format(&body).ok_or_else(|| unreadable(path, "an AIFF of an unknown kind"));
        }
        let Some(next) = next_chunk_offset(at, size) else { break };
        at = next;
    }
    Err(unreadable(path, "it does not say what it holds"))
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
    if !rate.is_finite() || rate < 0.0 || rate > f64::from(u32::MAX) {
        return None;
    }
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

fn sample_of(bytes: &[u8], kind: Kind, big: bool) -> f64 {
    let mut little = [0; 8];
    let long = bytes.len().min(8);
    little[..long].copy_from_slice(&bytes[..long]);
    if big {
        little[..long].reverse();
    }
    let word = u64::from_le_bytes(little);
    match kind {
        Kind::Float { bytes: 4 } => f64::from(f32::from_bits(word as u32)),
        Kind::Float { .. } => f64::from_bits(word),
        Kind::Whole { unsigned: true, .. } => (word as f64 - 128.0) / 128.0,
        Kind::Whole { bytes, .. } => {
            let clamped = bytes.clamp(1, 8);
            let shift = 64 - 8 * clamped;
            ((word << shift) as i64) as f64 / 2f64.powi(63)
        }
    }
}

/// Deterministic WAV header builder for 32-bit float samples, given an explicit PEAK chunk timestamp.
pub fn wav_head_at(sides: &[&[f32]], rate: u32, timestamp: u32) -> Vec<u8> {
    let (channels, frames) = (sides.len() as u32, min_frames(sides) as u32);
    let data = channels.saturating_mul(frames).saturating_mul(4);
    let mut out = Vec::with_capacity(88);
    let words = |out: &mut Vec<u8>, words: &[u32]| words.iter().for_each(|word| out.extend(word.to_le_bytes()));
    out.extend(b"RIFF");
    let riff_size = 4u32
        .saturating_add(24)
        .saturating_add(12)
        .saturating_add(16)
        .saturating_add(8u32.saturating_mul(channels))
        .saturating_add(8)
        .saturating_add(data);
    words(&mut out, &[riff_size]);
    out.extend(b"WAVEfmt ");
    let byte_rate = rate.saturating_mul(channels).saturating_mul(4);
    let block_align = channels.saturating_mul(4) & 0xffff;
    words(&mut out, &[16, 3 | (channels << 16), rate, byte_rate, block_align | (32 << 16)]);
    out.extend(b"fact");
    words(&mut out, &[4, frames]);
    out.extend(b"PEAK");
    words(&mut out, &[8u32.saturating_add(8u32.saturating_mul(channels)), 1, timestamp]);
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
    let frames = min_frames(sides);
    let mut out = Vec::with_capacity(frames.saturating_mul(sides.len()).saturating_mul(4));
    for frame in 0..frames {
        for side in sides {
            out.extend(side[frame].to_le_bytes());
        }
    }
    out
}

/// Build the 64-byte-aligned NumPy v1.0 header for a `(sides, frames)` `<f4` C-order array.
fn encode_npy_head(sides: usize, frames: usize) -> Vec<u8> {
    let said = format!("{{'descr': '<f4', 'fortran_order': False, 'shape': ({sides}, {frames}), }}");
    let long = (10 + said.len() + 1).next_multiple_of(64);
    let mut out = Vec::with_capacity(long);
    out.extend(b"\x93NUMPY\x01\x00");
    out.extend(((long - 10) as u16).to_le_bytes());
    out.extend(said.as_bytes());
    out.resize(long - 1, b' ');
    out.push(b'\n');
    out
}

/// Parse a NumPy v1.0 header from its 10-byte prefix and raw header dictionary bytes.
fn parse_npy_head(path: &Path, head: &[u8; 10], header_bytes: &[u8]) -> Result<(u64, usize, usize)> {
    if &head[..6] != b"\x93NUMPY" || head[6] != 1 || head[7] != 0 {
        return Err(unreadable(path, "not a NumPy v1.0 array"));
    }
    let said = std::str::from_utf8(header_bytes).map_err(|_| unreadable(path, "not a sound of 32-bit floats"))?;
    let shape = said.split_once("'shape': (").and_then(|(_, rest)| rest.split_once(')')).map(|(shape, _)| shape);
    let numbers: Vec<usize> = shape.unwrap_or("").split(',').filter_map(|number| number.trim().parse().ok()).collect();
    match numbers[..] {
        [sides, frames] if said.contains("'<f4'") && said.contains("False") => {
            Ok((10 + header_bytes.len() as u64, sides, frames))
        }
        _ => Err(unreadable(path, "not a sound of 32-bit floats")),
    }
}

// ---- effectful shell -------------------------------------------------------------------------------------------------

/// The file, and whether its samples stand in it as they are: WAV or AIFF. Any other kind is for `packed`.
fn opened(path: &Path) -> Result<(File, bool)> {
    let mut file = File::open(path).map_err(|why| unreadable(path, &why.to_string()))?;
    let mut head = [0; 12];
    let whole = file.read_exact(&mut head).is_ok();
    file.rewind()?;
    Ok((file, is_plain_header(&head) || !whole))
}

/// `soundfile.info`: how long the file is, its rate and its channels.
pub fn info(path: &Path) -> Result<Info> {
    let (mut file, plain) = opened(path)?;
    if !plain {
        return Ok(packed::read(path)?.1);
    }
    let long = file.metadata()?.len();
    Ok(parse_layout(path, &mut file, long)?.info)
}

/// Frames `start` to `stop` of the file (at most to its end), in double precision. A whole number of 24 bits or fewer is
/// the same in single precision.
pub fn read_f64(path: &Path, start: usize, stop: usize) -> Result<(Vec<Vec<f64>>, Info)> {
    let (mut file, plain) = opened(path)?;
    if !plain {
        let whole = packed::read(path)?;
        let (start, frames) = slice_range(start, stop, whole.1.frames);
        let part = start..start + frames;
        let side = |side: &Vec<f32>| side[part.clone()].iter().map(|sample| f64::from(*sample)).collect();
        return Ok((whole.0.iter().map(side).collect(), whole.1));
    }
    let long = file.metadata()?.len();
    let Layout { info, kind, big, data } = parse_layout(path, &mut file, long)?;
    let (start, frames) = slice_range(start, stop, info.frames);
    let mut out = vec![Vec::with_capacity(frames); info.channels];
    if frames == 0 {
        return Ok((out, info));
    }
    let size = frame_bytes(info, kind).ok_or_else(|| unreadable(path, "invalid frame size"))?;
    let total_bytes = frames.checked_mul(size).ok_or_else(|| unreadable(path, "audio slice too large"))?;
    let byte_offset = (start as u64)
        .checked_mul(size as u64)
        .and_then(|off| data.checked_add(off))
        .ok_or_else(|| unreadable(path, "audio offset overflow"))?;
    let mut bytes = vec![0; total_bytes];
    file.seek(SeekFrom::Start(byte_offset))?;
    file.read_exact(&mut bytes)?;
    let each = size / info.channels;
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

/// What stands before the samples of a WAV of 32-bit floats, as libsndfile writes it, the loudest sample of each side
/// included.
pub fn wav_head(sides: &[&[f32]], rate: u32) -> Vec<u8> {
    let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map_or(0, |since| since.as_secs());
    wav_head_at(sides, rate, now as u32)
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
    let frames = min_frames(sides);
    let mut out = encode_npy_head(sides.len(), frames);
    out.reserve(sides.len().saturating_mul(frames).saturating_mul(4));
    for side in sides {
        side[..frames].iter().for_each(|sample| out.extend(sample.to_le_bytes()));
    }
    std::fs::write(path, out)?;
    Ok(())
}

/// Frames `start` to `stop` (at most to its end) of an array that `write_npy` or numpy wrote.
pub fn read_npy(path: &Path, start: usize, stop: usize) -> Result<Sides> {
    let mut file = File::open(path).map_err(|why| unreadable(path, &why.to_string()))?;
    let (data, sides, frames) = npy_shape(path, &mut file)?;
    let (start, count) = slice_range(start, stop, frames);
    let mut out = Vec::with_capacity(sides);
    if count == 0 {
        return Ok(vec![Vec::new(); sides]);
    }
    let byte_count = count.checked_mul(4).ok_or_else(|| unreadable(path, "audio slice too large"))?;
    for side in 0..sides {
        let mut bytes = vec![0; byte_count];
        let offset = (side as u64)
            .checked_mul(frames as u64)
            .and_then(|base| base.checked_add(start as u64))
            .and_then(|idx| idx.checked_mul(4))
            .and_then(|off| data.checked_add(off))
            .ok_or_else(|| unreadable(path, "audio offset overflow"))?;
        file.seek(SeekFrom::Start(offset))?;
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
    parse_npy_head(path, &head, &said)
}

#[cfg(test)]
mod tests {
    use std::io::Cursor;

    use super::*;
    use crate::fuzz::Rng;

    #[test]
    fn wav_and_npy_pure_roundtrip() {
        let left = [0.0f32, 0.5, -0.75, 0.25];
        let right = [-0.25f32, 0.1, 0.9, -0.5];
        let sides: [&[f32]; 2] = [&left, &right];
        let mut wav = wav_head_at(&sides, 48_000, 1_700_000_000);
        wav.extend(wav_frames(&sides));
        assert!(is_plain_header(&wav));
        let len = wav.len() as u64;
        let layout = parse_layout(Path::new("mem.wav"), &mut Cursor::new(&wav), len).unwrap();
        assert_eq!(layout.info, Info { frames: 4, rate: 48_000, channels: 2 });
        assert_eq!(layout.kind, Kind::Float { bytes: 4 });

        let npy_head = encode_npy_head(2, 4);
        let head10: [u8; 10] = npy_head[..10].try_into().unwrap();
        let (data_off, ch, frames) = parse_npy_head(Path::new("mem.npy"), &head10, &npy_head[10..]).unwrap();
        assert_eq!((data_off as usize, ch, frames), (npy_head.len(), 2, 4));
    }

    #[test]
    fn regression_truncated_aiff_and_bad_npy_magic_and_ragged_sides() {
        // Truncated AIFF where SSND chunk starts with data > long must not underflow.
        let truncated_aiff = b"FORM\x00\x00\x00\x10AIFFSSND\x00\x00\x00\x00";
        assert!(
            parse_layout(Path::new("bad.aiff"), &mut Cursor::new(truncated_aiff), truncated_aiff.len() as u64).is_err()
        );

        // Non-NUMPY magic must be rejected even if the dictionary text looks valid.
        let fake_head = *b"NOTNPY\x01\x00\x36\x00";
        let dict = b"{'descr': '<f4', 'fortran_order': False, 'shape': (2, 4), }";
        assert!(parse_npy_head(Path::new("fake.npy"), &fake_head, dict).is_err());

        // Ragged channel slices must not panic in wav_frames or wav_head_at.
        let a = [0.1f32, 0.2, 0.3];
        let b = [0.4f32];
        let ragged: [&[f32]; 2] = [&a, &b];
        assert_eq!(wav_frames(&ragged).len(), 2 * 4);
        assert!(!wav_head_at(&ragged, 44_100, 0).is_empty());
    }

    #[test]
    fn fuzz_audio_pure_parsers_and_encoders() {
        let mut rng = Rng::new(0x41_55_44_49);
        let path = Path::new("fuzz.bin");

        // Fuzz binary header/chunk/format parsers with arbitrary bytes
        for _ in 0..6_000 {
            let buf = rng.bytes(128);
            let _ = is_plain_header(&buf);
            let _ = wave_format(&buf, rng.bool());
            let _ = aiff_format(&buf);
            let _ = parse_layout(path, &mut Cursor::new(&buf), buf.len() as u64);

            // Also fuzz with valid magic prefixes so the fuzzer penetrates deeper into chunk loops
            if buf.len() >= 8 {
                for magic in [b"RIFF\x00\x00\x00\x00WAVE", b"FORM\x00\x00\x00\x00AIFF", b"RIFX\x00\x00\x00\x00WAVE"] {
                    let mut prefixed = Vec::with_capacity(12 + buf.len());
                    prefixed.extend_from_slice(magic);
                    prefixed.extend_from_slice(&buf);
                    let len = prefixed.len() as u64;
                    if let Ok(layout) = parse_layout(path, &mut Cursor::new(&prefixed), len) {
                        assert!(layout.info.channels > 0);
                    }
                }
            }

            // Fuzz parse_npy_head with arbitrary and magic-prefixed headers
            if buf.len() >= 10 {
                let head10: [u8; 10] = buf[..10].try_into().unwrap();
                let _ = parse_npy_head(path, &head10, &buf[10..]);
                let mut valid_head = *b"\x93NUMPY\x01\x00\x00\x00";
                let dict_len = (buf.len() - 10) as u16;
                valid_head[8..10].copy_from_slice(&dict_len.to_le_bytes());
                if let Ok((off, _, _)) = parse_npy_head(path, &valid_head, &buf[10..]) {
                    assert_eq!(off as usize, buf.len());
                }
            }

            // Fuzz next_chunk_offset and slice_range
            let a = rng.next_u64();
            let b = rng.next_u64();
            if let Some(next) = next_chunk_offset(a, b) {
                assert!(next >= a);
            }
            let total = rng.usize(10_000);
            let start = if rng.bool() { usize::MAX } else { rng.usize(20_000) };
            let stop = if rng.bool() { usize::MAX } else { rng.usize(20_000) };
            let (s, count) = slice_range(start, stop, total);
            assert!(s <= total && s + count <= total);

            // Fuzz sample_of across all Kind variants
            let kind = match rng.usize(4) {
                0 => Kind::Float { bytes: 4 },
                1 => Kind::Float { bytes: 8 },
                2 => Kind::Whole { bytes: 1, unsigned: true },
                _ => Kind::Whole { bytes: rng.usize(10), unsigned: false },
            };
            let _ = sample_of(&buf, kind, rng.bool());
        }

        // Fuzz wav_head_at, wav_peaks, wav_frames, encode_npy_head on ragged & boundary f32 slices
        for _ in 0..1_000 {
            let channels = rng.usize(5);
            let owned: Vec<Vec<f32>> = (0..channels).map(|_| (0..rng.usize(16)).map(|_| rng.f32()).collect()).collect();
            let refs: Vec<&[f32]> = owned.iter().map(Vec::as_slice).collect();
            let frames = min_frames(&refs);
            let head = wav_head_at(&refs, (rng.next_u64() as u32).max(1), rng.next_u64() as u32);
            let body = wav_frames(&refs);
            assert_eq!(body.len(), frames * channels * 4);
            assert_eq!(wav_peaks(&refs).len(), channels * 8);
            assert!(head.starts_with(b"RIFF"));

            let npy = encode_npy_head(channels, frames);
            assert_eq!(npy.len() % 64, 0);
            let head10: [u8; 10] = npy[..10].try_into().unwrap();
            let (off, c, f) = parse_npy_head(path, &head10, &npy[10..]).unwrap();
            assert_eq!((off as usize, c, f), (npy.len(), channels, frames));
        }
    }
}
