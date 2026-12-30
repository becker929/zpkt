//! What a plug-in's process hears and answers. `kept::KeptPlugin` is the other end, and so is `zpkt.daw.rust_host`.
//!
//! First it is told which plug-in to load (`blank`), and then the settings (`be`): so it can be started before anyone
//! has some. It answers `open`. After that each `ask` gets a `done`, until the line is over. `failed` is the last word.

use std::mem::ManuallyDrop;
use std::path::PathBuf;
use std::sync::atomic::Ordering::Relaxed;

use zpkt_base::json::{Value, json};
use zpkt_base::project::{get, number, text};
use zpkt_base::{Error, Result};

use crate::line::{Line, Silent, done, failed};
use crate::model::Sound;
use crate::plugin::Loaded;
use crate::seat::{ENDED, Seat, Trouble};
use crate::song::go_home;

pub fn serve(line: Line) -> ! {
    extern "C" fn ends(_signal: i32) {
        ENDED.store(true, Relaxed);
    }
    // SAFETY: the one does nothing but set a flag. The other is for who asks, who then lets go of the line.
    unsafe {
        let ends: extern "C" fn(i32) = ends;
        libc::signal(libc::SIGTERM, ends as libc::sighandler_t);
        libc::signal(libc::SIGINT, libc::SIG_IGN);
    }
    let line = Box::leak(Box::new(line)); // the copies of this process each let go of it
    let end = line.end();
    let said = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| served(line, end)));
    if ENDED.load(Relaxed) {
        go_home(); // it was told to: whatever went wrong since is no news
    }
    let why = match said {
        Ok(Ok(()) | Err(Trouble::Ended)) => go_home(),
        Ok(Err(Trouble::Stuck(why) | Trouble::Failed(Error(why)))) => why,
        Err(_) => "the plug-in's process gave up (what it said is above)".into(),
    };
    let _ = line.say(failed(why), None);
    go_home() // some plug-ins crash while a process that held them is taken down
}

fn served(line: &mut Line, end: i32) -> std::result::Result<(), Trouble> {
    let ended = || ENDED.load(Relaxed);
    let Ok((first, _)) = line.hear(ended) else { return Ok(()) };
    let blank = get(&first, "blank");
    let (rate, cores) = (number(blank, "rate") as u32, number(blank, "cores") as usize);
    let loaded = Loaded::new(get(blank, "device"), rate).ok(); // the seat tries once more, and says why it cannot be
    let Ok((second, _)) = line.hear(ended) else { return Ok(()) };
    let be = get(&second, "be");
    let book = get(be, "book").as_str().map(PathBuf::from);
    let seat = Seat::new(get(be, "device").clone(), text(be, "blobs").into(), rate, cores, book, loaded)?;
    let mut held = Held(ManuallyDrop::new(seat));
    let seat = &mut *held.0;
    // SAFETY: only a copy calls it, which never uses the line again.
    seat.in_copy = Box::new(move || unsafe {
        libc::close(end);
    });
    let known = json!({"delay": seat.fx.delay, "instrument": seat.fx.is_instrument, "name": seat.fx.name});
    if line.say(json!({"open": known}), None).is_err() {
        return Ok(());
    }
    loop {
        let (said, sound) = match line.hear(ended) {
            Ok(heard) => heard,
            Err(Silent::Over | Silent::Woken) => return Ok(()),
        };
        let (made, sound) = answer(seat, text(&said, "ask"), get(&said, "what"), sound.as_ref())?;
        if line.say(done(made), sound.as_ref()).is_err() {
            return Ok(());
        }
        seat.tidy()?; // who asked has gone on by now
    }
}

/// The seat until its process ends, however that comes. The plug-in is not taken down: some crash then.
struct Held(ManuallyDrop<Seat>);

impl Drop for Held {
    fn drop(&mut self) {
        self.0.close();
    }
}

fn answer(
    seat: &mut Seat,
    word: &str,
    what: &Value,
    sound: Option<&Sound>,
) -> std::result::Result<(Value, Option<Sound>), Trouble> {
    fn read<T: serde::de::DeserializeOwned>(what: &Value) -> Result<T> {
        Ok(serde_json::from_value(what.clone())?)
    }
    let made = match word {
        "shape" => {
            let (shape, most): (_, usize) = read(what)?;
            seat.shape(shape, most)?.to_vec().into()
        }
        "run" => seat.run(&read(what)?)?.into(),
        "check" => seat.check(what.as_bool().unwrap_or(true))?.into(),
        "listen" => {
            let made = seat.listen(&read(what)?, sound)?;
            return Ok((Value::Null, made));
        }
        "hush" => {
            seat.hush()?;
            Value::Null
        }
        "cold" => seat.cold().into(),
        "keep" => seat.keep(read(what)?).into(),
        "thin" => seat.thin(read(what)?).into(),
        "accept" => seat.accept().map_or(Value::Null, Value::Object),
        _ => return Err(Error(format!("the plug-in's process knows no {word}")).into()),
    };
    Ok((made, None))
}
