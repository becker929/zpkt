//! The `zpkt` command.
//!
//! All of `zpkt daw` that needs no Live is done here (`daw`). The rest is done by the Python beside this program. With
//! `ZPKT_DAW_RUST=off` that is `zpkt daw` too. Only `zpkt daw render` starts no Python then: it asks the one that keeps the
//! plug-ins open (`zpkt.daw.keep`).

mod daw;
mod door;
mod python;
mod settings;

use std::ffi::OsString;
use std::process::exit;

fn main() {
    let args: Vec<OsString> = std::env::args_os().skip(1).collect();
    if let Some(how @ ("--seat" | "--chain" | "--knobs")) = args.first().and_then(|first| first.to_str()) {
        // This program was started for a plug-in, by itself.
        if let Err(why) = zpkt_host::serve(how, &zpkt_render::rack::open) {
            eprintln!("{why}");
        }
        exit(1);
    }
    if args.first().is_some_and(|first| first == "--edited") {
        exit(daw::edited()); // Python asks for a project with edits in it (`zpkt.daw.in_rust`)
    }
    if args.first().is_some_and(|first| first == "pages") {
        exit(daw::pages(&args[1..]));
    }
    if daw::on()
        && let Some(argv) = for_the_daw(&args)
    {
        exit(daw::run(&argv));
    }
    if let (Some(bin), Some(argv)) = (python::beside(), for_the_door(&args))
        && let Some(code) = door::ask(&bin, &argv)
    {
        exit(code);
    }
    exit(python::run(&args));
}

/// What `zpkt daw` is told.
fn for_the_daw(args: &[OsString]) -> Option<Vec<String>> {
    let words: Vec<String> = args.iter().map(|word| word.to_str().map(str::to_owned)).collect::<Option<_>>()?;
    let [daw, argv @ ..] = words.as_slice() else { return None };
    (daw == "daw").then(|| argv.to_vec())
}

/// What `zpkt daw` is told, where that is a render that may go to the door. Help is Python's to print.
fn for_the_door(args: &[OsString]) -> Option<Vec<String>> {
    let argv = for_the_daw(args)?;
    let render = argv.first().is_some_and(|command| command == "render");
    (render && !argv.iter().any(|word| word == "-h" || word == "--help")).then_some(argv)
}

#[cfg(test)]
mod tests {
    use super::for_the_door;

    fn door(line: &str) -> Option<Vec<String>> {
        for_the_door(&line.split(' ').map(Into::into).collect::<Vec<_>>())
    }

    #[test]
    fn only_a_render_goes_to_the_door() {
        assert_eq!(door("daw render song --end 32").unwrap(), ["render", "song", "--end", "32"]);
        for line in ["daw", "daw status", "audio render song", "daw render -h", "daw render song --help", "render"] {
            assert_eq!(door(line), None, "{line}");
        }
    }
}
