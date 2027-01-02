//! One message, and several models that answer it: what `/daw/chat` does.
//!
//! **Models think, and only the person changes the song.** A model holds no lock while it thinks. Its answer lands as versions in
//! the pool of its message, each heard against the same song, and in a text of its own. The person puts one in. There is one
//! exception: a clear message that went to one model is made at once, as long as the song is still the one that the model read and
//! nothing else is thought about (`Chat::may_make`).
//!
//! **A message is one turn**, however many models get it. The song as it was when the first of them began is its base
//! (`<id>.json`). All read it, and every version is made from it. So two answers never add up in silence.
//!
//! **A pick goes in only where it was heard**: on the base, byte for byte. If the song has gone on, the versions are made anew on
//! the song of now, and nothing is put in before the person has heard them (`Chat::pick`).
//!
//! **At most one version of a turn is in the song.** Another pick takes its place, in one step: if that fails, the file is put
//! back as it was.
//!
//! **A model that gives up passes the message on** (`Chat::pass_on`): LFM3 to DeepSeek, and that to Claude. It does so when it
//! isn't sure, when nothing of its answer can be used, and when it fails. An answer in words, a question back, a clear "that
//! can't be done" and a rule that the person gave stay with the person. No model gets a message twice by this. `daw_chat_passes_on` in rig.toml switches it off.
//!
//! **The song and the book agree, whenever the program is killed.** What is about to change is written down first, and `settle` looks
//! at the last such line when the page starts.
//!
//! The rules came out of a fuzz test of this design. `tests/app/test_several_models_in_rust.py` holds them.

use std::collections::BTreeMap;
use std::sync::Condvar;
use std::sync::atomic::AtomicU64;

use super::state::{
    AutoApplyCheck, PickContext, PickDecision, can_auto_apply, decide_pick, has_later_standing_turn, next_pass_on,
    pending_about_index, settle_abandoned_turns, settle_interrupted_turn, stop_chain,
};
use super::*;
use crate::openrouter::{DEPTH, POWER, SUPERFAST};

const OPTIONS_FILE: &str = "chat-options.json";

/// Live persisted `/daw/chat` options stored in `<data_dir>/daw/chat-options.json`.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct ChatOptions {
    pub cascade_smart_slow: bool,
    pub ask_all_tiers: bool,
}

/// Loads `/daw/chat` options from `<data_dir>/daw/chat-options.json`, defaulting to `false`.
pub fn load_options(rig: &Rig) -> ChatOptions {
    let path = rig.home().join(OPTIONS_FILE);
    let Ok(raw) = std::fs::read_to_string(&path) else {
        return ChatOptions::default();
    };
    let Ok(val) = serde_json::from_str::<Value>(&raw) else {
        return ChatOptions::default();
    };
    ChatOptions {
        cascade_smart_slow: val.get("cascade_smart_slow").and_then(Value::as_bool).unwrap_or(false),
        ask_all_tiers: val.get("ask_all_tiers").and_then(Value::as_bool).unwrap_or(false),
    }
}

/// Persists `/daw/chat` options atomically to `<data_dir>/daw/chat-options.json`.
pub fn save_options(rig: &Rig, opts: ChatOptions) -> Result<(), Wrong> {
    files::folder(&rig.home())?;
    let path = rig.home().join(OPTIONS_FILE);
    let body = serde_json::to_string_pretty(&json!({
        "cascade_smart_slow": opts.cascade_smart_slow,
        "ask_all_tiers": opts.ask_all_tiers,
    }))
    .map_err(|why| Wrong::new(why.to_string()))?
        + "\n";
    files::put(&path, &body)?;
    Ok(())
}

/// All model tiers currently enabled and configured, in order up to the highest enabled intelligence.
pub fn enabled_tiers(rig: &Rig, opts: ChatOptions) -> Vec<Who> {
    EVERY
        .into_iter()
        .filter(|who| (*who != Who::Depth || opts.cascade_smart_slow) && who.why_not(rig).is_empty())
        .collect()
}

/// Whom the person can send a message to.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Who {
    Lightning,
    Superfast,
    Power,
    Depth,
}

/// In the order of the page's keys, which is that of how soon they answer.
pub const EVERY: [Who; 4] = [Who::Lightning, Who::Superfast, Who::Power, Who::Depth];

impl Who {
    pub fn key(self) -> &'static str {
        match self {
            Who::Lightning => "lightning",
            Who::Superfast => "superfast",
            Who::Power => "power",
            Who::Depth => "depth",
        }
    }

    pub fn name(self) -> &'static str {
        match self {
            Who::Lightning => "Lightning",
            Who::Superfast => "Superfast",
            Who::Power => "Power",
            Who::Depth => "Depth",
        }
    }

    pub fn of(key: &str) -> Option<Who> {
        match key {
            "lightning" | "lfm3" => Some(Who::Lightning),
            "superfast" | "deepseek" => Some(Who::Superfast),
            "power" | "claude" => Some(Who::Power),
            "depth" | "smart" => Some(Who::Depth),
            _ => None,
        }
    }

    /// Why it can't be asked, or "".
    pub fn why_not(self, rig: &Rig) -> &'static str {
        match self {
            Who::Lightning if rig.daw_chat_offline.is_none() => "daw_chat_offline in rig.toml names no model yet",
            _ => "",
        }
    }
}

/// What a turn has where several models may answer it.
#[derive(Clone, Debug, Default)]
pub struct Pool {
    /// {"by", "state": "thinking" | "done" | "failed" | "stopped" | "passed", "said", "made": [keys] ...}: one for each question,
    /// in the order of sending. "passed": who got the message in its place.
    pub replies: Vec<Row>,
    /// Who made the edit that went in by itself.
    pub by: Vec<String>,
    /// Goes up with every change, so that nobody takes old news for new.
    pub rev: i64,
    /// When it went into the song: of two turns that stand, the later one is taken out first.
    pub land: i64,
    /// Versions that had a key of their own so far. No key is used twice.
    pub keys: usize,
    /// The mark of the song that its versions are made from. "": none has begun yet.
    pub base: String,
}

pub const FIELDS: [&str; 6] = ["replies", "by", "rev", "land", "keys", "base"];

impl Pool {
    pub fn row(&self) -> Row {
        let row = json!({
            "replies": self.replies, "by": self.by, "rev": self.rev, "land": self.land, "keys": self.keys, "base": self.base,
        });
        row.as_object().cloned().unwrap_or_default()
    }

    pub fn of(row: &Row) -> Option<Pool> {
        let whole = |name: &str| row.get(name).and_then(Value::as_i64).unwrap_or(0);
        row.contains_key("replies").then(|| Pool {
            replies: rows(row, "replies"),
            by: texts(row, "by"),
            rev: whole("rev"),
            land: whole("land"),
            keys: usize::try_from(whole("keys")).unwrap_or(0),
            base: py::said(row, "base"),
        })
    }
}

/// When a turn went into the song. The turns of before several models go by their number.
pub(super) fn land_of(turn: &Row) -> i64 {
    turn.get("land").and_then(Value::as_i64).filter(|land| *land > 0).unwrap_or_else(|| id_of(turn))
}

/// A question that is on its way to a model.
#[derive(Clone, Debug)]
pub struct Place {
    /// Those with a lower one to the same model go first.
    ticket: u64,
    pub id: i64,
    pub who: Who,
    careful: bool,
    /// Which reply of the turn it is.
    at: usize,
    era: u64,
    halt: Arc<AtomicBool>,
}

#[derive(Default)]
struct Live {
    turns: BTreeMap<i64, Turn>,
    going: Vec<(Place, bool)>, // and whether it has begun
    last: u64,
    /// Picks that were tapped and haven't got the song yet.
    picks: Vec<u64>,
}

/// What several models are asked at once.
#[derive(Default)]
pub struct Asks {
    live: Mutex<Live>,
    less: Condvar,
    /// The versions are rendered one after another, and a pick doesn't wait for them.
    line: Mutex<()>,
    /// Goes up when a new conversation begins: answers to an earlier one are put aside.
    era: AtomicU64,
}

impl Asks {
    pub fn anew(&self) {
        self.era.fetch_add(1, Ordering::Relaxed);
    }
}

const ASIDE: &str = "You began anew meanwhile, so this answer was put aside";
const LISTEN: &str = "The song changed since, so I made these anew on the song of now. Listen again, then pick";

/// The edit that was made at once, as one version among others.
fn as_version(turn: &Turn) -> Row {
    let by = turn.pool.as_ref().map(|pool| pool.by.clone()).unwrap_or_default();
    let row = json!({
        "name": "after", "called": turn.called, "edits": turn.edits, "lines": turn.lines, "changed": turn.changed,
        "doubts": turn.doubts, "after": turn.after, "louder": turn.louder, "no_sound": turn.no_sound, "by": by,
    });
    row.as_object().cloned().unwrap_or_default()
}

/// The name of the song without any of a turn's versions.
pub fn old_of(turn: &Turn) -> &'static str {
    let made = |row: &Row| row.get("name").is_some_and(|name| name == "after");
    if turn.versions.is_empty() || turn.versions.iter().any(made) { "before" } else { "now" }
}

impl Turn {
    /// The model that the message is with, once another one passed it on.
    pub fn passed_to(&self) -> Option<Who> {
        let replies = &self.pool.as_ref()?.replies;
        replies.iter().rev().find(|reply| words::passed(reply)).and_then(|reply| Who::of(&py::said(reply, "passed")))
    }
}

impl Chat {
    // ---- a turn, while several work on it -----------------------------------------------------------------------------------

    /// This turn as it is now.
    pub fn turn(&self, id: i64) -> Option<Turn> {
        if let Some(turn) = locked(&self.asks.live).turns.get(&id) {
            return Some(turn.clone());
        }
        self.written(id)
    }

    fn written(&self, id: i64) -> Option<Turn> {
        self.book.turns().iter().find(|row| id_of(row) == id).map(Turn::of)
    }

    /// Changes a turn, for all who work on it.
    fn change(&self, id: i64, f: impl FnOnce(&mut Turn)) -> Turn {
        let mut live = locked(&self.asks.live);
        let turn = live.turns.entry(id).or_insert_with(|| self.written(id).unwrap_or_default());
        f(turn);
        let pool = turn.pool.get_or_insert_default();
        pool.rev = (pool.rev + 1).max((clock::now() * 1000.0) as i64); // also after a restart it only goes up
        turn.clone()
    }

    /// A turn that one worker has a copy of: the versions and the replies stay those of everybody.
    fn publish(&self, own: &Turn) -> Turn {
        self.change(own.id, |turn| {
            let (versions, pool) = (std::mem::take(&mut turn.versions), turn.pool.take().unwrap_or_default());
            let mine = own.pool.clone().unwrap_or_default();
            *turn = own.clone();
            turn.versions = versions;
            turn.halt = None;
            turn.pool = Some(Pool { by: mine.by, land: mine.land, base: mine.base, ..pool });
        })
    }

    fn reply(&self, place: &Place, f: impl FnOnce(&mut Row)) -> Turn {
        self.change(place.id, |turn| {
            if let Some(reply) = turn.pool.as_mut().and_then(|pool| pool.replies.get_mut(place.at)) {
                f(reply);
            }
        })
    }

    fn save_turn(&self, id: i64) -> Result<Turn, Wrong> {
        let live = locked(&self.asks.live); // in the order in which they were changed
        let turn = live.turns.get(&id).cloned().unwrap_or_default();
        self.book.add("turn", turn.row())?;
        Ok(turn)
    }

    /// The turns of this conversation, with those that are worked on.
    pub fn lately(&self) -> Vec<Row> {
        let mut out = self.history();
        let live = locked(&self.asks.live);
        let going: BTreeSet<i64> = live.going.iter().map(|(place, _)| place.id).collect();
        for turn in going.iter().filter_map(|id| live.turns.get(id)) {
            out.retain(|row| id_of(row) != turn.id);
            out.push(turn.row());
        }
        out.sort_by_key(id_of);
        out
    }

    // ---- sending ------------------------------------------------------------------------------------------------------------

    /// Takes a message for a model: a new one, or that of turn `of` once more. `key`: the page's own name for this tap.
    pub fn enter(&self, message: &str, of: Option<i64>, who: Who, key: &str) -> Result<Place, Wrong> {
        self.door()?;
        let why = who.why_not(&self.rig);
        if !why.is_empty() {
            return Err(Wrong::new(format!("{} can't answer yet. {why}", who.name())));
        }
        let rows = self.book.rows();
        if !key.is_empty() && rows.iter().any(|row| py::said(row, "key") == key) {
            return Err(Wrong::new("This message is here already. Reload the page to see what came of it"));
        }
        let spaced = py::spaced(message);
        let (words, minds) = minds_of(&spaced);
        let (era, halt) = (self.asks.era.load(Ordering::Relaxed), Arc::<AtomicBool>::default());
        let mut live = locked(&self.asks.live);
        let (id, what) = if let Some(id) = of {
            let shown = self.book.since_new().iter().any(|row| id_of(row) == id);
            if !(shown || live.going.iter().any(|(own, _)| own.id == id && own.era == era)) {
                return Err(Wrong::new("this message is not here any more"));
            }
            if live.going.iter().any(|(own, _)| own.id == id && own.who == who) {
                return Err(Wrong::new(format!("{} is still at it", who.name())));
            }
            (id, "ask")
        } else {
            if words.is_empty() {
                return Err(Wrong::new("say what to change"));
            }
            let known = rows.iter().filter_map(|row| match row.get("type").and_then(Value::as_str) {
                Some("turn") => Some(id_of(row)),
                Some("prompt") => row.get("seq").and_then(Value::as_i64),
                _ => None,
            });
            (1 + known.chain(live.turns.keys().copied()).max().unwrap_or(0), "prompt")
        };
        let row = json!({"text": words, "seq": id, "to": who.key(), "key": key});
        self.book.add(what, row.as_object().cloned().unwrap_or_default())?;
        let new = || Turn { message: words.to_owned(), id, ..Turn::default() };
        let turn = live.turns.entry(id).or_insert_with(|| self.written(id).unwrap_or_else(new));
        turn.named = true;
        let pool = turn.pool.get_or_insert_default();
        let reply = json!({"by": who.key(), "state": "thinking", "t": clock::now()});
        pool.replies.extend(reply.as_object().cloned());
        let at = pool.replies.len() - 1;
        pool.rev = (pool.rev + 1).max((clock::now() * 1000.0) as i64);
        live.last += 1;
        let careful = of.is_none() && !is_quick(&minds);
        let place = Place { ticket: live.last, id, who, careful, at, era, halt };
        live.going.push((place.clone(), false));
        Ok(place)
    }

    /// The person doesn't want this answer any more.
    /// If that model passed the message on in this moment, it is the next one that stops.
    pub fn stop(&self, id: i64, who: Who) {
        let live = locked(&self.asks.live);
        let replies = live.turns.get(&id).and_then(|turn| turn.pool.as_ref()).map_or(&[][..], |pool| &pool.replies);
        for who in stop_chain(replies, who) {
            for (place, _) in live.going.iter().filter(|(place, _)| place.id == id && place.who == who) {
                place.halt.store(true, Ordering::Relaxed);
            }
        }
        drop(live);
        self.asks.less.notify_all();
    }

    /// Questions that are on their way.
    pub fn at_work(&self) -> usize {
        locked(&self.asks.live).going.len()
    }

    // ---- an answer ------------------------------------------------------------------------------------------------------------

    /// Gets the answer to a question and puts it into its turn. It comes back when all of it can be heard. Where a model gives up,
    /// this is the answer of the next one.
    pub fn answered(self: &Arc<Chat>, place: &Place, here: &Value, tell: Tell) -> Result<Turn, Wrong> {
        let mut place = place.clone();
        loop {
            let (turn, next) = self.answered_by(&place, here, tell);
            let Some(next) = next else { return turn };
            place = next;
            if let Ok(turn) = &turn {
                tell("passed", turn);
            }
        }
    }

    /// The answer of one model, and who gets the message next.
    fn answered_by(self: &Arc<Chat>, place: &Place, here: &Value, tell: Tell) -> (Result<Turn, Wrong>, Option<Place>) {
        let began = Instant::now();
        let mut gave_up = None;
        let done = self.worked_on(place, here, tell, began, &mut gave_up);
        let next = gave_up.and_then(|why| self.pass_on(place, &why));
        let stopped = place.halt.load(Ordering::Relaxed);
        if let (Err(why), None) = (&done, &next) {
            self.reply(place, |reply| {
                let failed = if stopped { String::new() } else { format!("{}. Nothing was changed", why.why) };
                reply.insert("failed".into(), failed.into());
                reply.insert("state".into(), if stopped { "stopped" } else { "failed" }.into());
            });
        }
        self.reply(place, |reply| {
            if reply.get("state").is_some_and(|state| state == "thinking") {
                reply.insert("state".into(), if stopped { "stopped" } else { "done" }.into());
            }
            reply.insert("whole".into(), py::round(began.elapsed().as_secs_f64(), 3).into());
        });
        let turn = self.save_turn(place.id);
        let mut live = locked(&self.asks.live);
        live.going.retain(|(own, _)| own.ticket != place.ticket);
        if !live.going.iter().any(|(own, _)| own.id == place.id) {
            live.turns.remove(&place.id); // from here on the book has it
        }
        drop(live);
        self.asks.less.notify_all();
        (turn, next)
    }

    /// This model gave up, so the message goes to the next one that can answer. Not when the person stopped it, began anew, or
    /// asked one of the later models already: that one has the message.
    fn pass_on(&self, place: &Place, why: &str) -> Option<Place> {
        let mut live = locked(&self.asks.live);
        let goes = self.goes_on(place);
        let turn = live.turns.get_mut(&place.id)?;
        let pool = turn.pool.as_mut()?;
        let cascade_smart_slow = load_options(&self.rig).cascade_smart_slow;
        let who = next_pass_on(place.who, self.rig.daw_chat_passes_on, goes, cascade_smart_slow, &pool.replies, |w| {
            w.why_not(&self.rig).is_empty()
        })?;
        let why = why.trim_end_matches(". Say it in other words"); // that is for the last one
        let row = json!({"text": turn.message, "seq": place.id, "to": who.key(), "passed": place.who.key()});
        self.book.add("ask", row.as_object().cloned().unwrap_or_default()).ok()?;
        let reply = pool.replies.get_mut(place.at)?;
        for (name, value) in [("state", "passed"), ("passed", who.key()), ("failed", ""), ("said", why)] {
            reply.insert(name.into(), value.into());
        }
        let next = json!({"by": who.key(), "state": "thinking", "t": clock::now()});
        pool.replies.extend(next.as_object().cloned());
        let at = pool.replies.len() - 1;
        pool.rev = (pool.rev + 1).max((clock::now() * 1000.0) as i64);
        live.last += 1;
        let next = Place { ticket: live.last, who, at, halt: Arc::default(), ..place.clone() };
        live.going.push((next.clone(), false));
        Some(next)
    }

    /// Is it the first one that answers this message, but for those that passed it on?
    fn leads(&self, place: &Place) -> bool {
        let pool = self.turn(place.id).and_then(|turn| turn.pool).unwrap_or_default();
        pool.replies.get(..place.at).is_some_and(|before| before.iter().all(words::passed))
    }

    /// `gave_up`: why another model should get the message, where that is so.
    fn worked_on(
        self: &Arc<Chat>,
        place: &Place,
        here: &Value,
        tell: Tell,
        began: Instant,
        gave_up: &mut Option<String>,
    ) -> Result<(), Wrong> {
        let bars = if py::truthy(here) { words::listened(here, last_bar(&self.load()?)) } else { None };
        *locked(&self.listens) = Listens { bars, alone: self.solo_of(here) };
        self.my_turn(place);
        if place.halt.load(Ordering::Relaxed) {
            return Err(Wrong::new(crate::STOPPED));
        }
        let sees = self.begin(place)?;
        let turn = self.turn(place.id).unwrap_or_default();
        let mut own = Turn {
            message: turn.message.clone(),
            typed: turn.typed.clone(),
            id: turn.id,
            named: true,
            halt: Some(place.halt.clone()),
            pool: turn.pool.clone(),
            ..Turn::default()
        };
        let base = self.as_of(&sees)?;
        let state = self.state(&base, &sees);
        if place.at == 0 {
            // what needs no model is answered once
            if crate::ontology::parse_command(&own.message).is_none() {
                let aliases = crate::ontology::load_effective(&self.rig, &self.dir);
                let expanded = crate::ontology::expand_aliases(&own.message, &aliases);
                if expanded != own.message {
                    let prev = std::mem::replace(&mut own.message, expanded);
                    if own.typed.is_empty() {
                        own.typed = prev;
                    }
                }
                self.in_names(&mut own, &state)?;
                if let Some((edit, then)) = solo::in_two(&own.message, &state) {
                    let whole = std::mem::replace(&mut own.message, edit);
                    if own.typed.is_empty() {
                        own.typed = whole;
                    }
                    own.more.insert("then".into(), then.into()); // the page sends it once the edit is there
                }
            }
            let words = (own.message.clone(), own.typed.clone());
            self.change(place.id, |turn| (turn.message, turn.typed) = words);
            if let Some(edits) = self.by_zpkt(&mut own, &state, tell, began)? {
                return self.told_by_zpkt(place, own, &edits, (&base, &state, &sees), tell, began);
            }
        } else if own.typed.is_empty() && crate::ontology::parse_command(&own.message).is_none() {
            // Ensure parallel fanned-out tiers also see expanded aliases even before place.at == 0 finishes writing.
            let aliases = crate::ontology::load_effective(&self.rig, &self.dir);
            let expanded = crate::ontology::expand_aliases(&own.message, &aliases);
            if expanded != own.message {
                let prev = std::mem::replace(&mut own.message, expanded);
                own.typed = prev;
            }
            let _ = self.in_names(&mut own, &state);
        }
        {
            let mut ready = locked(&self.ready);
            if ready.is_none() {
                *ready = Some(self.renders_now()); // while the model thinks: mostly it is there
            }
        }
        let mut simple = true;
        let got = if place.who == Who::Lightning {
            self.by_the_small_one(&mut own, &base, &state, &sees, tell, began).map(|(edits, plain)| {
                simple = plain;
                (edits, vec![])
            })
        } else {
            self.by_a_large_one(place, &mut own, &base, &state, &sees, began)
        };
        let got = match got {
            Ok(got) => Ok(got),
            Err(Stop::Failed(why)) => {
                own.dollars += why.dollars;
                own.asked_before.extend(why.tried);
                let more = if why.offline { ". Lightning works without the internet" } else { "" };
                *gave_up = (!why.offline && !why.ends).then(|| why.why.clone());
                Err(Wrong::new(format!("{}{more}", why.why)))
            }
            Err(Stop::Wrong(why)) => {
                *gave_up = (place.who == Who::Lightning && !why.never).then(|| why.why.clone());
                Err(why)
            }
        };
        if own.dollars > 0.0 {
            self.spent.add(own.dollars)?;
        }
        let words = json!({
            "said": own.said, "failed": own.failed, "left_out": own.left_out, "model": own.model, "host": own.host,
            "dollars": own.dollars, "asked_before": own.asked_before, "looked": own.looked, "seconds": own.seconds,
            "state": if own.failed.is_empty() { "thinking" } else { "failed" },
        });
        if let Some(then) = own.more.get("then").cloned() {
            self.change(place.id, |turn| drop(turn.more.insert("then".into(), then))); // the page sends it, with no edit too
        }
        let turn = self.reply(place, |reply| reply.extend(words.as_object().cloned().unwrap_or_default()));
        let (edits, offered) = got?;
        if place.halt.load(Ordering::Relaxed) {
            return Err(Wrong::new(crate::STOPPED));
        }
        if edits.is_empty() && offered.is_empty() {
            if place.who == Who::Depth
                && crate::build_queue::is_capability_gap(&own.said)
                && let Ok(item) = crate::build_queue::enqueue(&self.rig, base.name(), place.id, &own.message, &own.said)
            {
                self.reply(place, |reply| {
                    reply.insert("build_item".into(), item);
                });
            }
            if own.unsure {
                let why = own.failed.strip_prefix("Nothing was changed: ").unwrap_or(&own.failed);
                *gave_up = Some(if own.said.is_empty() { why.to_owned() } else { own.said });
            }
            return Ok(());
        }
        tell("said", &turn);
        self.land(place, own, &edits, offered, simple, (&base, &state, &sees), tell, began)
    }

    /// A tap on a version, at the moment that it comes.
    pub fn tapped(&self) -> u64 {
        let mut live = locked(&self.asks.live);
        live.last += 1;
        let place = live.last;
        live.picks.push(place);
        place
    }

    /// Waits until the questions before this one to the same model are answered, and what was picked before it is in the song.
    fn my_turn(&self, place: &Place) {
        let mut live = locked(&self.asks.live);
        let asked = |live: &Live| live.going.iter().any(|(own, _)| own.who == place.who && own.ticket < place.ticket);
        let before = |live: &Live| asked(live) || live.picks.iter().any(|own| *own < place.ticket);
        while before(&live) && !place.halt.load(Ordering::Relaxed) {
            live = self.asks.less.wait_timeout(live, Duration::from_secs(1)).unwrap_or_else(PoisonError::into_inner).0;
        }
    }

    /// The song that this answer goes by: the base of its turn, which the first question takes.
    fn begin(&self, place: &Place) -> Result<Sees, Wrong> {
        let _one = locked(&self.one); // so nothing is half in the song
        let known = self.turn(place.id).and_then(|turn| turn.pool).map(|pool| pool.base).unwrap_or_default();
        let base = if known.is_empty() {
            let now = std::fs::read(self.dir.join(PROJECT))?;
            self.remember(place.id, &now)?;
            let base = mark(&now);
            self.change(place.id, |turn| turn.pool.get_or_insert_default().base.clone_from(&base));
            base
        } else {
            known
        };
        for (own, begun) in &mut locked(&self.asks.live).going {
            *begun = *begun || own.ticket == place.ticket;
        }
        Ok(self.sees(place.id, base, place.who.key()))
    }

    fn sees(&self, id: i64, base: String, who: &'static str) -> Sees {
        Sees { before: id, state: Some((self.book.song(id, ""), base)), who }
    }

    /// The song of that state.
    fn as_of(&self, sees: &Sees) -> Result<Project, Wrong> {
        let mut project = self.load()?;
        if let Some((file, _)) = &sees.state {
            let held = std::fs::read(file)
                .map_err(|_| Wrong::new(format!("only the last {UNDOS} messages can be answered")))?;
            project.data = serde_json::from_slice(&held).map_err(|why| Wrong::new(why.to_string()))?;
        }
        Ok(project)
    }

    /// Whether `message` is handled deterministically by zpkt itself without calling any language model.
    pub fn is_local_command(&self, message: &str) -> bool {
        let spaced = py::spaced(message);
        let (words, _) = minds_of(&spaced);
        if words.is_empty() {
            return false;
        }
        if crate::ontology::parse_command(words).is_some() || crate::reference::wanted(words) {
            return true;
        }
        let aliases = crate::ontology::load_effective(&self.rig, &self.dir);
        let expanded = crate::ontology::expand_aliases(words, &aliases);
        let Ok(project) = self.load() else { return false };
        let state = words::state(&project);
        if heard::wanted(&expanded, &self.book.conversation()).is_some()
            || play::wanted(&expanded, &state, &self.hears(i64::MAX)).is_some()
            || solo::wanted(&expanded, &state)
            || time::said(&expanded, &state).is_some()
        {
            return true;
        }
        let last = self.book.conversation().pop().unwrap_or_default();
        py::yes(&last, "offer") && hears::yes(&expanded)
    }

    /// What zpkt answers without a model. None: it is a message for one. Else the edits that go with it, mostly none.
    fn by_zpkt(
        self: &Arc<Chat>,
        own: &mut Turn,
        state: &Row,
        tell: Tell,
        began: Instant,
    ) -> Result<Option<Vec<Edit>>, Wrong> {
        let tells = |what: &str, turn: &Turn| tell(what, &self.publish(turn));
        if let Some(cmd) = crate::ontology::parse_command(&own.message) {
            own.said = crate::ontology::run_command(&self.rig, &self.dir, cmd)?;
            own.took("answer", began);
        } else if let Some(what) = heard::wanted(&own.message, &self.book.conversation_before(own.id)) {
            self.who(own, what, state, began)?;
        } else if let Some(place) = play::wanted(&own.message, state, &self.hears(own.id)) {
            self.play(own, place, began)?;
        } else if solo::wanted(&own.message, state) {
            self.solo(own, state, &tells, began)?;
        } else if crate::reference::wanted(&own.message) {
            self.compare_reference(own, began)?;
        } else if let Some(got) = time::said(&own.message, state) {
            own.took("answer", began);
            return got.map(Some).map_err(Wrong::never);
        } else if let Some(edits) = self.measured(own)? {
            own.took("answer", began);
            return Ok(Some(edits));
        } else {
            return Ok(None);
        }
        Ok(Some(vec![]))
    }

    /// Compares the song's current mix against its attached reference track and logs the measurement.
    fn compare_reference(self: &Arc<Chat>, own: &mut Turn, began: Instant) -> Result<(), Wrong> {
        let Some(ref_rec) = crate::reference::load(&self.dir) else {
            own.said = "No reference track is attached to this song yet.".into();
            own.took("answer", began);
            return Ok(());
        };
        let song_file = self.known();
        let mix_path = if !song_file.is_empty() && Path::new(&song_file).is_file() {
            PathBuf::from(song_file)
        } else {
            let built = self.whole_of(&Sees::default());
            if built.is_empty() || !Path::new(&built).is_file() {
                own.said = "Render the song first so it can be compared to the reference.".into();
                own.took("answer", began);
                return Ok(());
            }
            PathBuf::from(built)
        };
        let song_sheet = crate::reference::measure_file(&mix_path)?;
        let ref_name = ref_rec.get("name").and_then(Value::as_str).unwrap_or("reference");
        let comparison = crate::reference::compare_sheets(&song_sheet, &ref_rec["sheet"], ref_name);
        if let Ok(project) = self.load() {
            let log_file = zpkt_project::logbook::file(&self.rig);
            let _ =
                zpkt_project::logbook::heard(&log_file, &project, "reference", (0.0, project.end_beat()), &comparison);
        }
        own.said = comparison["summary"].as_str().unwrap_or("Compared against reference.").to_owned();
        own.took("answer", began);
        Ok(())
    }

    fn told_by_zpkt(
        self: &Arc<Chat>,
        place: &Place,
        mut own: Turn,
        edits: &[Edit],
        (base, state, sees): (&Project, &Row, &Sees),
        tell: Tell,
        began: Instant,
    ) -> Result<(), Wrong> {
        self.reply(place, |reply| {
            reply.insert("by".into(), "zpkt".into());
            reply.insert("said".into(), own.said.clone().into());
        });
        own.pool.get_or_insert_default().by = vec!["zpkt".into()];
        if edits.is_empty() {
            self.publish(&own);
            return Ok(());
        }
        let needs = Needed::default();
        let asking = Asking { project: base, state, needs: &needs, minds: &[], began, sees };
        let offered = self.choices(&mut own, edits, &asking);
        let one = locked(&self.one);
        if !offered.is_empty() {
            if place.era != self.asks.era.load(Ordering::Relaxed) {
                return Err(Wrong::new(ASIDE));
            }
            let keys = self.add_to_the_pool(place, "zpkt", offered, base, tell)?;
            drop(one);
            let _line = locked(&self.asks.line);
            self.heard_in_turn(place, &keys, (base, state, sees), tell, began)?;
            return Ok(());
        }
        if !self.may_make(place)? {
            if own.here {
                return Err(Wrong::new("the song changed while I measured. Send it again"));
            }
            if place.era != self.asks.era.load(Ordering::Relaxed) {
                return Err(Wrong::new(ASIDE));
            }
            let edits = that_change(edits);
            let (after, lines) = tried(base, &edits)?;
            let changed = words::in_words(&edits, state, &words::state(&after), true);
            let row =
                json!({"edits": edits, "lines": lines, "changed": changed, "doubts": own.doubts, "called": own.called});
            let new = row.as_object().cloned().into_iter().collect();
            let keys = self.add_to_the_pool(place, "zpkt", new, base, tell)?;
            drop(one);
            let _line = locked(&self.asks.line);
            self.heard_in_turn(place, &keys, (base, state, sees), tell, began)?;
            return Ok(());
        }
        let said = std::mem::take(&mut own.said);
        self.makes(place, &mut own, edits, base, tell, began)?;
        drop(one);
        self.measure_again(&mut own, &|_, _| {});
        self.reply(place, |reply| {
            reply.insert("said".into(), format!("{said} {}", own.said).trim().to_owned().into());
        });
        own.said.clear();
        self.publish(&own);
        Ok(())
    }

    /// The small model on this machine. And whether the message is as simple as those that it is good at.
    fn by_the_small_one(
        &self,
        own: &mut Turn,
        base: &Project,
        state: &Row,
        sees: &Sees,
        tell: Tell,
        began: Instant,
    ) -> Result<(Vec<Edit>, bool), Stop> {
        let here = self.here.as_ref().ok_or_else(|| Wrong::new("no small model is named"))?;
        let (song, needs) = (checks::song_of(state), self.needed(&own.message, state, sees));
        let has_tracks = state.get("tracks").and_then(Value::as_array).is_some_and(|ts| {
            ts.iter().any(|t| {
                t.get("kind").and_then(Value::as_str) != Some("main")
                    && t.get("name").and_then(Value::as_str).is_some_and(|n| !n.eq_ignore_ascii_case("Main"))
            })
        });
        if !has_tracks || song.tracks.is_empty() {
            return Err(Wrong::new("This song has no tracks yet").into());
        }
        if !needs.told.is_empty() || !needs.shut.is_empty() {
            return Err(Wrong::new("Lightning (LFM3) can't make this kind of edit. Passing to Superfast").into());
        }
        let opts = load_options(&self.rig);
        if self.rig.daw_chat_passes_on
            && !opts.ask_all_tiers
            && (offline::needs_context_or_group(&song, &own.message)
                || offline::needs_creative_or_open(&song, &own.message))
        {
            return Err(Wrong::new("I'm not sure that I read this right").into());
        }
        here.pick();
        if !here.open() {
            tell("starting", &self.turn(own.id).unwrap_or_default());
        }
        let (edits, left) = offline::edits(base, &song, &own.message, here)?;
        let edits: Vec<Edit> = edits.iter().map(|edit| words::whole(edit, base)).collect();
        if offline::verify_edits(&song, state, &own.message, &edits).is_err() {
            return Err(Wrong::new("I'm not sure that I read this right").into());
        }
        let rules = self.rules(&own.message, state, sees); // it reads this message alone, so zpkt looks after them
        if let Some(says) = standing::first_broken(&rules, &edits) {
            return Err(Wrong::never(format!("You said \"{says}\", and this would do that")).into()); // for the person to settle
        }
        tried(base, &edits)?;
        own.model = here.label();
        own.host = "this Mac".into();
        let simple = offline::why_not(&song, &own.message).is_empty() && left.is_empty() && rules.is_empty();
        own.left_out = left.into_iter().map(|part| doubt(part, "LFM3 left this open".into())).collect();
        own.took("answer", began);
        Ok((edits, simple))
    }

    fn by_a_large_one(
        self: &Arc<Chat>,
        place: &Place,
        own: &mut Turn,
        base: &Project,
        state: &Row,
        sees: &Sees,
        began: Instant,
    ) -> Result<(Vec<Edit>, Vec<Row>), Stop> {
        let needs = self.needed(&own.message, state, sees);
        let minds = match place.who {
            Who::Superfast => vec![&SUPERFAST, &POWER],
            Who::Power => vec![&POWER, &DEPTH],
            Who::Depth => vec![&DEPTH],
            _ if place.careful => vec![&DEPTH],
            _ => needs.minds(vec![&SUPERFAST, &POWER]),
        };
        let ways = ways_for(&own.message, state, &needs, None, true);
        let asking = Asking { project: base, state, needs: &needs, minds: &minds, began, sees };
        if !ways.is_empty() {
            return Ok((vec![], self.ways(own, &asking, &ways)?));
        }
        let (edits, meanings) = self.answer(own, &asking, true)?;
        let offered = if meanings.is_empty() { self.choices(own, &edits, &asking) } else { meanings };
        Ok((if offered.is_empty() { edits } else { vec![] }, offered))
    }

    // ---- into the turn ------------------------------------------------------------------------------------------------------

    /// May an answer go into the song by itself? Only while nothing else could be meant: one model was asked, nothing was made
    /// or picked, no newer message is thought about, and the song is still the one that it read. Who passed the message on doesn't
    /// count. The caller has the song's lock.
    fn may_make(&self, place: &Place) -> Result<bool, Wrong> {
        let now = mark(&std::fs::read(self.dir.join(PROJECT))?);
        let live = locked(&self.asks.live);
        let other_turn_begun = live.going.iter().any(|(own, begun)| own.id != place.id && *begun);
        let Some(turn) = live.turns.get(&place.id) else { return Ok(false) };
        let Some(pool) = &turn.pool else { return Ok(false) };
        let later = |id: i64| id > place.id;
        let has_later_turn = live.turns.keys().copied().any(later) || self.book.turns().iter().map(id_of).any(later);
        Ok(can_auto_apply(AutoApplyCheck {
            base_matches_now: pool.base == now,
            non_passed_replies: pool.replies.iter().filter(|reply| !words::passed(reply)).count(),
            has_versions: !turn.versions.is_empty(),
            has_kept: !turn.kept.is_empty(),
            has_lines: !turn.lines.is_empty(),
            has_later_turn,
            other_turn_begun,
            goes_on: self.goes_on(place),
        }))
    }

    fn goes_on(&self, place: &Place) -> bool {
        place.era == self.asks.era.load(Ordering::Relaxed) && !place.halt.load(Ordering::Relaxed)
    }

    /// Puts these edits into the song. The caller has its lock, and `own` is what the turn becomes.
    fn makes(
        self: &Arc<Chat>,
        place: &Place,
        own: &mut Turn,
        edits: &[Edit],
        base: &Project,
        tell: Tell,
        began: Instant,
    ) -> Result<(), Wrong> {
        let old = std::fs::read(self.dir.join(PROJECT))?;
        self.reply(place, |reply| {
            reply.insert("made".into(), json!(["after"]));
        });
        let done = self.make(own, edits, base, &|what, turn| tell(what, &self.publish(turn)), began, None);
        if done.is_err() && !own.lines.is_empty() {
            self.taken_back(own, &old)?;
        }
        if own.lines.is_empty() {
            self.reply(place, |reply| {
                reply.shift_remove("made");
                // "Should I delete Vocals?", "It is like that already": there is no card that could show it
                let said = [py::said(reply, "said"), own.said.clone()];
                reply.insert(
                    "said".into(),
                    said.into_iter().filter(|text| !text.is_empty()).collect::<Vec<_>>().join(" ").into(),
                );
            });
        }
        self.publish(own);
        done
    }

    /// The song is put back as it was, and so is what the turn says of it.
    fn taken_back(&self, own: &mut Turn, old: &[u8]) -> Result<(), Wrong> {
        let made = std::fs::read(self.book.song(own.id, &own.kept)).unwrap_or_default();
        if !self.swap(&made, old)? {
            self.take_out(&own.row())?; // another program's edit came after it, and stays
        }
        (own.edits, own.lines, own.changed) = (vec![], vec![], vec![]);
        own.kept.clear();
        self.publish(own);
        self.save_turn(own.id)?;
        Ok(())
    }

    #[expect(clippy::too_many_arguments, reason = "an answer, and all that it goes by")]
    fn land(
        self: &Arc<Chat>,
        place: &Place,
        mut own: Turn,
        edits: &[Edit],
        offered: Vec<Row>,
        simple: bool,
        (base, state, sees): (&Project, &Row, &Sees),
        tell: Tell,
        began: Instant,
    ) -> Result<(), Wrong> {
        own.said.clear(); // the reply has it. What zpkt itself has to tell of the edits comes here
        own.pool.get_or_insert_default().by = vec![place.who.key().into()];
        let one = locked(&self.one);
        if place.era != self.asks.era.load(Ordering::Relaxed) {
            return Err(Wrong::new(ASIDE));
        }
        let moves = edits.iter().any(|edit| ["copy", "move", "repeat"].contains(&py::said(edit, "do").as_str()));
        let hears = play::about_hearing(&own.message);
        // To hear bars again changes nothing. So where clips move for such a message, or with a doubt, the person picks first.
        let simple = simple && !(moves && (hears || !own.doubts.is_empty()));
        if offered.is_empty() && simple && self.may_make(place)? {
            return self.makes(place, &mut own, edits, base, tell, began);
        }
        let mut new = offered;
        if new.is_empty() {
            let edits = that_change(edits);
            let (after, lines) = tried(base, &edits)?;
            let changed = words::in_words(&edits, state, &words::state(&after), true);
            let row =
                json!({"edits": edits, "lines": lines, "changed": changed, "doubts": own.doubts, "called": own.called});
            new.extend(row.as_object().cloned());
        }
        let keys = self.add_to_the_pool(place, place.who.key(), new, base, tell)?;
        if moves && hears && !keys.is_empty() {
            self.reply(place, |reply| {
                let said = py::said(reply, "said");
                let how = "This would change the song, so it waits for your pick. Only to hear bars again, type \"loop bars 9 to 16\".";
                reply.insert("said".into(), format!("{said} {how}").trim().into());
            });
        }
        drop(one); // from here on a pick needn't wait
        let _line = locked(&self.asks.line);
        self.heard_in_turn(place, &keys, (base, state, sees), tell, began)?;
        if keys.len() == 1 || !self.leads(place) {
            return Ok(());
        }
        // several meanings that sound the same are one edit, and that is made like any clear one
        let turn = self.turn(place.id).unwrap_or_default();
        let [left] = turn.versions.as_slice() else { return Ok(()) };
        if !py::yes(left, "says") || !simple {
            return Ok(());
        }
        let (left, _one) = (left.clone(), locked(&self.one));
        self.change(place.id, |turn| turn.versions.clear());
        if !self.may_make(place)? {
            self.change(place.id, |turn| turn.versions = vec![left]);
            return Ok(());
        }
        own.called = py::said(&left, "called");
        own.doubts = rows(&left, "doubts");
        self.makes(place, &mut own, &rows(&left, "edits"), base, tell, began)
    }

    /// Adds versions to a turn, and answers their keys. One that does the same as another is not added: that one has two makers.
    /// The caller has the song's lock.
    fn add_to_the_pool(
        &self,
        place: &Place,
        who: &str,
        new: Vec<Row>,
        base: &Project,
        tell: Tell,
    ) -> Result<Vec<String>, Wrong> {
        let does = |row: &Row| tried(base, &rows(row, "edits")).map(|(after, _)| after);
        let turn = self.turn(place.id).unwrap_or_default();
        let mut all = turn.versions.clone();
        if all.is_empty() && !turn.edits.is_empty() {
            all.push(as_version(&turn));
        }
        let mut known: Vec<(String, Project)> =
            all.iter().filter_map(|row| Some((py::said(row, "name"), does(row).ok()?))).collect();
        let mut next = turn.pool.as_ref().map_or(0, |pool| pool.keys);
        let (mut made, mut added) = (Vec::new(), Vec::new());
        for mut row in new {
            let after = does(&row)?;
            if time::same_song(&after, base) {
                continue;
            }
            if let Some((key, _)) = known.iter().find(|(_, own)| time::same_song(own, &after)) {
                for own in all.iter_mut().filter(|own| own["name"] == key.as_str()) {
                    let mut by = texts(own, "by");
                    by.extend((!by.iter().any(|by| by == who)).then(|| who.to_owned()));
                    own.insert("by".into(), json!(by));
                }
                made.push(key.clone());
                continue;
            }
            let key = called::key(next);
            next += 1;
            let own = py::said(&row, "called");
            called::give(&mut row, &own, &all);
            for (name, value) in
                [("name", json!(key)), ("by", json!([who])), ("after", "".into()), ("louder", Value::Null)]
            {
                row.insert(name.into(), value);
            }
            row.insert("no_sound".into(), "".into());
            known.push((key.clone(), after));
            all.push(row);
            made.push(key.clone());
            added.push(key);
        }
        if made.is_empty() {
            self.reply(place, |reply| {
                if !py::yes(reply, "said") {
                    reply.insert("said".into(), "That would change nothing.".into());
                }
            });
            return Ok(vec![]);
        }
        self.reply(place, |reply| {
            reply.insert("made".into(), json!(made));
        });
        let turn = self.change(place.id, |turn| {
            turn.versions = all;
            turn.pool.get_or_insert_default().keys = next;
            if turn.kept == "before" {
                // it was made and taken back: it is one of the versions now
                (turn.edits, turn.lines, turn.changed) = (vec![], vec![], vec![]);
                turn.after.clear();
                turn.doubts.clear();
            }
        });
        tell("versions", &turn);
        Ok(added)
    }

    /// Renders versions of a turn, all at the same bars, and the song without them beside those.
    fn heard_in_turn(
        self: &Arc<Chat>,
        place: &Place,
        keys: &[String],
        (base, state, sees): (&Project, &Row, &Sees),
        tell: Tell,
        began: Instant,
    ) -> Result<(), Wrong> {
        if keys.is_empty() {
            return Ok(());
        }
        let leads = self.leads(place);
        let mut own = self.turn(place.id).unwrap_or_default();
        own.halt = None;
        let edits_of = |turn: &Turn, keys: &[String]| -> Vec<Vec<Edit>> {
            let wanted = |row: &&Row| keys.contains(&py::said(row, "name"));
            turn.versions.iter().filter(wanted).map(|row| rows(row, "edits")).collect()
        };
        let mut keys = keys.to_vec();
        let new = edits_of(&own, &keys);
        let every = own.versions.iter().map(|row| rows(row, "edits")).collect::<Vec<_>>();
        let mut songs = vec![state.clone()];
        for edits in &every {
            songs.push(words::state(&tried(base, edits)?.0));
        }
        let songs: Vec<&Row> = songs.iter().collect();
        let there = own.bars.filter(|_| !own.before.is_empty());
        let unheard = |bars: (i64, i64)| new.iter().any(|edits| !words::heard_in(edits, &songs, bars));
        if there.is_some_and(unheard)
            && let Some(bars) = words::for_all(&every, &songs, None)
        {
            // the bars of before don't have the new ones in them: all of them move to where each is heard
            keys = own.versions.iter().map(|row| py::said(row, "name")).collect();
            own.bars = Some(bars);
            own.before.clear();
            own.said = format!("These play {}, where you hear all of them.", named(own.bars));
        }
        let long = matches!(place.who, Who::Superfast | Who::Power | Who::Depth) && new.len() > 1;
        let most = if long && !self.needed(&own.message, state, sees).ways(&own.message, state).is_empty() {
            ROUND
        } else {
            4
        };
        let (begin, end) = if let Some((first, last)) = own.bars.filter(|_| there.is_some() || !own.said.is_empty()) {
            ((first - 1) as f64 * BAR, (last as f64 * BAR).min(base.end_beat()).max(first as f64 * BAR))
        } else {
            let flat: Vec<Edit> = new.iter().flatten().cloned().collect();
            let (mut bars, stays) = self.place_of(&mut own, &flat, &songs, state);
            if most > 4 && !stays {
                bars = words::for_a_round(&flat, state, bars, most);
            }
            let (begin, end, _) = span(bars, base, most, stays);
            (begin, end)
        };
        own.bars = Some(bars_between(begin, end));
        if own.song_before.is_empty() || !Path::new(&own.song_before).is_file() {
            own.song_before = self.whole_of(sees);
        }
        if own.before.is_empty()
            && let Some(sound) = cut(&own.song_before, begin, Some(end), base.tempo())
        {
            own.before = self.write(own.id, "before", sound)?;
        }
        let old = cut(&own.before, 0.0, None, base.tempo());
        let edited: HashSet<String> = every.iter().flatten().map(|edit| track_of(edit).to_owned()).collect();
        let (mut gone, mut sounds) = (Vec::<Gone>::new(), old.clone().into_iter().collect::<Vec<Sound>>());
        for key in keys {
            if !self.goes_on(place) {
                break; // nobody can see them any more
            }
            let turn = self.turn(place.id).unwrap_or_default();
            let Some(row) = turn.versions.iter().find(|row| py::said(row, "name") == key) else { continue };
            let span = (begin, end, base.tempo());
            let lines = texts(row, "lines");
            let (made, without) = self.variant(&lines, begin + BAR, &own.message, span, sees);
            for one in &without {
                if !gone.contains(one) {
                    gone.push(one.clone());
                }
            }
            self.goes_without(&mut own, &gone, &edited);
            let (mut after, mut louder, mut no_sound) = (String::new(), None, String::new());
            match made {
                Err(why) => no_sound = why,
                Ok(new) => {
                    let file = self.write(own.id, &key, new)?;
                    let new = cut(&file, 0.0, None, base.tempo())
                        .ok_or_else(|| Wrong::new("a sound that was just written can't be read"))?;
                    let like = |one: &Sound| !ears::compared(Some(&one.sides), Some(&new.sides)).is_empty();
                    if py::yes(row, "says") && leads && sounds.iter().any(like) {
                        self.change(place.id, |turn| turn.versions.retain(|row| py::said(row, "name") != key));
                        self.reply(place, |reply| {
                            let made: Vec<String> =
                                texts(reply, "made").into_iter().filter(|own| *own != key).collect();
                            reply.insert("made".into(), json!(made));
                        });
                        continue;
                    }
                    louder = old.as_ref().and_then(|old| old.louder(&new));
                    let same = ears::compared(old.as_ref().map(|old| &old.sides), Some(&new.sides));
                    sounds.push(new);
                    if same.is_empty() || !time::times(&lines).is_empty() {
                        after = file;
                    } else {
                        no_sound = no_difference(&rows(row, "edits"), &without, own.bars);
                    }
                }
            }
            own.took_first("playing", began);
            let turn = self.change(place.id, |turn| {
                turn.bars = own.bars;
                (turn.before, turn.song_before) = (own.before.clone(), own.song_before.clone());
                (turn.missing, turn.without) = (own.missing.clone(), own.without.clone());
                turn.said.clone_from(&own.said);
                if let Some(line) = own.short.get("missing") {
                    turn.short.insert("missing".into(), line.clone());
                }
                if !turn.seconds.contains_key("playing") {
                    turn.seconds.extend(own.seconds.clone());
                }
                if let Some(row) = turn.versions.iter_mut().find(|row| py::said(row, "name") == key) {
                    row.insert("after".into(), after.into());
                    row.insert("louder".into(), json!(louder));
                    row.insert("no_sound".into(), no_sound.into());
                }
            });
            tell("version", &turn);
        }
        tell("whole", &self.turn(place.id).unwrap_or_default());
        Ok(())
    }

    // ---- a pick -------------------------------------------------------------------------------------------------------------

    /// Puts a version of a turn into the song, in place of the one of this turn that is there. `name` is its key, or "before" or
    /// "now" for none. It is refused while something later stands on it. If the song isn't the one that the version was heard on, the
    /// versions are made anew first, and nothing goes in.
    /// `place`: where it stands among the taps (`tapped`). On a busy machine a thread that started later can be the first.
    pub fn pick(self: &Arc<Chat>, id: i64, name: &str, heard: &str, place: u64, tell: Tell) -> Result<Turn, Wrong> {
        let began = Instant::now();
        let mut live = locked(&self.asks.live);
        while live.picks.iter().any(|own| *own < place) {
            live = self.asks.less.wait(live).unwrap_or_else(PoisonError::into_inner);
        }
        drop(live);
        let one = locked(&self.one);
        locked(&self.asks.live).picks.retain(|own| *own != place); // who came later waits for the song from here on
        self.asks.less.notify_all();
        let turn = self.turn(id).ok_or_else(|| Wrong::new("this message changed nothing"))?;
        if turn.pool.is_none() {
            drop(one);
            return self.keep(id, name, tell);
        }
        let old = old_of(&turn);
        let version = turn.versions.iter().find(|row| py::said(row, "name") == name).cloned();
        let clear = turn.versions.is_empty() && !turn.edits.is_empty() && name == "after";
        let made_from = turn.pool.as_ref().map(|pool| pool.base.as_str()).unwrap_or_default();
        let kept = if turn.kept.is_empty() { old } else { &turn.kept };
        // Validate version/stale/no-op before reading files from disk
        match decide_pick(PickContext {
            name,
            old,
            kept: &turn.kept,
            heard,
            base_mark: made_from,
            version_exists: version.is_some(),
            clear_after: clear,
            stood: false,
            later_turn_stands: false,
            now_matches_base: true,
            mine_matches_now: false,
        }) {
            PickDecision::Reject(why) => return Err(Wrong::new(why)),
            PickDecision::NoOp => return Ok(turn),
            PickDecision::RerenderAnew | PickDecision::Apply { .. } => {}
        }
        let now = std::fs::read(self.dir.join(PROJECT))?;
        let base = std::fs::read(self.book.song(id, "")).map_err(|_| {
            Wrong::new(format!("only versions of the last {UNDOS} messages can still go into the song"))
        })?;
        let (row, stood) = (turn.row(), stands(&turn.row()));
        let later_turn_stands = has_later_standing_turn(&self.book.turns(), &row);
        let mine = std::fs::read(self.book.song(id, kept)).is_ok_and(|made| made == now);
        let use_base_swap = match decide_pick(PickContext {
            name,
            old,
            kept: &turn.kept,
            heard,
            base_mark: made_from,
            version_exists: version.is_some(),
            clear_after: clear,
            stood,
            later_turn_stands,
            now_matches_base: now == base,
            mine_matches_now: mine,
        }) {
            PickDecision::Reject(why) => return Err(Wrong::new(why)),
            PickDecision::NoOp => return Ok(turn),
            PickDecision::RerenderAnew => {
                drop(one);
                return self.anew(id, tell, began);
            }
            PickDecision::Apply { use_base_swap } => use_base_swap,
        };
        let mut own = turn.clone();
        own.kept = name.into();
        if own.said == LISTEN {
            own.said.clear(); // that was done
        }
        let done = self.swaps(&mut own, &row, name, old, version.as_ref(), use_base_swap, &base, tell, began);
        if let Err(why) = done {
            // the one that was there stays, unless another program has changed the song meanwhile: then none is in it
            let there = std::fs::read(self.dir.join(PROJECT))?;
            let made = std::fs::read(self.book.song(id, name)).is_ok_and(|made| made == there);
            let stays = there == now || ((there == base || made) && self.swap(&there, &now)?);
            self.change(id, |to| {
                let (versions, pool) = (std::mem::take(&mut to.versions), to.pool.take());
                *to = turn.clone();
                (to.versions, to.pool) = (versions, pool);
                to.pool.get_or_insert_default().land = land_of(&row);
                if stood && !stays {
                    to.kept = old.into();
                    (to.edits, to.lines, to.changed) = (vec![], vec![], vec![]);
                }
            });
            self.save_turn(id)?;
            return Err(why);
        }
        self.publish(&own);
        let turn = self.save_turn(id)?;
        self.forget(id);
        Ok(turn)
    }

    /// No question of this turn is on its way: the book has it.
    fn forget(&self, id: i64) {
        let mut live = locked(&self.asks.live);
        if !live.going.iter().any(|(own, _)| own.id == id) {
            live.turns.remove(&id);
        }
    }

    #[expect(clippy::too_many_arguments, reason = "what was there, and what goes in")]
    fn swaps(
        self: &Arc<Chat>,
        own: &mut Turn,
        was: &Row,
        name: &str,
        old: &str,
        version: Option<&Row>,
        mine: bool,
        base: &[u8],
        tell: Tell,
        began: Instant,
    ) -> Result<(), Wrong> {
        let tells = |what: &str, turn: &Turn| tell(what, &self.publish(turn));
        if name == old {
            let now = std::fs::read(self.dir.join(PROJECT))?;
            own.kept = name.into();
            if !own.versions.is_empty() {
                (own.edits, own.lines, own.changed) = (vec![], vec![], vec![]);
                own.after.clear();
                own.doubts.clear();
            }
            if stands(was) {
                self.about_to(own, &now)?;
                if !(mine && self.swap(&now, base)?) {
                    self.take_out(was)?;
                }
            }
            let known = self.known();
            own.song = if known.is_empty() { own.song_before.clone() } else { known };
        } else {
            if mine {
                let now = std::fs::read(self.dir.join(PROJECT))?;
                let mut next = own.clone();
                if let Some(version) = version {
                    (next.edits, next.lines) = (rows(version, "edits"), texts(version, "lines"));
                }
                self.about_to(&next, &now)?;
                if !self.swap(&now, base)? {
                    return Err(Wrong::new("another program changed the song just now. Pick again"));
                }
            }
            if self.made_before(own, name, version)? {
                self.stands_now(own)?;
            } else {
                let edits = version.map_or_else(|| own.edits.clone(), |version| rows(version, "edits"));
                own.lines.clear();
                self.make(own, &edits, &self.load()?, &tells, began, version)?;
                if own.lines.is_empty() {
                    return Err(Wrong::new("this version changes nothing in the song"));
                }
                own.kept = name.into();
                return Ok(());
            }
        }
        own.took("edits", began);
        own.took("whole", began);
        tells("whole", own);
        Ok(())
    }

    /// The versions of a turn on the song of now: made, heard and told anew.
    fn anew(self: &Arc<Chat>, id: i64, tell: Tell, began: Instant) -> Result<Turn, Wrong> {
        let one = locked(&self.one);
        let now = std::fs::read(self.dir.join(PROJECT))?;
        for key in self.turn(id).iter().flat_map(|turn| turn.versions.iter().map(|row| py::said(row, "name"))) {
            let _ = std::fs::remove_file(self.book.song(id, &key)); // made on the song of before, if it was
        }
        let _ = std::fs::remove_file(self.book.song(id, "after"));
        self.remember(id, &now)?;
        let sees = self.sees(id, mark(&now), "");
        let base = self.as_of(&sees)?;
        let state = self.state(&base, &sees);
        let turn = self.change(id, |turn| {
            if turn.versions.is_empty() {
                turn.versions.push(as_version(turn));
            }
            for row in &mut turn.versions {
                row.insert("after".into(), "".into());
                let edits = rows(row, "edits");
                let why = match tried(&base, &edits) {
                    Ok((after, lines)) => {
                        row.insert(
                            "changed".into(),
                            json!(words::in_words(&edits, &state, &words::state(&after), true)),
                        );
                        row.insert("lines".into(), json!(lines));
                        String::new()
                    }
                    Err(why) => why.why,
                };
                row.insert("no_sound".into(), why.into());
            }
            (turn.edits, turn.lines, turn.changed) = (vec![], vec![], vec![]);
            (turn.kept, turn.after, turn.before) = Default::default();
            (turn.song, turn.song_before, turn.no_sound) = Default::default();
            (turn.said, turn.silent) = (LISTEN.into(), String::new());
            turn.pool.get_or_insert_default().base = mark(&now);
        });
        self.save_turn(id)?;
        tell("versions", &turn);
        drop(one);
        let good = |row: &&Row| !py::yes(row, "no_sound");
        let keys: Vec<String> = turn.versions.iter().filter(good).map(|row| py::said(row, "name")).collect();
        let place = Place {
            ticket: 0,
            id,
            who: Who::Lightning, // nobody is asked
            careful: false,
            at: usize::MAX,
            era: self.asks.era.load(Ordering::Relaxed),
            halt: Arc::default(),
        };
        let _line = locked(&self.asks.line);
        let failed: Vec<Row> = turn.versions.iter().filter(|row| !good(row)).cloned().collect();
        let heard = self.change(id, |turn| turn.versions.retain(|row| !py::yes(row, "no_sound")));
        let done = if heard.versions.is_empty() {
            Ok(())
        } else {
            self.heard_in_turn(&place, &keys, (&base, &state, &sees), tell, began)
        };
        self.change(id, |turn| {
            turn.versions.extend(failed);
            turn.versions
                .sort_by_key(|row| (row["name"] != "after", py::said(row, "name").len(), py::said(row, "name")));
            turn.said = LISTEN.into();
        });
        let turn = self.save_turn(id)?;
        self.forget(id);
        done?;
        Ok(turn)
    }

    // ---- the song and its book ------------------------------------------------------------------------------------------------

    /// What is about to change, before it does. `next` is the turn as it will be.
    pub(super) fn about_to(&self, next: &Turn, old: &[u8]) -> Result<(), Wrong> {
        let row = json!({"of": next.id, "was": mark(old), "turn": next.row()});
        self.book.add("about", row.as_object().cloned().unwrap_or_default())
    }

    /// It is in the song now, after all that stands there.
    pub(super) fn stands_now(&self, turn: &mut Turn) -> Result<(), Wrong> {
        let most = self.book.turns().iter().filter(|row| id_of(row) != turn.id).map(land_of).max().unwrap_or(0);
        let pool = turn.pool.get_or_insert_default();
        pool.land = pool.land.max(most + 1);
        self.publish(turn);
        self.save_turn(turn.id)?;
        Ok(())
    }

    /// Makes the book agree with the song, where the program was killed between the two. For who starts the page: nobody else may
    /// be at work on the song.
    pub fn settle(&self) -> Result<(), Wrong> {
        let _one = locked(&self.one);
        let all = self.book.rows();
        if let Some(at) = pending_about_index(&all) {
            let now = std::fs::read(self.dir.join(PROJECT))?;
            let (was, next) = (py::said(&all[at], "was"), held(&all[at], "turn"));
            let base = std::fs::read(self.book.song(id_of(&next), "")).unwrap_or_default();
            let song: Value = serde_json::from_slice(&now).unwrap_or_default();
            let edits: Vec<String> = list(&song, "edits").iter().map(py::text_of).collect();
            let most = self.book.turns().iter().map(land_of).max().unwrap_or(0);
            if let Some(turn) = settle_interrupted_turn(&next, &was, &mark(&now), &edits, now == base, most) {
                self.book.add("turn", turn.row())?;
            }
            self.book.add("settled", Row::new())?;
        }
        // questions that nobody will answer any more
        let why =
            "zpkt was started anew before the answer came. Nothing was changed. Send it again if you still want it";
        let known: HashSet<i64> = self.book.turns().iter().map(id_of).collect();
        for turn in settle_abandoned_turns(&all, &self.book.since_new(), &known, why) {
            self.book.add("turn", turn.row())?;
        }
        Ok(())
    }
}

/// Why a version sounds like the song without it.
pub(super) fn no_difference(edits: &[Edit], without: &[Gone], bars: Option<(i64, i64)>) -> String {
    let own = |gone: &&Gone| edits.iter().any(|edit| track_of(edit) == gone.track);
    let mute: Vec<&String> = without.iter().filter(own).map(|gone| &gone.track).collect();
    if mute.is_empty() {
        format!("it changes nothing that is heard in {}", named(bars))
    } else {
        format!("zpkt daw can't play {} yet", ears::some(&mute))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn options_roundtrip_and_enabled_tiers() {
        let dir = std::env::temp_dir().join(format!("zpkt-pool-opts-test-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let mut rig = Rig::now().unwrap();
        rig.data_dir = dir.clone();
        rig.daw_chat_offline = Some("http://127.0.0.1:8081".into());
        rig.daw_chat_claude = "claude-sonnet-4-6".into();
        rig.daw_chat_smart = "claude-opus-4-6".into();

        assert_eq!(load_options(&rig), ChatOptions::default());
        assert_eq!(enabled_tiers(&rig, ChatOptions::default()), vec![Who::Lightning, Who::Superfast, Who::Power]);

        let both = ChatOptions { cascade_smart_slow: true, ask_all_tiers: true };
        save_options(&rig, both).unwrap();
        assert_eq!(load_options(&rig), both);
        assert_eq!(enabled_tiers(&rig, both), vec![Who::Lightning, Who::Superfast, Who::Power, Who::Depth]);

        // Without offline model configured, enabled_tiers skips Lightning cleanly
        rig.daw_chat_offline = None;
        assert_eq!(enabled_tiers(&rig, both), vec![Who::Superfast, Who::Power, Who::Depth]);
        let _ = std::fs::remove_dir_all(&dir);
    }
}
