//! `zpkt daw keep`: a process that stays between renders, with the plug-ins open (`zpkt.daw.keep`, which says more).
//!
//! A render looks for it and starts one where there is none, or in the place of one that is another program. One line of
//! JSON goes there, and a line comes back for each thing it says.

use std::collections::BTreeMap;
use std::io::{BufRead, BufReader, Write};
use std::os::fd::AsRawFd;
use std::os::unix::net::{UnixListener, UnixStream};
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicI32, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant, UNIX_EPOCH};

use zpkt_base::json::{Value, json, sha};
use zpkt_base::project::{list, number, text};
use zpkt_base::rig::Rig;
use zpkt_base::{Error, Result};
use zpkt_project::{args, runs};

use crate::command::{self, Talk};
use crate::house::{House, SEATS};
use crate::pool::{Pool, lock};
use crate::prover::Prover;
use crate::render::Say;
use crate::wav;

/// Without a render it ends by itself after so long.
const IDLE: Duration = Duration::from_secs(20 * 60);
/// An edit that takes longer to begin should say why.
const READY: Duration = Duration::from_millis(150);
/// Closing the plug-ins takes no longer.
const END: Duration = Duration::from_secs(20);

type Work = Box<dyn FnOnce() + Send>;

/// What a process that keeps the plug-ins open has beside a render.
pub struct Keeper {
    pub house: Arc<House>,
    pub prover: Prover,
    /// A line about what is done while nobody waits.
    pub say: Say,
    /// What nobody has to wait for, and who does it. None: nobody waits now, so it is done at once.
    later: Mutex<Option<Vec<Work>>>,
    after: Pool,
    /// What the render under way here has done so far, and when.
    reached: Mutex<Vec<(String, Instant)>>,
}

impl Keeper {
    pub fn new(cores: usize, book: PathBuf, say: Say) -> Arc<Keeper> {
        let house = House::new(cores, SEATS, Some(book), say.clone());
        let prover = Prover::new(house.clone());
        let after = Pool::new(1, "daw-later");
        Arc::new(Keeper { house, prover, say, later: Mutex::default(), after, reached: Mutex::default() })
    }

    /// Do this once who asked for the render has it.
    pub fn later(&self, work: impl FnOnce() + Send + 'static) {
        match lock(&self.later).as_mut() {
            Some(later) => later.push(Box::new(work)),
            None => self.after.submit(work),
        }
    }

    /// A render that somebody waits for begins.
    fn begins(&self) {
        *lock(&self.reached) = vec![(String::new(), Instant::now())];
        lock(&self.later).get_or_insert_default();
        wav::waited_for(true);
    }

    /// Who asked has the render.
    fn by_and_by(&self) {
        wav::waited_for(false);
        let later = lock(&self.later).take();
        later.into_iter().flatten().for_each(|work| self.after.submit(work));
    }

    /// The render that somebody waits for has got so far.
    pub fn reached(&self, what: &str) {
        lock(&self.reached).push((what.to_owned(), Instant::now()));
    }

    /// How long it took until the first plug-in could play for this render, in seconds. Where that was long, `say` which
    /// part of it was.
    pub fn got_ready(&self) -> f64 {
        let reached = std::mem::take(&mut *lock(&self.reached));
        let (Some((_, first)), Some((_, last))) = (reached.first(), reached.last()) else { return 0.0 };
        let took = last.duration_since(*first);
        if took > READY {
            let parts = reached.windows(2).map(|two| (two[1].1.duration_since(two[0].1).as_secs_f64(), &two[1].0));
            let long = parts.filter(|(long, _)| *long > 0.005).map(|(long, what)| format!("{long:.2} s {what}"));
            (self.say)(&format!("{:.2} s to get ready: {}", took.as_secs_f64(), long.collect::<Vec<_>>().join(", ")));
        }
        took.as_secs_f64()
    }
}

/// This program, as one name: a process that is another one makes way for it.
pub fn code() -> String {
    let file = std::env::current_exe().and_then(|exe| exe.canonicalize()).unwrap_or_default();
    let held = std::fs::metadata(&file).ok();
    let time = held.as_ref().and_then(|held| held.modified().ok()?.duration_since(UNIX_EPOCH).ok());
    let said = format!("{} {} {:?}", file.display(), held.map_or(0, |held| held.len()), time.unwrap_or_default());
    format!("rust {}", &sha(said.as_bytes())[..16])
}

/// The socket's path: short (a Mac allows 104 letters), the user's own, one for each data folder.
pub fn address(rig: &Rig) -> PathBuf {
    let home = rig.home();
    let home = home.canonicalize().unwrap_or(home);
    let name = &sha(home.to_string_lossy().as_bytes())[..12];
    // SAFETY: getuid only answers a number, and cannot fail.
    let user = unsafe { libc::getuid() };
    std::env::temp_dir().join(format!("zpkt-{user}-{name}.sock"))
}

/// Is it switched off (`ZPKT_DAW_KEEP`)?
fn off() -> bool {
    let said = std::env::var("ZPKT_DAW_KEEP").unwrap_or_default().to_lowercase();
    ["off", "0", "no", "false"].contains(&said.as_str())
}

fn cores() -> usize {
    std::thread::available_parallelism().map_or(4, usize::from).saturating_sub(2).max(1)
}

// ---- who keeps them ---------------------------------------------------------------------------------------------------

static ENDS: AtomicI32 = AtomicI32::new(-1);

extern "C" fn told_to_end(_signal: libc::c_int) {
    // SAFETY: `write` may be called where a signal is handled, and the other end of the pipe is open.
    unsafe { libc::write(ENDS.load(Ordering::SeqCst), b"x".as_ptr().cast(), 1) };
}

/// Ctrl-C and a request to end write to this, so that the plug-ins are closed all the same.
fn ends() -> Result<libc::c_int> {
    let mut both = [0; 2];
    // SAFETY: `both` has room for two numbers, and the handler does nothing but write.
    unsafe {
        if libc::pipe(both.as_mut_ptr()) != 0 {
            return Err(std::io::Error::last_os_error().into());
        }
        ENDS.store(both[1], Ordering::SeqCst);
        for side in both {
            libc::fcntl(side, libc::F_SETFD, libc::FD_CLOEXEC);
        }
        let handler = told_to_end as extern "C" fn(libc::c_int);
        for signal in [libc::SIGINT, libc::SIGTERM] {
            libc::signal(signal, handler as libc::sighandler_t);
        }
    }
    Ok(both[0])
}

/// Has anything come (`Some(true)`: at the door) in so long?
fn waits(door: &UnixListener, ends: libc::c_int, long: Duration) -> Option<bool> {
    let mut both = [door.as_raw_fd(), ends].map(|fd| libc::pollfd { fd, events: libc::POLLIN, revents: 0 });
    // SAFETY: `both` is two of them.
    let found = unsafe { libc::poll(both.as_mut_ptr(), 2, long.as_millis().min(60_000) as i32) };
    (found > 0).then(|| both[1].revents == 0)
}

fn answer(line: &UnixStream, word: &Value) {
    let _ = (&*line).write_all(format!("{word}\n").as_bytes()); // who asked may have gone
}

/// What the render prints, sent to who asked.
fn wire(line: &Arc<UnixStream>, events: bool) -> Talk {
    let to = |name: &'static str| -> Say {
        let line = line.clone();
        Arc::new(move |said: &str| answer(&line, &json!({ name: format!("{said}\n") })))
    };
    Talk { out: to("out"), err: to("err"), events }
}

/// Take renders until ctrl-C, one at a time. With `idle` it was started for a render that waits already (`start`), and
/// ends once nobody has asked for one for so long.
pub fn serve(rig: &Rig, many: Option<usize>, idle: Option<Duration>, say: Say) -> Result<()> {
    std::fs::create_dir_all(rig.home())?;
    let address = address(rig);
    if UnixStream::connect(&address).is_ok() {
        return Err("zpkt daw keep is running already".into());
    }
    let _ = std::fs::remove_file(&address);
    let door = {
        // SAFETY: it sets a number, and no other thread makes a file yet.
        let was = unsafe { libc::umask(0o177) }; // the user's alone
        let door = UnixListener::bind(&address);
        // SAFETY: as above.
        unsafe { libc::umask(was) };
        door?
    };
    let (mine, ends) = (code(), ends()?);
    let cores = many.unwrap_or_else(cores);
    let keeper = Keeper::new(cores, rig.home().join("plugins.json"), say.clone());
    let to = Arc::downgrade(&keeper);
    wav::stays(Some(Arc::new(move |work| {
        if let Some(keeper) = to.upgrade() {
            keeper.later(work);
        }
    })));
    runs::write_behind(true);
    say(&format!("keeping plug-ins open for zpkt daw render, {cores} cores; ctrl-C ends it"));
    if idle.is_none() {
        again(rig, &keeper);
    }
    let mut since = Instant::now();
    loop {
        match waits(&door, ends, idle.unwrap_or(Duration::from_secs(5)).min(Duration::from_secs(5))) {
            None => {
                keeper.house.ease();
                if idle.is_some_and(|idle| since.elapsed() > idle) {
                    break;
                }
            }
            Some(false) => {
                say("closing the plug-ins");
                break;
            }
            Some(true) => {
                let goes_on = door.accept().map_or(true, |(line, _)| serves(&keeper, line, &mine, idle.is_some()));
                keeper.by_and_by();
                since = Instant::now();
                if !goes_on {
                    break;
                }
            }
        }
    }
    keeper.prover.make_way();
    keeper.after.close();
    wav::finish();
    runs::write_behind(false);
    wav::stays(None);
    drop(door);
    let _ = std::fs::remove_file(&address);
    keeper.house.close();
    Ok(())
}

/// One call at the door. False: it was told to end.
fn serves(keeper: &Arc<Keeper>, line: UnixStream, mine: &str, started: bool) -> bool {
    let mut said = String::new();
    if BufReader::new(&line).read_line(&mut said).is_err() {
        return true;
    }
    let asked: Value = serde_json::from_str(&said).unwrap_or_default();
    if !asked["end"].is_null() && (asked["end"] == "now" || started) {
        answer(&line, &json!({"exit": 0, "pid": std::process::id()}));
        return false;
    }
    if asked["code"] != mine {
        answer(&line, &json!({ "other": mine }));
        return true;
    }
    if asked["is"] == true {
        answer(&line, &json!({"exit": 0}));
        return true;
    }
    let began = Instant::now();
    let argv: Vec<String> = list(&asked, "argv").iter().filter_map(|word| word.as_str().map(str::to_owned)).collect();
    let line = Arc::new(line);
    keeper.begins();
    let env = |name: &str| asked["env"][name].as_str().map(str::to_owned).or_else(|| std::env::var(name).ok());
    let talk = wire(&line, command::said(&|name| asked["env"][name].as_str().map(str::to_owned)));
    // One that fails in a way that nobody thought of ends that render, and not this process.
    let done = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
        Rig::load(&env).map_or_else(
            |why| {
                (talk.err)(&why.to_string());
                Some(1)
            },
            |rig| does(&rig, keeper, &argv, Path::new(text(&asked, "cwd")), &talk),
        )
    }));
    let code = done.unwrap_or_else(|_| {
        (talk.err)("the render failed in a way that zpkt does not know");
        Some(1)
    });
    let Some(code) = code else {
        answer(&line, &json!({"yours": format!("zpkt daw {}", argv.first().map_or("", String::as_str))}));
        return true;
    };
    answer(&line, &json!({ "exit": code }));
    if code == 0
        && argv[0] == "render"
        && !argv.iter().any(|word| word.starts_with("--into"))
        && let Ok(rig) = Rig::load(&env)
    {
        let last = json!({"cwd": asked["cwd"], "argv": argv}).to_string();
        keeper.later(move || drop(std::fs::write(rig.home().join("kept-last.json"), last)));
    }
    (keeper.say)(&format!("{:.2} s  {}", began.elapsed().as_secs_f64(), argv.join(" ")));
    true
}

/// Do a command here. None: it is none that this process does.
fn does(rig: &Rig, keeper: &Arc<Keeper>, argv: &[String], cwd: &Path, talk: &Talk) -> Option<i32> {
    let mut args = args::parse(argv).ok()?;
    match args.command.as_str() {
        "render" if !command::alone(&args) => {
            command::named_from(rig, cwd, &mut args);
            Some(command::render(rig, &args, talk, Some(keeper)).unwrap_or_else(|why| {
                (talk.err)(&why.0);
                1
            }))
        }
        "keep" if args.yes("check") => match keeper.house.check() {
            Ok(found) if found.is_empty() => {
                (talk.out)(NOTHING);
                Some(0)
            }
            Ok(found) => {
                found.iter().for_each(|line| (talk.out)(line));
                Some(0)
            }
            Err(why) => {
                (talk.err)(&why.to_string());
                Some(1)
            }
        },
        _ => None,
    }
}

const NOTHING: &str = "no plug-in is open: start `zpkt daw keep` and render something with it";

/// Render again what was rendered last, for nobody. It comes from the cache, and proving it opens every plug-in of the
/// song and lets it hear the song: so the day's first edit is as quick as the next one.
fn again(rig: &Rig, keeper: &Arc<Keeper>) {
    let Some(asked) = std::fs::read(rig.home().join("kept-last.json"))
        .ok()
        .and_then(|text| serde_json::from_slice::<Value>(&text).ok())
    else {
        return;
    };
    let words = list(&asked, "argv").iter().filter_map(|word| word.as_str().map(str::to_owned));
    let argv: Vec<String> = words.filter(|word| word != "--play").collect();
    (keeper.say)(&format!("warming up with the last render: {}", argv.join(" ")));
    let nowhere = Talk { out: Arc::new(|_| ()), err: Arc::new(|_| ()), events: false };
    keeper.begins();
    if does(rig, keeper, &argv, Path::new(text(&asked, "cwd")), &nowhere) != Some(0) {
        (keeper.say)("warm: with nothing, since the last render cannot be made again");
    }
    keeper.by_and_by();
}

// ---- who asks ---------------------------------------------------------------------------------------------------------

/// Ask who keeps the plug-ins, print what is printed there, and answer its last word (none: nobody is there).
fn call(asked: &Value, address: &Path) -> Option<Value> {
    call_for(asked, address, &mut |error, text| {
        if error {
            std::io::stderr().write_all(text.as_bytes())
        } else {
            let mut out = std::io::stdout();
            out.write_all(text.as_bytes()).and_then(|()| out.flush())
        }
    })
}

/// The same, with what is printed there handed to somebody: is it an error's, and the text.
fn call_for(asked: &Value, address: &Path, print: &mut dyn FnMut(bool, &str) -> std::io::Result<()>) -> Option<Value> {
    let mut line = UnixStream::connect(address).ok()?;
    writeln!(line, "{asked}").ok()?;
    for row in BufReader::new(line).lines() {
        let Some(word) = row.ok().and_then(|row| serde_json::from_str::<Value>(&row).ok()) else { break };
        let printed = if let Some(text) = word["out"].as_str() {
            print(false, text)
        } else if let Some(text) = word["err"].as_str() {
            print(true, text)
        } else {
            return Some(word);
        };
        if printed.is_err() {
            return Some(json!({"exit": 1})); // who read this has gone; the render goes on, its files are kept
        }
    }
    Some(json!({"lost": true}))
}

/// Have the command run where the plug-ins are kept. Answers its exit code, or none: run it here.
pub fn ask(rig: &Rig, argv: &[String]) -> Option<i32> {
    ask_with(rig, argv, &|asked, address| call(asked, address))
}

/// The same, and what it prints goes to `print`.
pub fn ask_for(rig: &Rig, argv: &[String], print: &mut dyn FnMut(bool, &str)) -> Option<i32> {
    let print = std::cell::RefCell::new(print);
    ask_with(rig, argv, &|asked, address| {
        call_for(asked, address, &mut |error, text| {
            (print.borrow_mut())(error, text);
            Ok(())
        })
    })
}

fn ask_with(rig: &Rig, argv: &[String], call: &dyn Fn(&Value, &Path) -> Option<Value>) -> Option<i32> {
    let env: BTreeMap<String, String> = std::env::vars_os()
        .filter_map(|(name, value)| Some((name.into_string().ok()?, value.into_string().ok()?)))
        .filter(|(name, _)| name.starts_with("ZPKT_"))
        .collect();
    let cwd = std::env::current_dir().ok()?;
    let word = call(&json!({"code": code(), "cwd": cwd.to_str()?, "argv": argv, "env": env}), &address(rig))?;
    if !word["other"].is_null() {
        eprintln!("zpkt daw keep runs other code than this: start it again. Rendering without it.");
        return None;
    }
    if !word["yours"].is_null() {
        return None;
    }
    if let Some(code) = word["exit"].as_i64() {
        return Some(code as i32);
    }
    eprintln!("zpkt daw keep ended in the middle of the render");
    Some(1)
}

/// End the one that runs, also where somebody has it in a terminal, and wait until it is gone. Answers whether there was
/// one.
pub fn end(rig: &Rig) -> bool {
    let Some(found) = call(&json!({"end": "now"}), &address(rig)) else { return false };
    let pid = number(&found, "pid") as i32;
    let began = Instant::now();
    // SAFETY: signal 0 only asks whether that process is there.
    while pid > 0 && began.elapsed() < END && unsafe { libc::kill(pid, 0) } == 0 {
        std::thread::sleep(Duration::from_millis(20));
    }
    true
}

/// Have a process that keeps the plug-ins, unless one runs this program already or `ZPKT_DAW_KEEP` is off. One that was
/// started here and is another program ends. It is nobody's child, and it says what it does in `keep.log`.
pub fn start(rig: &Rig) -> Result<()> {
    if off() {
        return Ok(());
    }
    let (address, asks) = (address(rig), json!({"code": code(), "argv": ["?"], "is": true}));
    let there = || call(&asks, &address);
    if there().is_some_and(|word| word["exit"] == 0) {
        return Ok(()); // as nearly always: before anything is written
    }
    let home = rig.home();
    std::fs::create_dir_all(&home)?;
    let one = std::fs::File::create(home.join("keep.lock"))?;
    // SAFETY: the file is open. Of two renders at once, one starts it: the lock goes with the file.
    unsafe { libc::flock(one.as_raw_fd(), libc::LOCK_EX) };
    if let Some(found) = there() {
        if found["other"].is_null() {
            return Ok(());
        }
        let ended = call(&json!({"end": "for a newer one"}), &address);
        if ended.is_none_or(|word| word["exit"].is_null()) {
            return Ok(()); // in somebody's terminal, or older than this: `ask` says so
        }
        let began = Instant::now();
        while address.exists() && began.elapsed() < Duration::from_secs(10) {
            std::thread::sleep(Duration::from_millis(50));
        }
    }
    let log = home.join("keep.log");
    let _ = std::fs::rename(&log, home.join("keep-before.log")); // what went wrong in the one before is still to be read
    let log = std::fs::File::create(log)?;
    let mut keep = Command::new(std::env::current_exe()?);
    keep.args(["daw", "keep", "--idle", &(IDLE.as_secs() / 60).to_string()])
        .current_dir(&home)
        .stdin(Stdio::null())
        .stdout(log.try_clone()?)
        .stderr(log);
    // SAFETY: setsid may be called between fork and exec.
    unsafe {
        keep.pre_exec(|| {
            libc::setsid();
            Ok(())
        });
    }
    let mut made = keep.spawn()?;
    let began = Instant::now();
    while matches!(made.try_wait(), Ok(None)) && began.elapsed() < Duration::from_secs(20) {
        if there().is_some() {
            let minutes = IDLE.as_secs() / 60;
            eprintln!("the plug-ins stay open now, until nothing was rendered for {minutes} minutes");
            return Ok(());
        }
        std::thread::sleep(Duration::from_millis(5));
    }
    Err(Error(format!("zpkt daw keep did not start: {} says why", home.join("keep.log").display())))
}

/// `zpkt daw keep`.
pub fn command(rig: &Rig, args: &args::Args) -> std::result::Result<i32, zpkt_project::commands::Failed> {
    if args.yes("check") {
        return Ok(ask(rig, &["keep".into(), "--check".into()]).unwrap_or_else(|| {
            println!("{NOTHING}");
            0
        }));
    }
    if args.yes("stop") {
        println!("{}", if end(rig) { "ended" } else { "none runs" });
        return Ok(0);
    }
    let cores = args.whole("cores").and_then(|many| usize::try_from(many).ok()).filter(|many| *many > 0);
    let idle = args.number("idle").filter(|idle| *idle > 0.0).map(|idle| Duration::from_secs_f64(idle * 60.0));
    let out = Talk::here().out;
    serve(rig, cores, idle, out).map_err(|why| zpkt_project::commands::Failed(format!("RuntimeError: {why}")))?;
    Ok(0)
}
