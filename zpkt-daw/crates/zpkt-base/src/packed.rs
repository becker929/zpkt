//! FLAC, MP3 and Ogg Vorbis, read as libsndfile reads them. FLAC gives the same samples. The other two give the same to
//! about -130 dB, as each decoder rounds in its own way.

use std::fs::File;
use std::path::{Path, PathBuf};
use std::sync::{Arc, LazyLock, Mutex, PoisonError};
use std::time::SystemTime;

use symphonia::core::audio::SampleBuffer;
use symphonia::core::codecs::DecoderOptions;
use symphonia::core::errors::Error as Why;
use symphonia::core::formats::FormatOptions;
use symphonia::core::io::MediaSourceStream;
use symphonia::core::meta::MetadataOptions;
use symphonia::core::probe::Hint;

use crate::audio::{Info, Sides, unreadable};
use crate::{Error, Result};

const KEPT: usize = 4; // files: a song that uses one often has many clips of it

type Whole = Arc<(Sides, Info)>;
type Kept = Vec<(PathBuf, Option<SystemTime>, u64, Whole)>;

/// The whole file. The last few are kept, as one can only be read from its start.
pub fn read(path: &Path) -> Result<Whole> {
    static LAST: LazyLock<Mutex<Kept>> = LazyLock::new(Mutex::default);
    let last = || LAST.lock().unwrap_or_else(PoisonError::into_inner);
    let is = std::fs::metadata(path)?;
    let (changed, long) = (is.modified().ok(), is.len());
    if let Some(known) = last().iter().find(|one| one.0 == path && one.1 == changed && one.2 == long) {
        return Ok(known.3.clone());
    }
    let whole = Arc::new(unpacked(path)?);
    let mut last = last();
    last.retain(|one| one.0 != path);
    last.insert(0, (path.to_owned(), changed, long, whole.clone()));
    last.truncate(KEPT);
    Ok(whole)
}

fn unpacked(path: &Path) -> Result<(Sides, Info)> {
    let no = |why: Why| unreadable(path, &why.to_string());
    let from = MediaSourceStream::new(Box::new(File::open(path)?), Default::default());
    // What an encoder put before and after the sound is left out.
    let how = FormatOptions { enable_gapless: true, ..FormatOptions::default() };
    let found = symphonia::default::get_probe().format(&Hint::new(), from, &how, &MetadataOptions::default());
    let mut format = found.map_err(|_| unreadable(path, "not WAV, AIFF, FLAC, MP3 or Ogg Vorbis"))?.format;
    let track = format.default_track().ok_or_else(|| unreadable(path, "it holds no sound"))?;
    let (its, told) = (track.id, track.codec_params.clone());
    let mut decoder = symphonia::default::get_codecs().make(&told, &DecoderOptions::default()).map_err(no)?;
    let (mut sides, mut rate) = (Sides::new(), told.sample_rate.unwrap_or(0));
    loop {
        let packet = match format.next_packet() {
            Ok(packet) => packet,
            Err(Why::IoError(why)) if why.kind() == std::io::ErrorKind::UnexpectedEof => break,
            Err(why) => return Err(no(why)),
        };
        if packet.track_id() != its {
            continue;
        }
        let some = match decoder.decode(&packet) {
            Ok(some) => some,
            Err(Why::DecodeError(_)) => continue, // a damaged piece, as at the end of a file that was cut off
            Err(why) => return Err(no(why)),
        };
        let kind = *some.spec();
        let channels = kind.channels.count();
        rate = kind.rate;
        sides.resize(channels, Vec::new());
        let mut buffer = SampleBuffer::<f32>::new(some.capacity() as u64, kind);
        buffer.copy_planar_ref(some);
        let long = buffer.len() / channels.max(1);
        for (side, more) in sides.iter_mut().zip(buffer.samples().chunks_exact(long.max(1))) {
            side.extend_from_slice(more);
        }
    }
    if sides.is_empty() || rate == 0 {
        return Err(Error(format!("{}: it holds no sound", path.display())));
    }
    if let Some(long) = told.n_frames {
        sides.iter_mut().for_each(|side| side.truncate(long as usize)); // the last piece holds more than the sound
    }
    let info = Info { frames: sides[0].len(), rate, channels: sides.len() };
    Ok((sides, info))
}
