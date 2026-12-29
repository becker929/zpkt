//! The homepage at "/", and zpkt's app behind these pages.
//!
//! **The homepage** is a studio's (contrib/studio): the chat first while it is on, then the app, the studio's pages, and the
//! projects of a report that it names. All that is a person's own stands in the studio's `studio.json`, and the looks in
//! `home.css`: the app in Python reads the same two files. Without a studio "/" leads to the chat, or to the app while the chat is off.
//!
//! **The app** (Ask, the desk, the studio's pages) is still Python. It is started when a person opens one of its pages, and not
//! before. It ends when nobody has used it for a while, and with this program.

use std::io::Read;
use std::net::{SocketAddr, TcpStream};
use std::os::fd::IntoRawFd;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicI32, Ordering};
use std::sync::{Arc, Mutex, PoisonError};
use std::time::{Duration, Instant, UNIX_EPOCH};

use serde::Deserialize;
use zpkt_base::rig::{self, Rig};
use zpkt_words::web::{App, Mount, Reply, Request};
use zpkt_words::{No, clock, py, rx};

// ---- the homepage -----------------------------------------------------------------------------------------------------

#[derive(Deserialize)]
struct Studio {
    report: Report,
    sites: Vec<Site>,
}

/// A page with tables of projects, and where it is served.
#[derive(Deserialize)]
struct Report {
    file: String,
    link: String,
}

/// One of the studio's pages.
#[derive(Deserialize)]
struct Site {
    prefix: String,
    title: String,
    about: String,
    /// The program behind it. A page without one is not shown.
    file: String,
}

/// A project of the report.
struct Project {
    name: String,
    daw: String,
    bpm: String,
    saved: String,
    what: String,
    maturity: Option<u32>,
    fit: String,
    note: String,
}

/// The studio's folder: beside ZPKT_STUDIO's file, or the one in the checkout that this program's environment is in.
fn studio(bin: Option<&Path>) -> Option<PathBuf> {
    let folder = match rig::env("ZPKT_STUDIO").map(|own| own.trim().to_owned()).filter(|own| !own.is_empty()) {
        Some(own) => rig::expanded(&own, &rig::env).parent()?.to_path_buf(),
        None => bin?.parent()?.parent()?.join("contrib/studio"),
    };
    folder.join("studio.json").is_file().then_some(folder)
}

/// `html.escape`.
fn e(text: &str) -> String {
    let text = text.replace('&', "&amp;").replace('<', "&lt;").replace('>', "&gt;");
    text.replace('"', "&quot;").replace('\'', "&#x27;")
}

/// What a cell of a table says. Only the common names of signs are known.
fn said(cell: &str) -> String {
    let plain = rx!("<[^>]+>").sub(cell, |_| String::new());
    let plain = rx!(r"&(?:#(\d+)|#[xX]([0-9a-fA-F]+)|(\w+));").sub(&plain, |hit| {
        let number =
            hit.get(1).and_then(|n| n.parse().ok()).or(hit.get(2).and_then(|n| u32::from_str_radix(n, 16).ok()));
        let sign = number.and_then(char::from_u32).or(match hit.get(3) {
            Some("amp") => Some('&'),
            Some("lt") => Some('<'),
            Some("gt") => Some('>'),
            Some("quot") => Some('"'),
            Some("apos") => Some('\''),
            Some("nbsp") => Some('\u{a0}'),
            Some("ndash") => Some('–'),
            Some("mdash") => Some('—'),
            Some("middot") => Some('·'),
            Some("times") => Some('×'),
            _ => None,
        });
        sign.map_or_else(|| hit.all().to_owned(), String::from)
    });
    plain.trim().to_owned()
}

/// The report's project tables, by section. Tables of another shape are left out.
fn projects(report: &str) -> Vec<(String, Vec<Project>)> {
    let headings = rx!(r"<h2>(.*?)</h2>").all(report);
    let mut out = Vec::new();
    for (n, heading) in headings.iter().enumerate() {
        let body = &report[heading.end()..headings.get(n + 1).map_or(report.len(), |next| next.start())];
        let cells = |row: &str, kind: &str| -> Vec<String> {
            let cell = zpkt_words::rx::Rx::new(format!(r"(?s)<{kind}[^>]*>(.*?)</{kind}>"));
            cell.all(row).iter().map(|hit| said(hit.at(1))).collect()
        };
        let rows: Vec<&str> = rx!(r"(?s)<tr>(.*?)</tr>").all(body).iter().map(|hit| hit.at(1)).collect();
        let Some((first, rows)) = rows.split_first() else { continue };
        let head = cells(first, "th");
        if !["Project", "Maturity"].iter().all(|name| head.iter().any(|own| own == name)) {
            continue;
        }
        let project = |row: &&str| {
            let cells = cells(row, "td");
            let of = |name: &str| head.iter().rposition(|own| own == name).and_then(|at| cells.get(at)).cloned();
            Project {
                name: of("Project").unwrap_or_else(|| "?".into()),
                daw: of("DAW").unwrap_or_default(),
                bpm: of("BPM").unwrap_or_default(),
                saved: of("Last saved").unwrap_or_default(),
                what: of("What is in it").or(of("What")).unwrap_or_default(),
                maturity: rx!(r"(\d+)%")
                    .find(&of("Maturity").unwrap_or_default())
                    .and_then(|hit| hit.at(1).parse().ok()),
                fit: of("Fit").unwrap_or_default(),
                note: of("Notes").unwrap_or_default(),
            }
        };
        let found: Vec<Project> = rows.iter().map(project).collect();
        if !found.is_empty() {
            out.push((said(heading.at(1)), found));
        }
    }
    out
}

fn row(project: &Project) -> String {
    let full = project.maturity.unwrap_or(0);
    let percent = project.maturity.map_or_else(|| "–".to_owned(), |percent| format!("{percent}%"));
    let with = |what: &str, unit: &str, before: bool| match (what.is_empty(), before) {
        (true, _) => String::new(),
        (false, true) => format!("{unit}{what}"),
        (false, false) => format!("{what}{unit}"),
    };
    let about = [
        project.daw.clone(),
        with(&project.bpm, " BPM", false),
        project.saved.clone(),
        with(&project.fit, "fit ", true),
    ];
    let about = about.into_iter().filter(|part| !part.is_empty()).collect::<Vec<_>>().join(" · ");
    let more = [("In it:", &project.what), ("Note:", &project.note)].into_iter().filter(|(_, text)| !text.is_empty());
    let more: String = more.map(|(name, text)| format!("<div><b>{name}</b> {}</div>", e(text))).collect();
    format!(
        "<details class=\"p{}\"><summary><div><div class=nm>{}</div><div class=mt>{}</div></div>\
         <div class=m>{percent}<div class=bar><i style=\"width:{full}%\"></i></div></div></summary>\
         <div class=more>{more}</div></details>",
        if full >= 100 { " done" } else { "" },
        e(&project.name),
        e(&about),
    )
}

fn page(studio: &Path, chat: bool) -> Result<String, No> {
    let read = |file: &str| std::fs::read_to_string(studio.join(file));
    let checkout = studio.parent().and_then(Path::parent).unwrap_or(studio);
    let Studio { report, sites } =
        serde_json::from_str(&read("studio.json")?).map_err(|why| No::Form(why.to_string()))?;
    let there = |site: &&Site| checkout.join(rig::expanded(&site.file, &rig::env)).is_file();
    let link = |site: &Site| {
        let (prefix, title, about) = (&site.prefix, e(&site.title), e(&site.about));
        format!("<a href=\"{prefix}/\">{title}<span>{about}</span></a>")
    };
    let pages: String = sites.iter().filter(there).map(link).collect();
    let chat = if chat {
        "<a class=chat href=\"/daw/chat\">Chat<span>Say a change, hear before and after</span></a>"
    } else {
        ""
    };
    let file = rig::expanded(&report.file, &rig::env);
    let text = std::fs::read(&file).map(|text| String::from_utf8_lossy(&text).into_owned());
    let sections = projects(text.as_deref().unwrap_or(""));
    let block = |(heading, items): &(String, Vec<Project>)| {
        let rows: String = items.iter().map(row).collect();
        format!("<h2>{}</h2><div class=list>{rows}</div>", e(heading))
    };
    let mut blocks: String = sections.iter().map(block).collect();
    if blocks.is_empty() {
        blocks = "<h2>Projects</h2><p class=mt>The music inventory report is not there.</p>".into();
    }
    let made = std::fs::metadata(&file).and_then(|made| made.modified()).ok();
    let made = made.and_then(|at| at.duration_since(UNIX_EPOCH).ok()).map(|at| clock::day(at.as_secs_f64()));
    let (made, link) = match made {
        Some(made) => (format!(" ({made})"), format!("<a href=\"{}\">full report</a>", report.link)),
        None => (String::new(), String::new()),
    };
    let css = read("home.css")?;
    Ok(format!(
        "<!doctype html><html lang=en><head><meta charset=utf-8>
<meta name=viewport content=\"width=device-width,initial-scale=1,maximum-scale=1\"><title>Studio · zpkt</title>
<style>{css}</style></head><body><main>
<h1>Studio <small>zpkt</small></h1>
<div class=go>{chat}<a href=\"/app/\">App<span>Desk · Song · Monitor</span></a><a href=\"/app/ask/\">Ask<span>Claude · \
         Gemini</span></a></div>
<h2>Pages</h2><div class=pages>{pages}</div>
{blocks}
<footer>Projects from the music inventory{made}. {link}</footer>
</main></body></html>"
    ))
}

/// What answers at "/". `bin`: the folder that this program is in.
pub fn mount(rig: &Rig, bin: Option<PathBuf>) -> Mount {
    let chat = rig.daw_chat;
    Box::new(move |asked: &Request| {
        if !asked.looks() {
            return Ok(Reply::new(405, "not allowed", "text/plain"));
        }
        match studio(bin.as_deref()) {
            Some(studio) => Ok(Reply::new(200, page(&studio, chat)?, "text/html; charset=utf-8")),
            None => Ok(Reply::go_to(if chat { "/daw/chat" } else { "/app/" })),
        }
    })
}

// ---- the app ----------------------------------------------------------------------------------------------------------

/// After so long without a question the app ends. An agent of Ask may work on for a while after its page is closed.
const IDLE: Duration = Duration::from_secs(30 * 60);
/// It takes a while until the app answers.
const STARTS: Duration = Duration::from_secs(60);

struct Runs {
    child: Option<Child>,
    /// Questions that are with it now. An open page of Ask is one.
    asks: isize,
    last: Instant,
}

/// zpkt's app, started when it is needed.
pub struct OnDemand {
    port: u16,
    /// What starts it, and what it is told. None: there is no Python here that may.
    starts: Option<(PathBuf, Vec<String>)>,
    idle: Duration,
    runs: Mutex<Runs>,
}

impl OnDemand {
    pub fn new(port: u16, starts: Option<(PathBuf, Vec<String>)>) -> Arc<OnDemand> {
        let idle = rig::env("ZPKT_APP_IDLE_S").and_then(|own| py::float(&own)).filter(|own| *own > 0.0);
        let idle = idle.map_or(IDLE, Duration::from_secs_f64);
        let runs = Mutex::new(Runs { child: None, asks: 0, last: Instant::now() });
        let all = Arc::new(OnDemand { port, starts, idle, runs });
        let own = all.clone();
        std::thread::spawn(move || {
            loop {
                std::thread::sleep((own.idle / 4).min(Duration::from_secs(15)));
                own.rest();
            }
        });
        all
    }

    fn runs(&self) -> std::sync::MutexGuard<'_, Runs> {
        self.runs.lock().unwrap_or_else(PoisonError::into_inner)
    }

    fn address(&self) -> SocketAddr {
        SocketAddr::from(([127, 0, 0, 1], self.port))
    }

    fn answers(&self) -> bool {
        TcpStream::connect_timeout(&self.address(), Duration::from_millis(500)).is_ok()
    }

    /// Nobody asks it any more: it ends.
    fn rest(&self) {
        let mut runs = self.runs();
        if runs.asks == 0 && runs.last.elapsed() >= self.idle {
            end(runs.child.take());
        }
    }

    /// End the app, if it was started here.
    pub fn end(&self) {
        end(self.runs().child.take());
    }
}

/// As ctrl-C does it: so it can put its things away.
fn end(child: Option<Child>) {
    let Some(mut child) = child else { return };
    // SAFETY: a signal to a child of this process that was not waited for yet.
    unsafe {
        libc::kill(child.id() as libc::pid_t, libc::SIGINT);
    }
    let began = Instant::now();
    while began.elapsed() < Duration::from_secs(8) {
        if !matches!(child.try_wait(), Ok(None)) {
            return;
        }
        std::thread::sleep(Duration::from_millis(50));
    }
    let _ = child.kill(); // it may have ended just now
    let _ = child.wait();
}

impl App for OnDemand {
    fn at(&self, visit: bool) -> Result<SocketAddr, String> {
        if self.answers() {
            return Ok(self.address());
        }
        if !visit {
            return Err("zpkt's app is not running, and this is the app's to answer. Open its page again".into());
        }
        let mut runs = self.runs(); // who comes meanwhile waits here too
        if self.answers() {
            return Ok(self.address());
        }
        let Some((program, words)) = &self.starts else {
            return Err("This page is still made in Python, and there is none here that zpkt may start".into());
        };
        end(runs.child.take());
        let made = Command::new(program).args(words).stdin(Stdio::null()).spawn();
        let mut child = made.map_err(|why| format!("zpkt's app does not start: {why}"))?;
        let began = Instant::now();
        while began.elapsed() < STARTS {
            if self.answers() {
                (runs.child, runs.last) = (Some(child), Instant::now());
                return Ok(self.address());
            }
            if let Ok(Some(code)) = child.try_wait() {
                return Err(format!(
                    "zpkt's app ended while it started ({code}). What it said is in the log of these pages"
                ));
            }
            std::thread::sleep(Duration::from_millis(100));
        }
        end(Some(child));
        Err("zpkt's app took too long to start".into())
    }

    fn busy(&self, more: isize) {
        let mut runs = self.runs();
        runs.asks += more;
        runs.last = Instant::now();
    }
}

/// The server holds one, and who ends it another.
pub struct Shared(pub Arc<OnDemand>);

impl App for Shared {
    fn at(&self, visit: bool) -> Result<SocketAddr, String> {
        self.0.at(visit)
    }

    fn busy(&self, more: isize) {
        self.0.busy(more);
    }
}

static BELL: AtomicI32 = AtomicI32::new(-1);

/// When this program is told to end (ctrl-C, or `kill`), what it started ends first.
pub fn end_together(app: Option<Arc<OnDemand>>) -> Result<(), No> {
    extern "C" fn rings(_signal: i32) {
        // SAFETY: `write` may be called in a signal's handler, and the byte is good for the call.
        unsafe {
            libc::write(BELL.load(Ordering::Relaxed), [1u8].as_ptr().cast(), 1);
        }
    }
    let (mut hears, bell) = std::io::pipe()?;
    BELL.store(bell.into_raw_fd(), Ordering::Relaxed); // open until the end of this program
    let rings: extern "C" fn(i32) = rings;
    for signal in [libc::SIGINT, libc::SIGTERM, libc::SIGHUP] {
        // SAFETY: the handler does nothing but write a byte.
        unsafe {
            libc::signal(signal, rings as libc::sighandler_t);
        }
    }
    std::thread::spawn(move || {
        let _ = hears.read(&mut [0u8]);
        crate::offline::end_all();
        if let Some(app) = app {
            app.end();
        }
        std::process::exit(0);
    });
    Ok(())
}
