//! `zpkt daw` in this program, with no Python (`ZPKT_DAW_RUST=on`). What works in Ableton Live, and what is not here yet,
//! is still Python's: `python::run` is the one way to it.

use zpkt_base::rig::Rig;
use zpkt_project::args::{self, Args};
use zpkt_project::commands::{self, Failed};
use zpkt_render::command::{self, Talk};
use zpkt_render::keeper;
use zpkt_words::shadow;

use crate::python;

/// Is `zpkt daw` done here? Until each part was tried on a Mac, somebody has to say so.
pub fn on() -> bool {
    let said = std::env::var("ZPKT_DAW_RUST").unwrap_or_default().to_lowercase();
    ["on", "1", "yes", "true"].contains(&said.as_str())
}

/// Do what was asked. Answers the code to end with.
pub fn run(argv: &[String]) -> i32 {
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
    let here = ["import", "list", "plan", "set", "trust", "status", "clean", "fast", "keep", "render"];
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
    let line = shadow::Line {
        command: args.command.clone(),
        project: args.text("project").unwrap_or_default().to_owned(),
        edit: args.texts("edit").to_vec(),
        vary: args.texts("vary").to_vec(),
        variant: args.texts("variant").to_vec(),
        prompt: args.texts("prompt").to_vec(),
        clear: args.yes("clear"),
        as_json: args.yes("json"),
        argv: argv.to_vec(),
    };
    shadow::beside(&line, || {
        commands::run(&rig, &args).unwrap_or_else(|| {
            let done = if args.command == "keep" { keeper::command(&rig, &args) } else { render(&rig, &args, argv) };
            done.unwrap_or_else(|why| {
                eprintln!("{}", why.0);
                1
            })
        })
    })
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
