//! `zpkt daw` in this program, with no Python. What works in Ableton Live, and what is not here yet, is still Python's:
//! `python::run` is the one way to it. `ZPKT_DAW_RUST=off` leaves all of it to Python.

use std::ffi::OsString;

use zpkt_base::rig::Rig;
use zpkt_project::args::{self, Args};
use zpkt_project::commands::{self, Failed};
use zpkt_render::command::{self, Talk};
use zpkt_render::keeper;
use zpkt_words::shadow;

use crate::python;

/// Is `zpkt daw` done here?
pub fn on() -> bool {
    let said = std::env::var("ZPKT_DAW_RUST").unwrap_or_default().to_lowercase();
    !["off", "0", "no", "false"].contains(&said.as_str())
}

/// Do what was asked. Answers the code to end with.
pub fn run(argv: &[String]) -> i32 {
    if argv.first().is_some_and(|name| !name.starts_with('-') && !args::knows(name)) && python::there() {
        return python::run(["daw".to_owned()].iter().chain(argv)); // a newer command, or a slip: Python says which
    }
    let args = match args::parse(argv) {
        Ok(args) => args,
        Err(stop) => return stop.told(),
    };
    let queue = args.command == "queue" && args.text("verb") == Some("work");
    if (["check", "lab"].contains(&args.command.as_str()) || queue) && !args.yes("ableton_live") {
        let name = &args.command;
        eprintln!("`zpkt daw {name}` works in Ableton Live, so it runs only with --ableton-live on the line.");
        return 1;
    }
    let here = ["import", "list", "plan", "set", "trust", "status", "clean", "fast", "keep", "render", "say", "round"];
    if !here.contains(&args.command.as_str()) || args.command == "render" && command::goes_to_live(&args) {
        return python::run(["daw".to_owned()].iter().chain(argv));
    }
    let rig = match Rig::now() {
        Ok(rig) => rig,
        Err(why) => {
            eprintln!("{why}");
            return 1;
        }
    };
    shadow::beside(&shadow::Line::of(&args, argv), || {
        commands::run(&rig, &args).unwrap_or_else(|| match args.command.as_str() {
            "say" => zpkt_words::commands::say(&rig, &args, |argv| match args::parse(argv) {
                Ok(args) => told(render(&rig, &args, argv)),
                Err(stop) => stop.told(),
            }),
            "round" => zpkt_words::rounds::round(&rig, &args),
            "keep" => told(keeper::command(&rig, &args)),
            _ => told(render(&rig, &args, argv)),
        })
    })
}

fn told(done: Result<i32, Failed>) -> i32 {
    done.unwrap_or_else(|why| {
        eprintln!("{}", why.0);
        1
    })
}

/// The pages for a person's answers, at this port, until ctrl-C. What has no page here goes on to zpkt's app, where its
/// port is named: `zpkt pages 8985 8986`.
pub fn pages(words: &[OsString]) -> i32 {
    let ports: Option<Vec<u16>> = words.iter().map(|word| word.to_str()?.parse().ok()).collect();
    let Some([port, app @ ..]) = ports.as_deref().filter(|ports| (1..=2).contains(&ports.len())) else {
        eprintln!("usage: zpkt pages PORT [PORT_OF_THE_APP]");
        return 2;
    };
    let app = app.first().map(|app| std::net::SocketAddr::from(([127, 0, 0, 1], *app)));
    match zpkt_words::commands::serve(*port, app, Vec::new()) {
        Ok(()) => 0,
        Err(why) => {
            eprintln!("{why}");
            1
        }
    }
}

/// A render, by the process that keeps the plug-ins open when there is one.
fn render(rig: &Rig, args: &Args, argv: &[String]) -> Result<i32, Failed> {
    if !command::alone(args) {
        if let Err(why) = keeper::start(rig) {
            eprintln!("{why}. Rendering without it.");
        }
        if let Some(code) = keeper::ask(rig, argv) {
            return Ok(code);
        }
    }
    command::render(rig, args, &Talk::here(), None)
}
