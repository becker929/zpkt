//! Parts of audio files that were read and brought to the song's rate, kept in memory for the next edit.
//!
//! An edit moves or cuts one clip, and the track's other clips play what they played before. To bring two minutes of
//! sound to another rate takes half a second, to read them a tenth. What is kept is named by the file, its size and
//! when it was changed, and by every number that shaped it, so a file saved anew is read anew. The longest unused goes
//! first once all of it takes more than `ROOM`.

use std::collections::HashMap;
use std::path::Path;
use std::sync::{Arc, LazyLock, Mutex, PoisonError};
use std::time::SystemTime;

use zpkt_base::Result;

use crate::Sound;

const ROOM: usize = 256 << 20; // bytes: about 11 minutes of stereo at 48 kHz

/// The file, when it was changed, its size, what was done to it, and the numbers of that as bits.
type Name = (String, SystemTime, u64, &'static str, Vec<u64>);

#[derive(Default)]
struct Shelf {
    held: HashMap<Name, (u64, Arc<Sound>)>, // when it was last taken, and the sound
    taken: u64,
    bytes: usize,
}

impl Shelf {
    fn take(&mut self, name: &Name) -> Option<Arc<Sound>> {
        self.taken += 1;
        let (last, sound) = self.held.get_mut(name)?;
        *last = self.taken;
        Some(sound.clone())
    }

    fn put(&mut self, name: Name, sound: Arc<Sound>, room: usize) {
        let bytes = size(&sound);
        if bytes > room / 2 {
            return;
        }
        if let Some((_, old)) = self.held.insert(name, (self.taken, sound)) {
            self.bytes -= size(&old);
        }
        self.bytes += bytes;
        if self.bytes <= room {
            return;
        }
        // Down to three quarters at once, so that this is not done at every sound.
        let mut oldest: Vec<_> = self.held.iter().map(|(name, (last, _))| (*last, name.clone())).collect();
        oldest.sort_unstable_by_key(|(last, _)| *last);
        for (_, name) in oldest {
            if self.bytes <= room / 4 * 3 {
                break;
            }
            self.bytes -= self.held.remove(&name).map_or(0, |(_, sound)| size(&sound));
        }
    }
}

fn size(sound: &Sound) -> usize {
    sound.iter().map(|side| side.len() * size_of::<f32>()).sum()
}

/// The sound of this part of a file, `made` where it is not kept.
pub fn kept(
    file: &str,
    how: &'static str,
    numbers: &[f64],
    made: impl FnOnce() -> Result<Sound>,
) -> Result<Arc<Sound>> {
    static SHELF: LazyLock<Mutex<Shelf>> = LazyLock::new(Mutex::default);
    let shelf = || SHELF.lock().unwrap_or_else(PoisonError::into_inner);
    let Ok(is) = std::fs::metadata(Path::new(file)) else {
        return Ok(Arc::new(made()?)); // it says better what is wrong with the file
    };
    let changed = is.modified().unwrap_or(SystemTime::UNIX_EPOCH);
    let name = (file.to_owned(), changed, is.len(), how, numbers.iter().map(|number| number.to_bits()).collect());
    if let Some(sound) = shelf().take(&name) {
        return Ok(sound);
    }
    let sound = Arc::new(made()?);
    shelf().put(name, sound.clone(), ROOM);
    Ok(sound)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn name(n: u64) -> Name {
        (String::new(), SystemTime::UNIX_EPOCH, 0, "", vec![n])
    }

    #[test]
    fn the_longest_unused_goes_first() {
        let (mut shelf, sound) = (Shelf::default(), || Arc::new([vec![0f32; 100], vec![0f32; 100]]));
        for n in 0..5 {
            shelf.put(name(n), sound(), 4000);
            assert!(shelf.take(&name(0)).is_some());
        }
        shelf.put(name(5), sound(), 4000);
        assert_eq!(shelf.bytes, 800 * shelf.held.len());
        assert_eq!(shelf.held.len(), 3);
        assert!(shelf.take(&name(0)).is_some() && shelf.take(&name(5)).is_some() && shelf.take(&name(1)).is_none());
        shelf.put(name(6), Arc::new([vec![0f32; 300], vec![0f32; 300]]), 4000);
        assert!(shelf.take(&name(6)).is_none()); // more than half of the room
    }
}
