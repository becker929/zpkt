//! Worker processes that open a stage's plug-ins before the stage's input is there.
//!
//! A stage of a chain can only run when the stage before it is done, but opening its plug-ins needs nothing from that
//! stage, and opening is a large part of a render. So a render names every plug-in chain it will run when it starts.
//! Each gets a process of its own, which opens its devices and then waits for word. No more than `size` processes are
//! alive at a time. The chains named first go first.

use std::collections::HashMap;
use std::path::Path;
use std::process::Child;
use std::sync::mpsc::{Receiver, channel};
use std::sync::{Arc, Mutex, MutexGuard};
use std::time::{Duration, Instant};

use zpkt_base::json::{Value, json};
use zpkt_base::project::{get, list, number, text};
use zpkt_base::{Error, Result};

use crate::hosted::{self, Racks, rounded};
use crate::line::{self, Line, done, failed};
use crate::model::no;

/// Such a process: open the devices, say so, wait for the job (null: not needed after all), run it, answer.
pub fn serve(line: &mut Line, racks: Racks) {
    let Ok((first, _)) = line.hear(|| false) else { return };
    let began = Instant::now();
    let rate = number(&first, "rate") as u32;
    let opened = hosted::open_chain(list(&first, "devices"), Path::new(text(&first, "blobs")), rate, racks);
    let opening = rounded(began, 3);
    if line.say(json!({"open": opening}), None).is_err() {
        return;
    }
    let Ok((job, _)) = line.hear(|| false) else { return };
    if job["job"].is_null() {
        return;
    }
    let made = opened.and_then(|mut opened| hosted::run_chain(&job["job"], &mut opened));
    let _ = line.say(
        match made {
            Ok(mut answer) => {
                answer["opening"] = opening.into();
                done(answer)
            }
            Err(why) => failed(why.0),
        },
        None,
    );
}

/// The worker processes of one render.
pub struct Crew {
    size: usize,
    held: Arc<Mutex<Held>>,
}

type Waiting = (String, Value);

#[derive(Default)]
struct Held {
    size: usize,
    /// Named, and there is no process yet.
    waiting: Vec<Waiting>,
    alive: HashMap<String, Worker>,
    /// Nobody wants any more of it (`Crew::stop`).
    over: bool,
}

struct Worker {
    process: Arc<Mutex<Child>>,
    /// None while a job runs: who waits for that has it.
    line: Option<Line>,
}

fn locked<T>(held: &Mutex<T>) -> MutexGuard<'_, T> {
    held.lock().unwrap_or_else(std::sync::PoisonError::into_inner)
}

impl Held {
    fn fill(&mut self) -> Result<()> {
        while !self.waiting.is_empty() && self.alive.len() < self.size {
            let (name, first) = self.waiting.remove(0);
            self.start(name, first)?;
        }
        Ok(())
    }

    fn start(&mut self, name: String, first: Value) -> Result<()> {
        if self.over {
            return no("the plug-in chains were told to stop");
        }
        let (process, mut line) = line::start("--chain")?;
        let _ = line.say(first, None); // it has ended: `run` says so
        self.alive.insert(name, Worker { process: Arc::new(Mutex::new(process)), line: Some(line) });
        Ok(())
    }
}

impl Crew {
    pub fn new(size: usize) -> Crew {
        let size = size.max(1);
        Crew { size, held: Arc::new(Mutex::new(Held { size, ..Held::default() })) }
    }

    pub fn size(&self) -> usize {
        self.size
    }

    /// This chain will run: open its devices as soon as a process is free for it.
    pub fn expect(&self, name: &str, devices: &[Value], blobs: &Path, rate: u32) -> Result<()> {
        let mut held = locked(&self.held);
        if !held.alive.contains_key(name) && held.waiting.iter().all(|waits| waits.0 != name) {
            held.waiting.push((name.to_owned(), json!({"devices": devices, "blobs": blobs, "rate": rate})));
        }
        held.fill()
    }

    /// Run the job in the process that opened its devices (named by `expect`, or started now). What it answers comes
    /// when it is done.
    pub fn run(&self, name: &str, job: &Value) -> Result<Receiver<Result<Value>>> {
        let (process, mut line) = {
            let mut held = locked(&self.held);
            if !held.alive.contains_key(name) {
                // Ahead of the line.
                let first = match held.waiting.iter().position(|waits| waits.0 == name) {
                    Some(at) => held.waiting.remove(at).1,
                    None => json!({"devices": get(job, "devices"), "blobs": get(job, "blobs"), "rate": job["rate"]}),
                };
                held.start(name.to_owned(), first)?;
            }
            let worker = held.alive.get_mut(name).ok_or("no such chain")?;
            let line = worker.line.take().ok_or_else(|| Error(format!("the chain {name} runs already")))?;
            (worker.process.clone(), line)
        };
        let (tell, answer) = channel();
        let (job, name, held) = (json!({"job": job}), name.to_owned(), self.held.clone());
        std::thread::spawn(move || {
            let made = asked(&mut line, job, &process);
            drop(line);
            let _ = locked(&process).wait();
            let mut held = locked(&held);
            held.alive.remove(&name);
            let _ = held.fill(); // who runs the next one is told
            let _ = tell.send(made);
        });
        Ok(answer)
    }

    /// End every process at once, whatever it is doing: their `run`s fail, and so does each one after this.
    pub fn stop(&self) {
        let mut held = locked(&self.held);
        held.over = true;
        held.waiting.clear();
        held.alive.values().for_each(|worker| {
            let _ = locked(&worker.process).kill();
        });
    }

    /// Send home whoever still waits.
    pub fn close(&self) {
        let alive = {
            let mut held = locked(&self.held);
            held.waiting.clear();
            std::mem::take(&mut held.alive)
        };
        for (_name, worker) in alive {
            if let Some(mut line) = worker.line {
                let _ = line.say(json!({"job": null}), None);
            }
            end(&mut locked(&worker.process), Duration::from_secs(2));
        }
    }
}

impl Drop for Crew {
    fn drop(&mut self) {
        self.close();
    }
}

fn asked(line: &mut Line, job: Value, process: &Mutex<Child>) -> Result<Value> {
    let said = line.say(job, None);
    while said.is_ok()
        && let Ok((mut word, _)) = line.hear(|| false)
    {
        if let Some(why) = word["failed"].as_str() {
            return no(format!("a plug-in chain failed in its worker: {why}"));
        }
        if !word["done"].is_null() {
            return Ok(word["done"].take());
        }
    }
    let ended = locked(process).wait().map_or_else(|why| why.to_string(), |how| how.to_string());
    no(format!("a plug-in chain's worker died ({ended})"))
}

/// Wait so long for a process to end, then end it.
pub fn end(process: &mut Child, patience: Duration) {
    let began = Instant::now();
    while matches!(process.try_wait(), Ok(None)) {
        if began.elapsed() > patience {
            let _ = process.kill();
            let _ = process.wait();
            return;
        }
        std::thread::sleep(Duration::from_millis(1));
    }
}
