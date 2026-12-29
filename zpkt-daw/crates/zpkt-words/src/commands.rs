//! What the `zpkt` program asks of this crate: `zpkt daw say`, shadow mode around the other commands, and the pages.

use std::io::Write;
use std::net::SocketAddr;
use std::time::Instant;

use serde_json::Value;
use zpkt_base::rig::Rig;
use zpkt_project::args::Args;
use zpkt_project::commands::current_as;

use crate::no::No;
use crate::say::Ask;
use crate::shadow::{Line, joined};
use crate::web::Server;
use crate::{model, pages, py, rounds, say, say_several, web};

/// The port that the pages have always been at.
pub const PORT: u16 = 8985;

impl Line {
    /// The command line that `argv` says, as `args` reads it.
    pub fn of(args: &Args, argv: &[String]) -> Line {
        let texts = |name: &str| args.texts(name).to_vec();
        Line {
            command: args.command.clone(),
            project: args.text("project").unwrap_or_default().to_owned(),
            edit: texts("edit"),
            vary: texts("vary"),
            variant: texts("variant"),
            prompt: texts("prompt"),
            clear: args.yes("clear"),
            as_json: args.yes("as_json"),
            argv: argv.to_vec(),
        }
    }
}

/// `zpkt daw say`: an edit in plain words, understood by a small model, printed as edit lines, and rendered as a variant by
/// `render`, which is handed a command line and answers its code.
pub fn say(rig: &Rig, args: &Args, render: impl FnOnce(&[String]) -> i32) -> i32 {
    said(rig, args, render).unwrap_or_else(|why| {
        eprintln!("{why}");
        1
    })
}

fn said(rig: &Rig, args: &Args, render: impl FnOnce(&[String]) -> i32) -> Result<i32, No> {
    let key = args.text("project").unwrap_or_default();
    let project = current_as(rig, key, &|line| println!("{line}")).map_err(|why| No::Project(why.0))?;
    let (began, words) = (Instant::now(), args.texts("words").join(" "));
    let own = args.text("model").unwrap_or_default();
    let asks = model::the_rigs(rig, own, args.text("device").unwrap_or_default(), 60.0)?;
    let asks = |ask: &Ask, form: &Value| asks(ask, form);
    let first = if own.is_empty() { model::form(rig, &asks, "")? } else { rig.edit_model_prompt.clone() };
    let mut out = std::io::stdout();
    let made = if first == say_several::FIRST {
        // what was not understood is said, and the rest is made
        let got = say_several::understood(&project, &words, &asks)?;
        for one in got.made.iter().filter(|one| !one.why.is_empty()) {
            writeln!(out, "left out: {}. {}", say_several::as_said(&one.edit), one.why)?;
        }
        for part in &got.open {
            writeln!(out, "open: {part}")?;
        }
        Some(got.lines()).filter(|lines| !lines.is_empty()).map_or_else(|| say_several::or_nothing(&got), Ok)?
    } else {
        say::understood(&project, &words, &asks, &first)?
    };
    let lines: String = made.iter().map(|line| format!("\n  {line}")).collect();
    writeln!(out, "understood in {:.2} s:{lines}", began.elapsed().as_secs_f64())?;
    let mut code = 0;
    if !args.yes("lines") {
        let mut argv = vec!["render".to_owned(), key.into(), "--variant".into(), made.join("; ")];
        argv.extend(args.texts("track").iter().flat_map(|name| ["--track".to_owned(), name.clone()]));
        argv.extend(args.number("hear").into_iter().flat_map(|beat| ["--hear".to_owned(), py::g(beat)]));
        argv.extend(args.yes("play").then(|| "--play".to_owned()));
        code = render(&argv);
    }
    if code == 0 {
        let asked = if rig.edit_model_shadow { vec!["--prompt", &words] } else { vec![] };
        let line = ["zpkt", "daw", "set", key].into_iter().chain(made.iter().map(String::as_str)).chain(asked);
        writeln!(out, "not kept. To keep it: {}", joined(line))?;
    }
    Ok(code)
}

/// Serve the pages of zpkt daw at a port of this machine, for good. `more`: pages of other crates. `app`: where zpkt's app
/// listens, for everything that has no page here.
pub fn serve(port: u16, app: Option<SocketAddr>, more: Vec<(&'static str, web::Mount)>) -> Result<(), No> {
    let door = web::open(port)?;
    println!("zpkt daw's pages: http://127.0.0.1:{port}/daw/examples");
    Ok(Server::new(mounts(app, more), app).serve(&door)?)
}

/// Every page there is here. The app has its own page of rounds, which can also ask Live.
pub fn mounts(app: Option<SocketAddr>, more: Vec<(&'static str, web::Mount)>) -> Vec<(&'static str, web::Mount)> {
    let rounds = if app.is_none() { rounds::mounts() } else { vec![] };
    pages::mounts().into_iter().chain(rounds).chain(more).collect()
}
