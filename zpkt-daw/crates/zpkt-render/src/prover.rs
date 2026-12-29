//! What was quick is proved: rendered again, whole and by new plug-ins, one song at a time and only while no other
//! render is asked for (`zpkt.daw.keep`, its `Prover`).

use std::collections::HashSet;
use std::sync::{Arc, Mutex};
use std::thread::JoinHandle;
use std::time::Duration;

use zpkt_base::project::{list, number, text};
use zpkt_base::{Result, Value};
use zpkt_host::book::SAME_DB;

use crate::first;
use crate::house::House;
use crate::pool::{Enough, lock};
use crate::render::{Render, Say, Stopped};

/// So long after a render nothing else has been asked for: then it is proved.
const PAUSE: Duration = Duration::from_secs(1);

type Make = Box<dyn FnOnce() -> Result<Render> + Send>;
type Run = Box<dyn FnOnce(&mut Render) -> std::result::Result<(), Stopped> + Send>;

/// What is to be proved.
pub struct Proof {
    /// The render that is exact.
    pub make: Make,
    pub run: Run,
    pub say: Say,
    /// Done when all of it is, if nothing else was asked for meanwhile.
    pub last: Box<dyn FnOnce() + Send>,
    /// The plug-ins of this render hear it first if they have not yet.
    pub quick: Option<Render>,
}

#[derive(Default)]
struct Now {
    thread: Option<JoinHandle<()>>,
    enough: Arc<Enough>,
}

pub struct Prover {
    house: Arc<House>,
    now: Mutex<Now>,
    /// What ends the render that is proved now.
    render: Arc<Mutex<Option<Render>>>,
}

fn off(row: &Value) -> bool {
    row["apart_db"].as_f64().is_some_and(|apart| apart >= SAME_DB)
}

impl Prover {
    pub fn new(house: Arc<House>) -> Prover {
        Prover { house, now: Mutex::default(), render: Arc::default() }
    }

    /// A render is asked for: stop proving the one before. What it made stays marked as only close.
    pub fn make_way(&self) {
        let mut now = lock(&self.now);
        now.enough.say();
        if let Some(render) = lock(&self.render).as_ref() {
            render.halt();
        }
        self.house.cool();
        if let Some(thread) = now.thread.take() {
            // What it still makes itself is thrown away.
            zpkt_dsp::near::stop(true);
            let _ = thread.join();
            zpkt_dsp::near::stop(false);
        }
        *lock(&self.render) = None;
    }

    fn start(&self, work: impl FnOnce(&Work) + Send + 'static) {
        self.make_way();
        let mut now = lock(&self.now);
        now.enough = Arc::default();
        let done = Work { house: self.house.clone(), render: self.render.clone(), enough: now.enough.clone() };
        now.thread = std::thread::Builder::new().name("daw-prover".into()).spawn(move || work(&done)).ok();
    }

    pub fn prove(&self, proof: Proof) {
        self.start(move |work| {
            let say = proof.say.clone();
            if let Err(why) = work.prove(proof)
                && !work.enough.is_said()
            {
                say(&format!("the quick render could not be proved: {why}"));
            }
        });
    }

    /// An edit was heard and its song joined: have the plug-ins hear it too, while nobody waits.
    pub fn catch_up(&self, quick: Render, say: Say) {
        self.start(move |work| {
            work.catch_up(quick, &say);
        });
    }

    pub fn wait(&self) {
        let thread = lock(&self.now).thread.take();
        if let Some(thread) = thread {
            let _ = thread.join();
        }
    }
}

struct Work {
    house: Arc<House>,
    render: Arc<Mutex<Option<Render>>>,
    enough: Arc<Enough>,
}

impl Work {
    /// Others can end this render now. False: somebody has asked for one already.
    fn takes(&self, render: &Render) -> bool {
        *lock(&self.render) = Some(render.clone());
        !self.enough.is_said()
    }

    fn prove(&self, proof: Proof) -> std::result::Result<(), Stopped> {
        let Proof { make, run, say, last, quick } = proof;
        if quick.is_some_and(|quick| self.catch_up(quick, &say)) || self.enough.wait(PAUSE) {
            return Ok(());
        }
        let mut exact = make()?;
        if !self.takes(&exact) {
            return Ok(());
        }
        run(&mut exact)?;
        let proven = lock(&exact.shared.proven).clone();
        let wrong: Vec<&Value> = proven.iter().filter(|row| off(row)).collect();
        let chains: Vec<Value> =
            wrong.iter().filter(|row| !list(row, "devices").is_empty()).map(|row| row["devices"].clone()).collect();
        let (faults, touchy) =
            if chains.is_empty() { (Vec::new(), Vec::new()) } else { self.house.doubt(&chains, &self.enough)? };
        for fault in &faults {
            say(&format!("at fault: {fault}. From now on it plays from an edit to the song's end"));
        }
        for name in &touchy {
            say(&format!(
                "no fault: {name} is what it makes of a change in the last bit, and joins are not that exact"
            ));
        }
        if touchy.is_empty() && wrong.iter().any(|row| first::was_joined(text(row, "fp"))) {
            first::no_more_joins(&exact.project().dir); // rendered from now on, not joined
        }
        say(&told(&proven));
        let warmed = self.house.warm(&exact, &self.enough)?;
        let wrong: HashSet<String> = wrong.iter().map(|row| text(row, "fp").to_owned()).collect();
        let again = self.house.hear_again(&exact, &wrong, &self.enough);
        if !self.enough.is_said() {
            last();
            let who = if warmed.left_out > 0 {
                format!("all plug-ins but {}, for want of memory, have", warmed.left_out)
            } else {
                "every plug-in has".into()
            };
            say(&format!(
                "warm: {who} heard the song ({} chains just now, {again} once more in one piece)",
                warmed.chains
            ));
        }
        *lock(&self.render) = None;
        drop(exact);
        self.house.ease();
        Ok(())
    }

    /// `Render::catch_up`. Where the plug-ins hold the song already, it only makes the sound of each chain, for the
    /// proof: that waits for `PAUSE`, and the next render or edit does not wait for it. Else they do: they go on from
    /// there. Answers whether they came.
    fn catch_up(&self, mut quick: Render, say: &Say) -> bool {
        let ready = quick.store().settle_all();
        let held = {
            let (joined, taken) = (lock(&quick.shared.joined).clone(), lock(&quick.shared.taken).clone());
            !joined.is_empty() && joined.is_subset(&taken)
        };
        if held {
            if self.enough.wait(PAUSE) {
                return true;
            }
            *lock(&self.render) = Some(quick.clone());
        }
        let caught = ready
            .map_err(Stopped::from)
            .and_then(|()| if held && self.enough.is_said() { Ok(()) } else { quick.catch_up() });
        if let Err(why) = caught
            && !self.enough.is_said()
        {
            say(&format!("the plug-ins have not heard the last edit yet: {why}")); // they play it when it is asked for
        }
        *lock(&self.render) = None;
        self.enough.is_said()
    }
}

/// What a proof found, as a line.
pub fn told(proven: &[Value]) -> String {
    let wrong: Vec<String> = proven
        .iter()
        .filter(|row| off(row))
        .map(|row| {
            let (track, apart, at) = (text(row, "track"), &row["apart_db"], number(row, "worst_s"));
            format!("{track} by {apart} dB (most at {at:.0} s: {} dB)", row["worst_db"])
        })
        .collect();
    if wrong.is_empty() {
        let chains = proven.iter().filter(|row| !list(row, "devices").is_empty()).count();
        return format!("proved: {chains} chains rendered whole, and the quick render was the same sound");
    }
    format!("corrected: the quick render was off in {}. Its files hold the exact sound now", wrong.join("; "))
}
