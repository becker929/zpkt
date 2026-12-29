//! Opens a project's plug-ins and runs them.
//!
//! `vst2` and `vst3` are the two kinds of plug-in, `plugin` is one of either with its saved settings, and `hosted` a
//! chain of devices. `crew` has a process for each chain of a render.
//!
//! `knobs` reads what a plug-in's knobs are called and show.
//!
//! `seat` is the process of one plug-in that stays open between renders, with copies of itself along the song, and
//! `serve` is what it is asked. `song` is what it shares with those copies.

pub mod book;
mod com;
pub mod compare;
pub mod crew;
pub mod hosted;
pub mod kept;
pub mod knobs;
mod line;
pub mod listening;
pub mod memory;

pub mod model;
pub mod plugin;
mod score;
pub mod seat;
mod serve;
mod shared;
pub mod song;
pub mod steps;
pub mod system;
pub mod vst2;
pub mod vst3;

pub use line::use_program;

/// A process that was started for plug-ins (`line::start`): `how` is what the program was called with. It answers once
/// nobody needs it any more.
pub fn serve(how: &str, racks: hosted::Racks) -> zpkt_base::Result<()> {
    match how {
        "--seat" => serve::serve(line::Line::of_this_process()?),
        "--knobs" => knobs::serve(&mut line::Line::of_this_process()?),
        "--chain" => crew::serve(&mut line::Line::of_this_process()?, racks),
        _ => return Err("this program is started by zpkt itself, with --seat, --chain or --knobs".into()),
    }
    // Some plug-ins crash while a process that held them is taken down.
    // SAFETY: nothing is left to do.
    unsafe { libc::_exit(0) }
}
