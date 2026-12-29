//! A plug-in's process by itself, for today's Python and for tests. The `zpkt` program has the same one inside.

use std::process::ExitCode;

fn main() -> ExitCode {
    let how = std::env::args().nth(1).unwrap_or_default();
    match zpkt_host::serve(&how, &zpkt_host::hosted::no_racks) {
        Ok(()) => ExitCode::SUCCESS,
        Err(why) => {
            eprintln!("zpkt-seat: {why}");
            ExitCode::FAILURE
        }
    }
}
