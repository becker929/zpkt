//! For tests/daw/test_rust_commands.py: `zpkt daw ...`, as far as this crate goes.

use zpkt_base::rig::Rig;
use zpkt_project::{args, commands};

fn main() {
    let argv: Vec<String> = std::env::args().skip(1).collect();
    let done = match (args::parse(&argv), Rig::now()) {
        (Err(stop), _) => stop.told(),
        (Ok(args), Ok(rig)) => commands::run(&rig, &args).expect("a command of this crate"),
        (_, Err(why)) => panic!("{why}"),
    };
    std::process::exit(done);
}
