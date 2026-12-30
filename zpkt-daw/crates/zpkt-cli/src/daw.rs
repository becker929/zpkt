//! `zpkt daw` in this program, with no Python. What works in Ableton Live, and what is not here yet, is still Python's:
//! `python::run` is the one way to it. `ZPKT_DAW_RUST=off` leaves all of it to Python.

use std::ffi::OsString;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex, PoisonError};

use serde_json::json;
use zpkt_base::project::{list, text};
use zpkt_base::rig::Rig;
use zpkt_base::{Project, Value};
use zpkt_chat::home::{self, OnDemand, Shared};
use zpkt_project::args::{self, Args};
use zpkt_project::commands::{self, Failed};
use zpkt_project::{edits, renders, runs, versions};
use zpkt_render::command::{self, Talk};
use zpkt_render::keeper;
use zpkt_words::hear::{self, Rendered};
use zpkt_words::parts;
use zpkt_words::{No, shadow, web};

use crate::python;

const RUST_COMMANDS: &[&str] = &[
    "new", "import", "list", "plan", "set", "trust", "status", "clean", "fast", "keep", "render", "say", "round",
    "save", "versions", "open", "compare", "export", "renders", "knobs", "hear", "parts",
];

/// Returns true unless the `ZPKT_DAW_RUST` value explicitly disables the Rust CLI.
fn is_rust_daw_enabled(raw: &str) -> bool {
    !["off", "0", "no", "false"].contains(&raw.to_lowercase().as_str())
}

/// Returns true if the command requires `--ableton-live` and that flag was not supplied.
fn needs_ableton_live_flag(command: &str, verb: Option<&str>, ableton_live: bool) -> bool {
    let queue = command == "queue" && verb == Some("work");
    (["check", "lab"].contains(&command) || queue) && !ableton_live
}

/// Decides whether `zpkt daw <command>` should execute in Rust rather than delegating to Python.
fn should_run_in_rust(command: &str, has_python: bool, daw_chat_rust: bool, goes_to_live: bool) -> bool {
    let chat = command == "chat" && (!has_python || daw_chat_rust);
    (RUST_COMMANDS.contains(&command) || chat) && !(command == "render" && goes_to_live)
}

/// Parses `zpkt pages PORT [PORT_FOR_THE_APP]` arguments.
fn parse_pages_ports(words: &[OsString]) -> Option<(u16, Option<u16>)> {
    let ports: Option<Vec<u16>> = words.iter().map(|word| word.to_str()?.parse().ok()).collect();
    match ports.as_deref() {
        Some([port]) => Some((*port, None)),
        Some([port, app]) => Some((*port, Some(*app))),
        _ => None,
    }
}

/// Formats one side of the `zpkt daw compare` diff summary.
fn format_diff_section(version: &str, lines: &[String]) -> String {
    let joined: String = lines.iter().map(|line| format!("\n  {line}")).collect();
    format!("only in {version}:{}", if joined.is_empty() { " nothing" } else { &joined })
}

/// Builds the `render` argument vector for one version in `compare`.
fn build_compare_render_argv(key: &str, version: &str) -> Vec<String> {
    let mut argv = vec!["render".to_owned(), key.to_owned()];
    if version != versions::NOW {
        argv.extend(["--version".to_owned(), version.to_owned()]);
    }
    argv
}

/// Builds the `render` argument vector used by `stems`.
fn build_stems_argv(key: &str, tracks: &[String], tried: &str, beats: (f64, f64), into: &Path) -> Vec<String> {
    let (start, end, folder) = (beats.0.to_string(), beats.1.to_string(), into.to_string_lossy());
    let mut argv: Vec<String> =
        ["render", key, "--into", &folder, "--start", &start, "--end", &end, "--rest", "--json"]
            .map(str::to_owned)
            .into();
    argv.extend(tracks.iter().map(|name| format!("--track={name}")));
    if !tried.is_empty() {
        argv.push(format!("--variant={tried}"));
    }
    argv
}

/// Parses JSON stdout/stderr from a stems render invocation into `Rendered`.
fn parse_stems_output(said: &str, wrong: &str, code: i32, tracks: &[String], tried: &str) -> Result<Rendered, String> {
    let answer: serde_json::Value = serde_json::from_str(said).unwrap_or_default();
    let file = |name: &str| if tried.is_empty() { name.to_owned() } else { format!("{name} [{tried}]") };
    let files: Option<Vec<PathBuf>> =
        tracks.iter().map(|name| answer["files"][file(name)]["file"].as_str().map(PathBuf::from)).collect();
    match files {
        Some(files) if code == 0 => {
            let left_out = answer["left_out"].as_object().map(|out| out.keys().cloned().collect()).unwrap_or_default();
            Ok(Rendered { files, left_out })
        }
        _ if wrong.trim().is_empty() => Err("the song could not be rendered".into()),
        _ => Err(wrong.trim().to_owned()),
    }
}

/// Is `zpkt daw` done here?
pub fn on() -> bool {
    is_rust_daw_enabled(&std::env::var("ZPKT_DAW_RUST").unwrap_or_default())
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
    if needs_ableton_live_flag(&args.command, args.text("verb"), args.yes("ableton_live")) {
        let name = &args.command;
        eprintln!("`zpkt daw {name}` works in Ableton Live, so it runs only with --ableton-live on the line.");
        return 1;
    }
    // The chat gets new kinds of edits in Python first, so that one answers wherever it can be started and nobody chose.
    let daw_chat_rust = args.command == "chat" && Rig::now().is_ok_and(|rig| rig.daw_chat_rust);
    let goes_to_live = args.command == "render" && command::goes_to_live(&args);
    if !should_run_in_rust(&args.command, python::there(), daw_chat_rust, goes_to_live) {
        return python::run(["daw".to_owned()].iter().chain(argv));
    }
    let rig = match Rig::now() {
        Ok(rig) => rig,
        Err(why) => {
            eprintln!("{why}");
            return 1;
        }
    };
    zpkt_render::knobs::teach(&rig); // an edit may name a plug-in's knob
    shadow::beside(&shadow::Line::of(&args, argv), || {
        commands::run(&rig, &args).unwrap_or_else(|| match args.command.as_str() {
            "say" => zpkt_words::commands::say(&rig, &args, |argv| match args::parse(argv) {
                Ok(args) => told(render(&rig, &args, argv)),
                Err(stop) => stop.told(),
            }),
            "chat" => zpkt_chat::cli::run(&rig, &args),
            "round" => zpkt_words::rounds::round(&rig, &args),
            "keep" => told(keeper::command(&rig, &args)),
            "knobs" => told(zpkt_render::knobs::command(&rig, &args, &Talk::here())),
            "compare" => told(compare(&rig, &args)),
            "export" => told(export(&rig, &args)),
            "hear" => {
                let key = args.text("project").unwrap_or_default();
                hear::command(&rig, &args, &mut |tracks, beats, into| stems(&rig, key, tracks, &[], beats, into))
            }
            "parts" => {
                let key = args.text("project").unwrap_or_default();
                parts::command(&rig, &args, &mut |tracks, tried, beats, into| {
                    stems(&rig, key, tracks, tried, beats, into)
                })
            }
            _ => told(render(&rig, &args, argv)),
        })
    })
}

/// `{"dir", "data", "lines"}` on the standard input: the project's data with these edits made and the lines as they
/// are kept, as `{"data", "lines"}`, or `{"failed"}` with why not. Nothing is saved.
pub fn edited() -> i32 {
    let made = || -> zpkt_base::Result<Value> {
        let mut asked: Value = serde_json::from_reader(std::io::stdin().lock())?;
        let mut song = Project { dir: text(&asked, "dir").into(), data: asked["data"].take() };
        zpkt_render::knobs::teach(&Rig::now()?);
        let lines = list(&asked, "lines").iter().filter_map(Value::as_str);
        let made: Vec<String> = lines.map(|line| edits::change(&mut song, line)).collect::<zpkt_base::Result<_>>()?;
        Ok(json!({"data": song.data, "lines": made}))
    };
    println!("{}", made().unwrap_or_else(|why| json!({"failed": why.0})));
    0
}

fn told(done: Result<i32, Failed>) -> i32 {
    done.unwrap_or_else(|why| {
        eprintln!("{}", why.0);
        1
    })
}

/// The pages of zpkt daw at this port, until ctrl-C: the chat, the listening rounds, the pages for a person's answers, and the
/// homepage. The other pages are those of zpkt's app, which is Python. Where a port is named for it (`zpkt pages 8985 8988`), it
/// is started there when a person opens one of them, and not before (`zpkt_chat::home`).
pub fn pages(words: &[OsString]) -> i32 {
    let Some((port, app)) = parse_pages_ports(words) else {
        eprintln!("usage: zpkt pages PORT [PORT_FOR_THE_APP]");
        return 2;
    };
    served(port, app).unwrap_or_else(|why| {
        eprintln!("{why}");
        1
    })
}

fn served(port: u16, app: Option<u16>) -> Result<i32, No> {
    let (rig, bin) = (Rig::now()?, python::beside());
    zpkt_render::knobs::teach(&rig); // the chat may turn a plug-in's knob
    let door = web::open(port)?;
    let app = app.map(|port| {
        let words = ["-P", "-m", "zpkt.cli", "app", "--with-parent", "--port"].map(str::to_owned);
        let words = words.into_iter().chain([port.to_string()]).collect();
        let python = bin.as_ref().map(|bin| bin.join("python")).filter(|_| python::there());
        OnDemand::new(port, python.map(|python| (python, words)))
    });
    home::end_together(app.clone())?;
    println!("zpkt's pages: http://127.0.0.1:{}/", door.local_addr()?.port());
    let mounts = zpkt_words::commands::mounts(zpkt_chat::page::mounts(&rig));
    let app = app.map(|app| Box::new(Shared(app)) as Box<dyn web::App>);
    web::Server::new(mounts, Some(home::mount(&rig, bin)), app).serve(&door)?;
    Ok(0)
}

/// Two renders, one after the other: what they share is made once, because it is in the cache.
fn compare(rig: &Rig, args: &Args) -> Result<i32, Failed> {
    let key = args.text("project").unwrap_or_default();
    let song = runs::find(rig, key).map_err(|why| Failed(why.to_string()))?;
    let both = [args.text("version").unwrap_or_default(), args.text("other").unwrap_or(versions::NOW)];
    let made = |version: &str| match version {
        versions::NOW => commands::current(rig, key),
        version => Ok(versions::taken(&song, version)?.project),
    };
    let differs = versions::differs(&made(both[0])?, &made(both[1])?);
    let talk = Talk::here();
    for (version, lines) in both.iter().zip(differs) {
        (talk.out)(&format_diff_section(version, &lines));
    }
    for version in both {
        let argv = build_compare_render_argv(key, version);
        let code = args::parse(&argv).map_or_else(|stop| Ok(stop.told()), |args| render(rig, &args, &argv))?;
        if code != 0 {
            return Ok(code);
        }
    }
    Ok(0)
}

/// The whole song, made whole, as a file that stays.
fn export(rig: &Rig, args: &Args) -> Result<i32, Failed> {
    let key = args.text("project").unwrap_or_default();
    let song = runs::find(rig, key).map_err(|why| Failed(why.to_string()))?;
    let version = args.text("version").filter(|version| !version.is_empty());
    let name = match version.filter(|version| *version != versions::NOW) {
        Some(version) => match versions::taken(&song, version)?.row["name"].as_str() {
            Some(name) if !name.is_empty() => name.to_owned(),
            _ => format!("version {version}"),
        },
        None => String::new(),
    };
    let to = renders::export_to(&song, args.text("file"), &name)?.to_string_lossy().into_owned();
    let rate = args.whole("rate").unwrap_or(44100).to_string();
    let mut argv: Vec<String> = ["render", key, "--to", &to, "--rate", &rate].map(str::to_owned).into();
    if let Some(version) = version {
        argv.extend(["--version".to_owned(), version.to_owned()]);
    }
    args::parse(&argv).map_or_else(|stop| Ok(stop.told()), |args| command::render(rig, &args, &Talk::here(), None))
}

/// These tracks from a beat to a beat, each as a file in this folder: what a question about the sound measures. `tried` are
/// edits that only this render has.
fn stems(
    rig: &Rig,
    key: &str,
    tracks: &[String],
    tried: &[String],
    beats: (f64, f64),
    into: &Path,
) -> Result<Rendered, String> {
    let tried = tried.join("; ");
    let argv = build_stems_argv(key, tracks, &tried, beats, into);
    let args = args::parse(&argv).map_err(|_| "a track's name can't be read".to_owned())?;
    let (mut said, mut wrong) = (String::new(), String::new());
    if let Err(why) = keeper::start(rig) {
        eprintln!("{why}. Rendering without it.");
    }
    let kept =
        keeper::ask_for(rig, &argv, &mut |error, text| if error { &mut wrong } else { &mut said }.push_str(text));
    let code = match kept {
        Some(code) => code,
        None => {
            let lines = Arc::new(Mutex::new(String::new()));
            let heard = lines.clone();
            let out = move |line: &str| heard.lock().unwrap_or_else(PoisonError::into_inner).push_str(line);
            let talk = Talk { out: Arc::new(out), err: Arc::new(|_| ()), events: false };
            let code = command::render(rig, &args, &talk, None).map_err(|why| why.0)?;
            said = std::mem::take(&mut *lines.lock().unwrap_or_else(PoisonError::into_inner));
            code
        }
    };
    parse_stems_output(&said, &wrong, code, tracks, &tried)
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn routing_ports_and_argv_helpers() {
        assert!(is_rust_daw_enabled(""));
        assert!(is_rust_daw_enabled("1"));
        assert!(!is_rust_daw_enabled("OFF"));
        assert!(!is_rust_daw_enabled("false"));

        assert!(needs_ableton_live_flag("check", None, false));
        assert!(needs_ableton_live_flag("queue", Some("work"), false));
        assert!(!needs_ableton_live_flag("queue", Some("list"), false));
        assert!(!needs_ableton_live_flag("check", None, true));

        assert!(should_run_in_rust("render", true, false, false));
        assert!(!should_run_in_rust("render", true, false, true));
        assert!(!should_run_in_rust("chat", true, false, false));
        assert!(should_run_in_rust("chat", true, true, false));
        assert!(should_run_in_rust("chat", false, false, false));

        let os = |s: &[&str]| s.iter().map(OsString::from).collect::<Vec<_>>();
        assert_eq!(parse_pages_ports(&os(&["8985"])), Some((8985, None)));
        assert_eq!(parse_pages_ports(&os(&["8985", "8988"])), Some((8985, Some(8988))));
        assert_eq!(parse_pages_ports(&os(&[])), None);
        assert_eq!(parse_pages_ports(&os(&["1", "2", "3"])), None);
        assert_eq!(parse_pages_ports(&os(&["nope"])), None);

        assert_eq!(format_diff_section("v1", &[]), "only in v1: nothing");
        assert_eq!(format_diff_section("v1", &["mute bass".into()]), "only in v1:\n  mute bass");
        assert_eq!(build_compare_render_argv("song", versions::NOW), vec!["render", "song"]);
        assert_eq!(build_compare_render_argv("song", "2"), vec!["render", "song", "--version", "2"]);
    }

    #[test]
    fn stems_argv_and_output_parsing() {
        let tracks = vec!["Bass".to_owned(), "Drums".to_owned()];
        let argv = build_stems_argv("song", &tracks, "", (0.0, 8.0), Path::new("/tmp/out"));
        assert!(argv.contains(&"--track=Bass".to_owned()));
        assert!(argv.contains(&"--track=Drums".to_owned()));
        assert!(!argv.iter().any(|arg| arg.starts_with("--variant=")));

        let varied_argv = build_stems_argv("song", &tracks, "Bass: unmute", (0.0, 8.0), Path::new("/tmp/out"));
        assert!(varied_argv.contains(&"--variant=Bass: unmute".to_owned()));

        let ok_json = r#"{"files":{"Bass":{"file":"/tmp/out/b.wav"},"Drums":{"file":"/tmp/out/d.wav"}},"left_out":{"Vox":"muted"}}"#;
        let rendered = parse_stems_output(ok_json, "", 0, &tracks, "").unwrap();
        assert_eq!(rendered.files, vec![PathBuf::from("/tmp/out/b.wav"), PathBuf::from("/tmp/out/d.wav")]);
        assert_eq!(rendered.left_out, vec!["Vox".to_owned()]);

        let varied_json = r#"{"files":{"Bass [Bass: unmute]":{"file":"/tmp/out/b.wav"},"Drums [Bass: unmute]":{"file":"/tmp/out/d.wav"}}}"#;
        let varied = parse_stems_output(varied_json, "", 0, &tracks, "Bass: unmute").unwrap();
        assert_eq!(varied.files, vec![PathBuf::from("/tmp/out/b.wav"), PathBuf::from("/tmp/out/d.wav")]);

        assert_eq!(parse_stems_output("{}", "  boom  ", 1, &tracks, "").err().as_deref(), Some("boom"));
        assert_eq!(
            parse_stems_output("{}", "", 1, &tracks, "").err().as_deref(),
            Some("the song could not be rendered")
        );
    }

    struct Rng(u64);
    impl Rng {
        fn next_u64(&mut self) -> u64 {
            let mut x = self.0;
            x ^= x << 13;
            x ^= x >> 7;
            x ^= x << 17;
            self.0 = x;
            x
        }
        fn range(&mut self, max: usize) -> usize {
            if max == 0 { 0 } else { (self.next_u64() as usize) % max }
        }
        fn coin(&mut self) -> bool {
            self.next_u64() & 1 == 1
        }
        fn text(&mut self, max_len: usize) -> String {
            const ALPHABET: &[u8] = b"abc0123456789_- /{}:\"[].";
            let len = self.range(max_len + 1);
            (0..len).map(|_| ALPHABET[self.range(ALPHABET.len())] as char).collect()
        }
    }

    #[test]
    fn fuzz_daw_pure_core() {
        let mut rng = Rng(0x6461_775f_6675_7a7a);
        for _ in 0..1000 {
            let s1 = rng.text(24);
            let s2 = rng.text(24);
            let _ = is_rust_daw_enabled(&s1);
            let _ = needs_ableton_live_flag(&s1, rng.coin().then_some(s2.as_str()), rng.coin());
            let _ = should_run_in_rust(&s1, rng.coin(), rng.coin(), rng.coin());
            let words: Vec<OsString> = (0..rng.range(4)).map(|_| OsString::from(rng.text(8))).collect();
            let _ = parse_pages_ports(&words);
            let _ = format_diff_section(&s1, std::slice::from_ref(&s2));
            let _ = build_compare_render_argv(&s1, &s2);
            let tracks = vec![s1.clone()];
            let _ = build_stems_argv(&s1, &tracks, &s2, (0.0, 4.0), Path::new("/tmp"));
            let _ = parse_stems_output(&s1, &s2, (rng.range(3) as i32) - 1, &tracks, &s2);
        }
    }
}
