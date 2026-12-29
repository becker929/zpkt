//! Examples for the edit model's training, which a person approves one at a time: the page at `/daw/examples`.
//!
//! A model learns from pairs: an order in plain words, and the edit that it means. Real orders are on this machine already:
//!
//! ```text
//! <data_dir>/daw/shadow.jsonl        what agents asked in shadow mode, with their edit and the model's (crate::shadow)
//! <data_dir>/daw/transcripts.jsonl   what a person asked agents before that (scripts/compile_transcripts.py)
//! <data_dir>/daw/live-edits.jsonl    what those agents did in Live, read as edits by `python -m zpkt.daw.from_live`
//! ```
//!
//! An agent's edit can be wrong, and so can the model's. So nothing goes into the data until a person says so. This module
//! picks the example whose answer teaches the most (`queue`), offers every edit that its words ask for (`shown`), reads
//! what a person writes instead (`written`), and keeps the answers (`decide`, `undo`). It trains nothing.
//!
//! An example is a whole message, and its answer is a list of edits. The model reads one sentence at a time, so an approved
//! example becomes a pair for each piece of the message whose words say its edit in full (`orders::examples_of`). What a
//! person wrote as the answer makes pairs of its own. An answer that makes none is kept all the same.
//!
//! What it writes is in `<data_dir>/daw/examples`, readable by its owner alone:
//!
//! ```text
//! decisions.jsonl     every answer, in order. Lines are only ever added: `undone` takes the one before it back
//! train.jsonl         the approved examples to train on, in the form of the model that reads them (crate::say_daw)
//! test_yours.jsonl    approved ones that are never trained on, in the person's own words
//! test_agents.jsonl   the same in an agent's words
//! answers.jsonl       what the model said to orders that it was not asked at the time
//! ```
//!
//! The three with examples are made anew from the decisions each time.

use std::collections::{BTreeSet, HashMap, HashSet};
use std::path::{Path, PathBuf};
use std::sync::{Arc, LazyLock, Mutex, MutexGuard, PoisonError, TryLockError};

use serde_json::{Value, json};
use zpkt_base::json::fingerprint;
use zpkt_base::rig::Rig;

use crate::locked::{Locked, Side, hash};
use crate::no::{self, No};
use crate::orders::{self, Edit, Piece, edit as row};
use crate::planlog::at;
use crate::project::{self, Project};
use crate::py::{self, Row};
use crate::say::{self, Ask};
use crate::{by_agent, clock, files, model, rx, words};

const HOLD_OUT: u64 = 5; // one session in so many is for testing, and is never trained on. So are the locked songs
const AT_RANDOM: usize = 5; // one example in so many is picked at random, from those sessions, and not for what it teaches
const ENOUGH: usize = 100; // so many new examples to train on, and it is time to ask whether to train
const IN_A_ROW: usize = 100; // so many right edits one after the other: the bar to apply that kind without an agent
const LIVE_SHOWN: usize = 2000; // letters of a call to Live on the page

pub fn home() -> Result<PathBuf, No> {
    Ok(crate::home()?.join("examples"))
}

fn text(row: &Row, name: &str) -> String {
    py::said(row, name)
}

fn texts(value: &Value) -> Vec<String> {
    value.as_array().into_iter().flatten().map(py::text_of).collect()
}

fn rows(value: &Value) -> Vec<Row> {
    value.as_array().into_iter().flatten().filter_map(Value::as_object).cloned().collect()
}

// ---- the orders there are -------------------------------------------------------------------------------------------

/// What the model said to an order: an edit, or why there is none.
#[derive(Clone, Debug, Default, PartialEq, Eq, Hash)]
struct Said {
    lines: Option<Vec<String>>,
    said: Option<String>,
}

impl Said {
    fn of(row: &Row) -> Said {
        Said { lines: row.get("lines").map(texts), said: row.get("said").map(py::text_of) }
    }

    fn nothing(&self) -> bool {
        self.lines.is_none() && self.said.is_none()
    }

    fn lines(&self) -> &[String] {
        self.lines.as_deref().unwrap_or(&[])
    }
}

/// An order that can become an example.
#[derive(Clone, Debug)]
struct Item {
    id: String,
    source: &'static str,
    /// "yours" or "agents": whose words go into the data.
    whose: &'static str,
    session: String,
    words: String,
    song: String,
    held_out: bool,
    /// Nobody knows the song, so it can neither teach nor test.
    for_neither: bool,
    t: Value,
    mix: Row,
    /// The agent's edit lines, where they can be held against the model's.
    agent: Vec<String>,
    model: Said,
    model_name: String,
    others: Vec<String>,
    /// Calls to Live, as they were made, and the edits that they were read as.
    live: Vec<String>,
    did: Vec<Edit>,
    left: Vec<String>,
    /// The examples that this message once was, one for each sentence, by their ids. Those answers still count.
    was: Vec<(String, String)>,
    back: bool,
    pieces: Vec<Piece>,
    reads: bool,
    aside: bool,
}

fn ident(source: &str, text: &str, song: &str) -> String {
    format!("{:012x}", hash(&[source, &py::spaced(&text.to_lowercase()), song]))
}

fn sentences(message: &str, song: &str) -> Vec<(String, String)> {
    let order = rx!(
        r"(?i)\d|\b(?:lower|raise|drop|cut|boost|loud\w*|quiet\w*|soft\w*|mute|unmute|remove|take|bring|push|pull|pan|send|fade|copy|move|repeat|turn|more|less|too|up|down|left|right|high-?pass|low-?pass)\b"
    );
    let mut out: Vec<(String, String)> = Vec::new();
    for piece in rx!(r"(?<=[.!?;])\s+|\n+").split(message).into_iter().map(str::trim) {
        if piece.is_empty() || piece.chars().count() > 240 || !order.has(piece) {
            continue;
        }
        let id = ident("transcript", piece, song);
        match out.iter_mut().find(|(known, _)| *known == id) {
            Some(same) => same.1 = piece.into(),
            None => out.push((id, piece.into())),
        }
    }
    out
}

fn item(source: &'static str, whose: &'static str, session: String, text: &str, song: String, mix: Row) -> Item {
    Item {
        id: ident(source, text, &song),
        held_out: hash(&["side", source, &session]).is_multiple_of(HOLD_OUT),
        source,
        whose,
        session,
        words: text.into(),
        song,
        for_neither: false,
        t: Value::Null,
        mix,
        agent: vec![],
        model: Said::default(),
        model_name: String::new(),
        others: vec![],
        live: vec![],
        did: vec![],
        left: vec![],
        was: vec![],
        back: false,
        pieces: vec![],
        reads: false,
        aside: false,
    }
}

/// The orders of a call in shadow mode, one for each prompt. Its session is a song's day of work.
fn of_shadow(call: &Row) -> Vec<Item> {
    let Some(mix) = at(call, "mix").as_object().filter(|mix| !mix.is_empty()) else {
        return vec![]; // from before the mix was written down
    };
    let (song, options) = (text(call, "project"), rows(at(call, "options")));
    let day = py::first(&py::text_of(at(call, "t")), 10).to_owned();
    let mut out = Vec::new();
    for (n, option) in options.iter().enumerate() {
        let prompt = text(option, "prompt");
        let all = at(call, "did").as_array().into_iter().flatten().filter(|lines| py::truthy(lines)).map(texts);
        let all: Vec<Vec<String>> = all.collect();
        // one prompt for several variants: which is it?
        let mut did = if options.len() > 1 || all.len() == 1 { all.into_iter().next() } else { None };
        if options.len() > 1 {
            did = did.map(|did| about(&prompt, mix, did));
        }
        let mut one = item("shadow", "agents", format!("{song}/{day}"), &prompt, song.clone(), mix.clone());
        one.t = at(call, "t").clone();
        one.agent = did.filter(|_| py::yes(call, "worked")).unwrap_or_default();
        // without a form it is no answer: the model there did not read what it was given (`model::form`)
        one.model = if py::yes(call, "form") { Said::of(option) } else { Said::default() };
        one.model_name = text(call, "model");
        let others = options.iter().enumerate().filter(|(k, _)| *k != n);
        one.others = others.map(|(_, other)| other.get("prompt").map_or_else(|| "None".into(), py::text_of)).collect();
        out.push(one);
    }
    out
}

/// Those of an agent's lines that a prompt is about: of the tracks that it names.
fn about(prompt: &str, mix: &Row, lines: Vec<String>) -> Vec<String> {
    let Ok(said) = words::read(&orders::song_of(mix), prompt) else { return lines };
    let names = orders::names_of(Some(&said));
    let of = |line: &String| {
        let rest = names.iter().filter_map(|name| line.strip_prefix(name.as_str()));
        rest.map(str::trim_start).any(|rest| rest.starts_with(['.', '/', ':']))
    };
    let own: Vec<String> = lines.iter().filter(|line| of(line)).cloned().collect();
    if own.is_empty() { lines } else { own }
}

/// What the calls to Live did, as Python read them (`zpkt.daw.from_live`): by the call, its edits and what is left.
type Read = HashMap<String, (Vec<Edit>, Vec<String>)>;

fn live_edits(file: &Path) -> Read {
    let of = |row: Row| (text(&row, "id"), (rows(at(&row, "edits")), texts(at(&row, "left"))));
    files::rows(file).into_iter().map(of).collect()
}

/// Without the edits that a later one wrote over.
fn last(edits: Vec<Edit>) -> Vec<Edit> {
    let about = |edit: &Edit| {
        let does = match by_agent::does(edit) {
            "unmute" => "mute",
            "device_off" => "device_on",
            other => other,
        };
        let more = ["track", "return", "device", "knob", "what"].map(|name| at(edit, name).clone());
        (does.to_owned(), more)
    };
    let mut out: Vec<Edit> = Vec::new();
    for edit in edits {
        let own = about(&edit);
        let old: Vec<usize> = (0..out.len()).filter(|k| about(&out[*k]) == own).collect();
        if let ("notes" | "clips" | "draw", Some(first)) = (by_agent::does(&edit), old.first()) {
            // many small ones on a track are one, over all their bars
            let all = old.iter().map(|k| &out[*k]).chain([&edit]);
            let bars: Vec<(i64, i64)> = all.filter_map(|edit| orders::pair_of(at(edit, "bars"))).collect();
            if let (Some(from), Some(to)) = (bars.iter().map(|b| b.0).min(), bars.iter().map(|b| b.1).max()) {
                out[*first].insert("bars".into(), json!([from, to]));
            }
            continue;
        }
        if !edit.contains_key("by") {
            out.retain(|old| about(old) != own); // a change adds to what was there before
        }
        out.push(edit);
    }
    out
}

/// What a person typed, when it asks for an edit of a sound: the whole message, with all that the agent then did.
fn of_transcript(ask: &Row, read: &Read, known: &mut dyn FnMut(&str) -> Option<Row>) -> Option<Item> {
    let (asked, song) = (text(ask, "asked").trim().to_owned(), text(ask, "song"));
    if !py::yes(ask, "sound") || asked.is_empty() {
        return None;
    }
    let good: Vec<Row> = rows(at(ask, "edits")).into_iter().filter(|e| !py::yes(e, "failed")).collect();
    let way = |way: &'static str| good.iter().filter(move |e| at(e, "way") == way);
    let mut lines: Vec<String> = way("zpkt daw").flat_map(|e| texts(at(e, "did"))).collect();
    if lines.is_empty() {
        // what was only rendered, and the last of it
        let tried = way("zpkt daw").map(|e| texts(at(e, "tried"))).rfind(|tried| !tried.is_empty());
        let tried = tried.and_then(|mut tried| tried.pop()).unwrap_or_default();
        lines = tried.split(';').map(str::trim).filter(|line| !line.is_empty()).map(str::to_owned).collect();
    }
    let (mut live, mut did, mut left) = (vec![], vec![], BTreeSet::new());
    for call in way("live") {
        let tracks = Some(at(call, "tracks")).filter(|tracks| py::truthy(tracks)).cloned().unwrap_or(json!({}));
        for code in texts(at(call, "did")) {
            match read.get(&fingerprint(&[json!(code), tracks.clone()])) {
                Some((edits, rest)) => {
                    did.extend(edits.iter().cloned());
                    left.extend(rest.iter().cloned());
                }
                None => {
                    left.insert("a call that was not read yet".into());
                }
            }
            live.push(py::first(&code, LIVE_SHOWN).to_owned());
        }
    }
    let did = last(did);
    live.truncate(3);
    let real = if song.is_empty() { None } else { known(&song) };
    let real = real.filter(|mix| !pieces(mix, &asked).is_empty());
    let mix = real.unwrap_or_else(|| orders::stand_in(&asked, tracks_of(&lines).into_iter().chain(named_in(&did))));
    let was = sentences(&asked, &song);
    let mut one = item("transcript", "yours", py::text_of(at(ask, "session")), &asked, song, mix);
    one.t = at(ask, "t").clone();
    (one.agent, one.live, one.did, one.left, one.was) = (lines, live, did, left.into_iter().collect(), was);
    one.back = at(ask, "kept") == "taken back";
    Some(one)
}

fn tracks_of(lines: &[String]) -> Vec<String> {
    let of = rx!(r"\A([^./:=@]+?)\s*(?:\.(?:volume|pan|on|send\d+)[=@]|/|: )");
    lines.iter().filter_map(|line| Some(of.find(line)?.at(1).to_owned())).collect()
}

fn named_in(edits: &[Edit]) -> Vec<String> {
    edits.iter().map(|edit| text(edit, "track")).filter(|name| !name.is_empty()).collect()
}

/// The mix of a song that is on this machine.
fn mix_of_song(song: &str) -> Option<Row> {
    let book = project::projects().ok()?;
    let name = [song.to_owned(), format!("song_{song}")].into_iter().find(|name| book.contains_key(name))?;
    Some(say::mix_of(&project::find(&name).ok()?))
}

/// The pieces of a message that ask for something, each as the model gets to read it (`orders::taken`).
fn pieces(mix: &Row, text: &str) -> Vec<Piece> {
    orders::taken(&orders::song_of(mix), text, &[], false)
}

/// Which calls kept an edit that the song no longer had at its next call.
fn taken_back(calls: &[Row]) -> HashSet<usize> {
    let (mut out, mut last) = (HashSet::new(), HashMap::<String, usize>::new());
    for (n, call) in calls.iter().enumerate() {
        let folder = Some(text(call, "folder")).filter(|f| !f.is_empty()).unwrap_or_else(|| text(call, "project"));
        if let Some(prior) = call.get("edits_before").map(texts)
            && let Some(before) = last.remove(&folder)
        {
            let made = at(&calls[before], "did").as_array().into_iter().flatten().flat_map(texts);
            if made.into_iter().any(|line| !prior.contains(&line)) {
                out.insert(before);
            }
        }
        if py::yes(call, "kept") && !folder.is_empty() {
            last.insert(folder, n);
        }
    }
    out
}

/// What the page has read, kept until one of the files changes.
#[derive(Default)]
struct Held {
    key: Vec<(PathBuf, Option<(std::time::SystemTime, u64)>)>,
    items: Vec<Arc<Item>>,
    left_out: usize,
    /// How far down the line an example is, and whether the model has it right.
    worth: HashMap<(String, Said), (u8, bool)>,
    /// Trying two edits on a big song takes a moment, and the page asks each time.
    same: HashMap<(String, Vec<String>, Vec<String>), bool>,
    /// Which model a setting stands for, as it was last looked up.
    models: HashMap<String, String>,
    /// Why the model could not be asked, the last time.
    trouble: String,
}

static HELD: LazyLock<Mutex<Held>> = LazyLock::new(Mutex::default);

fn held() -> MutexGuard<'static, Held> {
    HELD.lock().unwrap_or_else(PoisonError::into_inner)
}

fn decisions() -> Result<Vec<Row>, No> {
    Ok(files::rows(&home()?.join("decisions.jsonl")))
}

impl Held {
    /// Every order once, the oldest first. Read again only when one of the files has changed.
    fn items(&mut self) -> Result<Vec<Arc<Item>>, No> {
        let daw = crate::home()?;
        let files =
            ["shadow.jsonl", "transcripts.jsonl", "live-edits.jsonl", "plans/locked.json"].map(|name| daw.join(name));
        let stamp = |file: &PathBuf| file.metadata().ok().and_then(|m| Some((m.modified().ok()?, m.len())));
        let key: Vec<_> = files.iter().map(|file| (file.clone(), stamp(file))).collect();
        if self.key == key && !self.key.is_empty() {
            return Ok(self.items.clone());
        }
        let calls = files::rows(&files[0]);
        let back = taken_back(&calls);
        let mut found: Vec<Item> = Vec::new();
        for (n, call) in calls.iter().enumerate() {
            found.extend(of_shadow(call).into_iter().map(|one| Item { back: back.contains(&n), ..one }));
        }
        let (read, mut seen) = (live_edits(&files[2]), HashMap::<String, Option<Row>>::new());
        let mut known = |song: &str| seen.entry(song.into()).or_insert_with(|| mix_of_song(song)).clone();
        found.extend(files::rows(&files[1]).iter().filter_map(|ask| of_transcript(ask, &read, &mut known)));
        let (kept, mut ids, mut out, mut passed) = (Locked::now()?, HashSet::new(), Vec::new(), 0);
        for mut one in found {
            if ids.contains(&one.id) {
                continue;
            }
            one.pieces = pieces(&one.mix, &one.words);
            one.reads = one.pieces.iter().any(|piece| !piece.edits.is_empty());
            let for_agents = |piece: &Piece| orders::FOR_AN_AGENT.contains(&orders::wants(piece));
            one.aside = one.pieces.iter().all(for_agents) && one.agent.is_empty() && one.did.is_empty();
            let asks = |piece: &Piece| {
                piece.said.as_ref().is_none_or(|said| !said.tracks.is_empty()) || !piece.edits.is_empty()
            };
            if !one.pieces.iter().any(asks) {
                passed += 1; // no order for a sound in it, or one that names no track
                continue;
            }
            // What was asked about a locked song is held out, whatever session it is from. So is what was asked about
            // nobody knows which: that is for neither, because it is no fair test either.
            let side = kept.side(&one.song);
            (one.held_out, one.for_neither) = (one.held_out || side != Side::Learn, side == Side::Neither);
            ids.insert(one.id.clone());
            out.push(Arc::new(one));
        }
        self.worth.clear();
        (self.key, self.items, self.left_out) = (key, out, passed);
        Ok(self.items.clone())
    }
}

/// The answers that count: each `undone` takes the last one back that still stood.
fn standing(decisions: Vec<Row>) -> Vec<Row> {
    let mut kept: Vec<Row> = Vec::new();
    for row in decisions {
        if at(&row, "answer") == "undone" {
            kept.pop();
        } else {
            kept.push(row);
        }
    }
    let mut out: Vec<Row> = Vec::new(); // one for each id: the newest, at the place of the first
    let mut places = HashMap::<String, usize>::new();
    for row in kept {
        let place = *places.entry(text(&row, "id")).or_insert(out.len());
        if place == out.len() { out.push(row) } else { out[place] = row }
    }
    out
}

// ---- which one comes next -------------------------------------------------------------------------------------------

/// Why an example is on the page, and in which order those come.
fn reason(why: &str) -> (&'static str, u8) {
    match why {
        "differ" => ("The model and the agent did different things.", 0),
        "gap" => ("The model gave no edit, but the agent made one.", 1),
        "miss" => ("The model didn't make the edit that the words ask for, as zpkt reads them.", 1),
        "back" => ("This edit was taken back.", 2),
        "waiting" => ("The model wasn't asked this one yet.", 4),
        "agree" => ("The model has this one right, as far as anybody can tell.", 5),
        "unread" => ("zpkt can't read this one. Your own words would help most.", 6),
        "nobody" => {
            ("zpkt doesn't know which song this is about. Your answer is kept, but it can't teach or test yet.", 7)
        }
        "random" => ("Picked at random, for a fair test.", 8),
        _ => ("There is no agent's edit to hold the model's against.", 3),
    }
}

/// The words of an order without its tracks and numbers.
fn wording(text: &str, names: &[String]) -> BTreeSet<String> {
    let mut text = text.to_lowercase();
    let mut names: Vec<&String> = names.iter().collect();
    names.sort_by_key(|name| std::cmp::Reverse(name.chars().count()));
    for name in names {
        text = text.replace(&name.to_lowercase(), " ");
    }
    rx!(r"[^\W\d_]+").words(&text).into_iter().map(str::to_owned).collect()
}

fn names(mix: &Row) -> Vec<String> {
    orders::tracks_of(mix).iter().map(|track| project::named(track).to_owned()).collect()
}

/// An example that waits, with why it does.
#[derive(Clone, Debug)]
pub struct Waiting {
    item: Arc<Item>,
    why: &'static str,
}

impl Waiting {
    pub fn id(&self) -> &str {
        &self.item.id
    }
}

impl Held {
    fn reason(&mut self, item: &Item) -> &'static str {
        if !item.reads && item.agent.is_empty() {
            return "unread";
        }
        if item.back {
            return "back";
        }
        if item.model.nothing() {
            return "waiting";
        }
        if item.agent.is_empty() || orders::is_stand_in(&item.mix) {
            return "alone"; // a new level says nothing without the old one
        }
        let Some(lines) = &item.model.lines else { return "gap" };
        let key = (item.id.clone(), lines.clone(), item.agent.clone());
        let same =
            self.same.entry(key).or_insert_with(|| orders::same(&orders::song_of(&item.mix), lines, &item.agent));
        if *same { "agree" } else { "differ" }
    }

    /// How far down the line an example is, by what one tap on it teaches: (0 to 5, does the model have it right?)
    ///
    /// 0: all its edits are read, and the model did not make them. 1: a few words of the person's make it whole. 2: nothing
    /// is read but the agent's own edit is there. 3: the model has it right already. 4: it can be answered in words only.
    /// 5: the words ask how something should sound, which is no edit yet.
    fn worth(&mut self, item: &Item) -> (u8, bool) {
        *self.worth.entry((item.id.clone(), item.model.clone())).or_insert_with(|| worth(item))
    }

    /// The orders that wait for an answer, the one that teaches the most first. Of the sessions that are held out for the
    /// test none is picked for what it teaches, because that would make an unfair test: they come up at random instead.
    /// Those about a song that nobody knows come last. `aside`: those that ask only for what an agent can make, such as a
    /// new part. They wait on their own.
    fn queue(&mut self, aside: bool) -> Result<Vec<Waiting>, No> {
        let decided = standing(decisions()?);
        let ids: HashSet<String> = decided.iter().map(|d| text(d, "id")).collect();
        let asked_now = self.answers()?;
        let known: Vec<BTreeSet<String>> =
            decided.iter().map(|d| wording(&text(d, "words"), &texts(at(d, "names")))).collect();
        let (mut teach, mut test, mut last) = (vec![], vec![], vec![]);
        for item in self.items()? {
            let answered = !item.was.is_empty() && item.was.iter().all(|(id, _)| ids.contains(id));
            if ids.contains(&item.id) || answered || item.aside != aside {
                continue;
            }
            let item = match asked_now.get(&item.id) {
                Some(said) => Arc::new(Item { model: said.clone(), ..(*item).clone() }),
                None => item,
            };
            let (mut why, (tier, right)) = (self.reason(&item), self.worth(&item));
            if why == "alone" && item.reads {
                why = if right {
                    "agree"
                } else if tier == 0 {
                    "miss"
                } else {
                    why
                };
            }
            if item.for_neither {
                last.push(((tier, hash(&[&item.id])), Waiting { item, why: "nobody" }));
                continue;
            }
            if item.held_out {
                test.push(((tier > 3, hash(&["turn", &item.id])), Waiting { item, why: "random" }));
                continue;
            }
            let mine = wording(&item.words, &names(&item.mix));
            let close =
                |w: &BTreeSet<String>| mine.intersection(w).count() as f64 / mine.union(w).count().max(1) as f64;
            let close = known.iter().map(close).fold(0.0, f64::max);
            let close = (py::round(close, 3) * 1000.0).round() as u32;
            teach.push(((tier, reason(why).1, close, hash(&[&item.id])), Waiting { item, why }));
        }
        teach.sort_by_key(|(key, _)| *key);
        test.sort_by_key(|(key, _)| *key);
        last.sort_by_key(|(key, _)| *key);
        let mut first = teach.into_iter().map(|(_, one)| one).peekable();
        let mut rest = test.into_iter().map(|(_, one)| one).peekable();
        let (mut out, mut turn) = (Vec::new(), decided.len()); // so the one in five goes on from where the person stopped
        while first.peek().is_some() || rest.peek().is_some() {
            turn += 1;
            let at_random = turn.is_multiple_of(AT_RANDOM) || first.peek().is_none();
            let next = if at_random && rest.peek().is_some() { rest.next() } else { first.next() };
            out.extend(next);
        }
        out.extend(last.into_iter().map(|(_, one)| one));
        Ok(out)
    }

    fn waiting(&mut self, id: &str) -> Result<Waiting, No> {
        let all = self.queue(false)?.into_iter().chain(self.queue(true)?);
        let one = all.into_iter().find(|one| one.id() == id);
        one.ok_or_else(|| No::Project("this example has an answer already: reload the page".into()))
    }

    /// The newest model's answers, by example.
    fn answers(&self) -> Result<HashMap<String, Said>, No> {
        let name = self.models.get(&setting(&Rig::now()?)).cloned().unwrap_or_default();
        let rows = files::rows(&home()?.join("answers.jsonl")).into_iter();
        Ok(rows
            .filter(|row| name.is_empty() || at(row, "model") == &name)
            .map(|row| (text(&row, "id"), Said::of(&row)))
            .collect())
    }
}

fn setting(rig: &Rig) -> String {
    if rig.edit_model_url.is_empty() { rig.edit_model.clone() } else { rig.edit_model_url.clone() }
}

fn worth(item: &Item) -> (u8, bool) {
    let mix = mix_for(item, "", &[]);
    let project = orders::song_of(&mix);
    let agent: Vec<Edit> =
        orders::of_lines(&project, &item.agent, &mix).into_iter().chain(item.did.iter().cloned()).collect();
    let offer = offer(item, &project, &agent, &[], &[]);
    if !offer.edits.is_empty()
        && offer.missing.is_empty()
        && !orders::examples_of(&project, &item.words, &offer.edits, &[]).is_empty()
    {
        let lines = item.model.lines();
        let right = if by_agent::does(&offer.edits[0]) == "ask" {
            !item.model.nothing() && item.model.lines.is_none()
        } else {
            let made = orders::lines(&project, &offer.edits).unwrap_or_default();
            !lines.is_empty() && !made.is_empty() && orders::same(&project, lines, &made)
        };
        return (if right { 3 } else { 0 }, right);
    }
    let asks: Vec<&str> = item.pieces.iter().map(orders::wants).collect();
    let open = |ask: &&str| matches!(*ask, "how it sounds" | "something else") || orders::FOR_AN_AGENT.contains(ask);
    let tier = if asks.contains(&"an edit") {
        1
    } else if offer.edits.iter().any(|edit| by_agent::who(edit) == "model") {
        2
    } else if asks.iter().all(open) {
        5
    } else {
        4
    };
    (tier, false)
}

/// The orders that wait for an answer (`Held::queue`).
pub fn queue(aside: bool) -> Result<Vec<Waiting>, No> {
    held().queue(aside)
}

// ---- an example on the page -----------------------------------------------------------------------------------------

fn told(edits: &[Edit]) -> Vec<Row> {
    let one = |edit: &Edit| row(json!({"edit": edit, "plain": orders::plain(edit), "who": by_agent::who(edit)}));
    edits.iter().map(one).collect()
}

fn holds(all: &[Edit], one: &Edit) -> bool {
    let one = Value::Object(one.clone());
    all.iter().any(|edit| py::equal(&Value::Object(edit.clone()), &one))
}

/// An example as the page shows it, with every edit that its words ask for. `answer`: one that was taken back, whose edits
/// and words are there again.
pub fn shown(waiting: &Waiting, answer: Option<&Row>) -> Result<Row, No> {
    let (item, nothing) = (&waiting.item, Row::new());
    let given = answer.unwrap_or(&nothing);
    let (words, back) = (text(given, "written"), rows(at(given, "edits")));
    let mix = mix_for(item, &words, &back);
    let project = orders::song_of(&mix);
    let done = standing(decisions()?);
    let was: Vec<(String, Row)> = item
        .was
        .iter()
        .filter_map(|(id, sentence)| Some((sentence.clone(), done.iter().find(|d| at(d, "id") == id)?.clone())))
        .collect();
    let agent: Vec<Edit> =
        orders::of_lines(&project, &item.agent, &mix).into_iter().chain(item.did.iter().cloned()).collect();
    let said = orders::of_lines(&project, item.model.lines(), &mix);
    let mut offer = offer(item, &project, &agent, &said, &was);
    if given.contains_key("pairs") {
        // an older one left its bars to the sentence, and is offered anew
        offer = Offer { edits: back, by: "yours", missing: vec![] };
    }
    let read: Vec<Edit> = item.pieces.iter().flat_map(|piece| piece.edits.iter().cloned()).collect();
    let mut edits = told(&offer.edits);
    for (edit, one) in offer.edits.iter().zip(&mut edits) {
        if offer.by == "words" && holds(&agent, edit) && !holds(&read, edit) {
            one.insert("by".into(), "agent".into());
        }
    }
    let missing = |k: &usize| {
        let piece = &item.pieces[*k];
        json!({"text": piece.was, "why": piece.why, "tracks": orders::names_of(piece.said.as_ref())})
    };
    let (stand_in, kinds) = (orders::is_stand_in(&mix), orders::tracks_of(&mix));
    let named = |returns: bool, more: &[&str]| -> Vec<String> {
        let own =
            kinds.iter().filter(|t| (project::kind(t) == "return") == returns).map(|t| project::named(t).to_owned());
        own.chain(more.iter().filter(|_| stand_in).map(|name| (*name).to_owned())).collect()
    };
    let about = item.pieces.iter().flat_map(|piece| orders::names_of(piece.said.as_ref())).next();
    Ok(row(json!({
        "id": item.id, "asked": item.words, "whose": item.whose, "song": item.song, "t": item.t, "why": reason(waiting.why).0,
        "test": item.held_out && !item.for_neither, "live": item.live, "about": about, "parts": parts(&item.pieces),
        "others": item.others, "edits": edits, "from": offer.by,
        "missing": offer.missing.iter().map(missing).collect::<Vec<_>>(), "agent": told(&agent), "agent_left": item.left,
        "model": told(&said), "model_said": item.model.said, "written": words,
        "tracks": named(false, &SOUNDS), "returns": named(true, &["Reverb", "Delay"]),
    })))
}

const SOUNDS: [&str; 12] =
    ["Kick", "Hats", "Clap", "Snare", "Ride", "Percussion", "Bass", "Sub", "Lead", "Pad", "Synth", "Vocal"];

/// The parts of the message that ask for an edit, in its order: {"text", "tracks", "edits"}. The page numbers them, and puts
/// the number on each edit that belongs to it.
fn parts(pieces: &[Piece]) -> Vec<Value> {
    let mut out: Vec<(&str, Vec<String>, Vec<String>)> = Vec::new();
    for piece in pieces {
        let k = out.iter().position(|(was, ..)| *was == piece.was).unwrap_or_else(|| {
            out.push((&piece.was, vec![], vec![]));
            out.len() - 1
        });
        let new = orders::names_of(piece.said.as_ref()).into_iter().filter(|name| !out[k].1.contains(name));
        let new: Vec<String> = new.collect();
        out[k].1.extend(new);
        out[k].2.extend(piece.edits.iter().map(orders::plain));
    }
    out.into_iter().map(|(text, tracks, edits)| json!({"text": text, "tracks": tracks, "edits": edits})).collect()
}

/// The song's mix. A stand-in gets the tracks of an answer too, because its own were taken from the message.
fn mix_for(item: &Item, text: &str, edits: &[Edit]) -> Row {
    if !orders::is_stand_in(&item.mix) {
        return item.mix.clone();
    }
    let more = named_in(edits).into_iter().chain(tracks_of(&item.agent)).chain(named_in(&item.did));
    let back: Vec<String> = edits.iter().map(|edit| py::said(edit, "return")).filter(|name| !name.is_empty()).collect();
    orders::stand_in(&format!("{}\n{text}\n{}", item.words, back.join(" ")), more)
}

/// The edits to offer first, whose they are, and the pieces of the message that they leave out.
struct Offer {
    edits: Vec<Edit>,
    by: &'static str,
    missing: Vec<usize>,
}

/// An offer that covers only a part says so: nobody should approve half an order for a whole one.
fn offer(item: &Item, project: &Project, agent: &[Edit], model: &[Edit], was: &[(String, Row)]) -> Offer {
    let pieces = &item.pieces;
    if let [only] = pieces.as_slice() {
        // the words can mean what the agent or the model did: told as the words have it
        let comparable: &[String] = if orders::is_stand_in(&item.mix) { &[] } else { &item.agent };
        for (by, made) in [("agent", comparable), ("model", item.model.lines())] {
            let hit = only.rows.iter().find(|row| !made.is_empty() && orders::same(project, &row.lines, made));
            if let Some(hit) = hit {
                return Offer { edits: hit.whole.clone(), by, missing: vec![] };
            }
        }
    }
    let (mut edits, mut missing, mut used, mut by) = (Vec::<Edit>::new(), Vec::new(), HashSet::new(), "words");
    for (k, piece) in pieces.iter().enumerate() {
        match was.iter().find(|(sentence, _)| sentence.contains(&piece.was)) {
            Some((sentence, earlier)) => {
                if used.insert(sentence) && at(earlier, "answer") == "approved" {
                    edits.extend(explicit(project, earlier));
                }
            }
            None if piece.edits.is_empty() => missing.push(k),
            None => edits.extend(piece.edits.iter().cloned()),
        }
    }
    if !missing.is_empty() && !item.back {
        // what the agent did for a piece that the words leave open
        for k in missing.clone() {
            let mut about: HashSet<String> = orders::names_of(pieces[k].said.as_ref()).into_iter().collect();
            about.retain(|name| !edits.iter().any(|edit| at(edit, "track") == name));
            let fill = agent.iter().filter(|edit| at(edit, "track").as_str().is_some_and(|name| about.contains(name)));
            let fill: Vec<Edit> = fill.cloned().collect();
            if !fill.is_empty() {
                missing.retain(|other| *other != k);
                by = if edits.is_empty() || by == "agent" { "agent" } else { by };
                edits.extend(fill);
            }
        }
        let all = !missing.is_empty() && agent.len() >= pieces.len().max(edits.len());
        if !agent.is_empty() && (edits.is_empty() || all) {
            let missing = if item.left.is_empty() { vec![] } else { missing };
            return Offer { edits: agent.to_vec(), by: "agent", missing };
        }
    }
    if !missing.is_empty()
        && edits.is_empty()
        && !model.is_empty()
        && item.model.said.as_deref().unwrap_or("").is_empty()
    {
        return Offer { edits: model.to_vec(), by: "model", missing: vec![] };
    }
    // "add a riser" is a right step, though the small model cannot take it
    missing.retain(|k| match orders::for_an_agent(&pieces[*k]) {
        Some(step) => {
            edits.push(step);
            false
        }
        None => true,
    });
    if let [only] = pieces.as_slice()
        && edits.is_empty()
        && only.why == orders::HOW_MUCH
    {
        // "make the hats quieter": the model is right to ask
        return Offer { edits: vec![row(json!({"do": "ask", "for": "amount"}))], by: "words", missing: vec![] };
    }
    Offer { edits, by, missing }
}

/// The edits of an answer from when an example was one sentence, and its edits left the bars to that.
fn explicit(project: &Project, decision: &Row) -> Vec<Edit> {
    let said = words::read(project, &text(decision, "words"));
    said.map(|said| orders::explicit(&rows(at(decision, "edits")), &said)).unwrap_or_default()
}

/// Without spare spaces. A new line stays, since it ends a sentence as a full stop does.
fn tidy(text: &str) -> String {
    let ends = ['\n', '\r', '\x0b', '\x0c', '\x1c', '\x1d', '\x1e', '\u{85}', '\u{2028}', '\u{2029}'];
    text.split(ends).map(py::spaced).filter(|line| !line.is_empty()).collect::<Vec<_>>().join("\n")
}

/// What a person wrote as the right answer, as edits. What zpkt cannot read is in the list too, in their words.
pub fn written(id: &str, text: &str) -> Result<Vec<Row>, No> {
    let (item, text) = (held().waiting(id)?.item, tidy(text));
    let project = orders::song_of(&mix_for(&item, &text, &[]));
    let about = orders::unique(item.pieces.iter().flat_map(|piece| orders::names_of(piece.said.as_ref())));
    let other = |text: &str| row(json!({"do": "other", "text": text}));
    let mut out = Vec::new();
    for piece in orders::taken(&project, &text, &about, true) {
        if piece.edits.is_empty() {
            out.push(orders::for_an_agent(&piece).unwrap_or_else(|| other(&piece.was)));
        } else {
            out.extend(piece.edits);
        }
    }
    if out.is_empty() {
        out.push(other(&text));
    }
    Ok(told(&out))
}

/// An edit that a person put together on the page, checked and in plain words.
pub fn worded(id: &str, edit: &Value) -> Result<Vec<Row>, No> {
    let item = held().waiting(id)?.item;
    let own: Vec<Edit> = edit.as_object().cloned().into_iter().collect();
    Ok(told(&[orders::checked(edit, &mix_for(&item, "", &own))?]))
}

// ---- the answers ----------------------------------------------------------------------------------------------------

/// One answer of the person's: "approved" with all the `edits` that are right, and `text`, what they wrote in their own
/// words; or "no edit", when the message asks for none.
pub fn decide(id: &str, answer: &str, edits: &Value, text: &str) -> Result<(), No> {
    let mut held = held();
    let Waiting { item, why } = held.waiting(id)?;
    let text = tidy(text);
    let mut decision = row(json!({"t": clock::stamp(), "id": id, "answer": answer, "whose": item.whose,
        "source": item.source, "session": item.session, "held_out": item.held_out, "picked": why, "song": item.song,
        "words": item.words, "names": names(&item.mix), "written": text}));
    if answer == "approved" {
        let sent = if py::truthy(edits) { crate::plans::each(edits)? } else { vec![] };
        let own: Vec<Edit> = sent.iter().filter_map(Value::as_object).cloned().collect();
        let mix = mix_for(&item, &text, &own);
        let edits: Vec<Edit> = sent.iter().map(|edit| orders::checked(edit, &mix)).collect::<Result<_, _>>()?;
        if edits.is_empty() {
            return no::project("the list is empty: add an edit, or say in your own words what should have happened");
        }
        let (project, model) = (orders::song_of(&mix), item.model.lines());
        let made = orders::lines(&project, &edits);
        let of = |whose: &'static str, pairs: Vec<Row>| {
            pairs.into_iter().map(move |mut pair| {
                pair.insert("whose".into(), whose.into());
                pair
            })
        };
        let mut pairs: Vec<Row> = of(item.whose, orders::examples_of(&project, &item.words, &edits, &[])).collect();
        if !text.is_empty() {
            let about: Vec<String> =
                item.pieces.iter().flat_map(|piece| orders::names_of(piece.said.as_ref())).collect();
            pairs.extend(of("yours", orders::examples_of(&project, &text, &edits, &about)));
        }
        let models_to_do = edits.iter().all(|edit| by_agent::who(edit) == "model"); // else not all of it was
        let right = made.as_ref().is_some_and(|made| !made.is_empty() && orders::same(&project, model, made));
        decision.extend(row(json!({
            "edits": edits, "lines": made, "pairs": pairs,
            "model_right": (!model.is_empty() && models_to_do).then_some(right),
            "model_kind": model.first().map(|line| kind(line)),
        })));
    } else if answer != "no edit" {
        return no::project(format!("an answer is 'approved' or 'no edit', not {}", py::repr(answer)));
    }
    files::folder(&home()?)?;
    files::add(&home()?.join("decisions.jsonl"), &[decision])?;
    held.write()
}

fn kind(line: &str) -> String {
    let hit = rx!(r"\.(volume|pan|send|on)\d*[=@]|: (cut|move|copy) |\+device (eq)\b").find(line);
    hit.and_then(|hit| (1..4).find_map(|n| hit.get(n)).map(str::to_owned)).unwrap_or_else(|| "other".into())
}

/// Take the last answer back. Answers it, or None when there is none.
pub fn undo() -> Result<Option<Row>, No> {
    let mut held = held();
    let mut kept = standing(decisions()?);
    let Some(last) = kept.pop() else { return Ok(None) };
    let undone = json!({"t": clock::stamp(), "answer": "undone", "id": at(&last, "id")});
    files::folder(&home()?)?;
    files::add(&home()?.join("decisions.jsonl"), &[row(undone)])?;
    held.write()?;
    Ok(Some(last))
}

/// What an approved answer teaches. One from when an example was a sentence is a pair itself.
fn pairs(decision: &Row) -> Vec<Row> {
    if decision.contains_key("pairs") {
        return rows(at(decision, "pairs"));
    }
    let does = at(decision, "edits").get(0).map_or(&Value::Null, |edit| &edit["do"]);
    vec![row(
        json!({"text": at(decision, "words"), "names": at(decision, "names"), "messages": at(decision, "messages"),
        "do": does, "whose": at(decision, "whose")}),
    )]
}

impl Held {
    /// The files that a training and a test read, made anew from the answers. An order that is worded like one of the test
    /// is not trained on, whatever session it is from.
    fn write(&mut self) -> Result<(), No> {
        let mut good = standing(decisions()?);
        good.retain(|d| at(d, "answer") == "approved");
        let (items, kept) = (self.items()?, Locked::now()?);
        let ids = |item: &Item| {
            std::iter::once(item.id.clone()).chain(item.was.iter().map(|(id, _)| id.clone())).collect::<Vec<_>>()
        };
        // The answers about a song that nobody knows are kept, and count as soon as somebody does.
        let neither: HashMap<String, bool> =
            items.iter().flat_map(|item| ids(item).into_iter().map(|id| (id, item.for_neither))).collect();
        let nobodys =
            |d: &Row| neither.get(&text(d, "id")).copied().unwrap_or(kept.side(&text(d, "song")) == Side::Neither);
        good.retain(|d| !nobodys(d));
        // Those for testing alone: as they were picked then, or because their song is locked since.
        let held_out: HashSet<String> = items.iter().filter(|item| item.held_out).flat_map(|item| ids(item)).collect();
        let out = |d: &Row| py::yes(d, "held_out") || held_out.contains(&text(d, "id")) || kept.holds(&text(d, "song"));
        let pairs = |tests: bool| {
            let mut found: Vec<(String, Row)> = Vec::new(); // the newest answer counts
            for pair in good.iter().filter(|d| out(d) == tests).flat_map(pairs) {
                let asked = at(&pair, "messages").as_array().map_or(Value::Null, |all| json!(all[..all.len().min(2)]));
                let key = asked.to_string();
                match found.iter_mut().find(|(known, _)| *known == key) {
                    Some(same) => same.1 = pair,
                    None => found.push((key, pair)),
                }
            }
            found.into_iter().map(|(_, pair)| pair).collect::<Vec<Row>>()
        };
        let worded_like =
            |pair: &Row| (wording(&text(pair, "text"), &texts(at(pair, "names"))), at(pair, "do").to_string());
        let tested = pairs(true);
        let asked: HashSet<_> = tested.iter().map(worded_like).collect();
        let mut train = pairs(false);
        train.retain(|pair| !asked.contains(&worded_like(pair)));
        let whose =
            |whose: &str| tested.iter().filter(|pair| at(pair, "whose") == whose).cloned().collect::<Vec<Row>>();
        files::folder(&home()?)?;
        for (name, pairs) in [("train", train), ("test_yours", whose("yours")), ("test_agents", whose("agents"))] {
            let lines = pairs.iter().map(|pair| files::line(&row(json!({"messages": at(pair, "messages")}))));
            files::put(&home()?.join(format!("{name}.jsonl")), &lines.collect::<String>())?;
        }
        Ok(())
    }

    /// What the page says about how far this is.
    fn progress(&mut self) -> Result<Row, No> {
        let standing = standing(decisions()?);
        let mut in_a_row = Row::new();
        for d in &standing {
            // on the ones picked at random: was the model's own edit right?
            if let (true, Some(right)) = (at(d, "picked") == "random", at(d, "model_right").as_bool()) {
                let kind = py::text_of(at(d, "model_kind"));
                let so_far = in_a_row.get(&kind).and_then(Value::as_u64).unwrap_or(0);
                in_a_row.insert(kind, if right { so_far + 1 } else { 0 }.into());
            }
        }
        let good: Vec<&Row> = standing.iter().filter(|d| at(d, "answer") == "approved").collect();
        let home = home()?;
        let count = |name: &str| files::rows(&home.join(format!("{name}.jsonl"))).len();
        Ok(row(json!({
            "approved": good.len(), "no_edit": standing.len() - good.len(),
            "kept": good.iter().filter(|d| pairs(d).is_empty()).count(), "train": count("train"),
            "test_yours": count("test_yours"), "test_agents": count("test_agents"), "left_out": self.left_out,
            "aside": self.queue(true)?.len(), "trouble": self.trouble, "enough": ENOUGH, "in_a_row": in_a_row, "bar": IN_A_ROW,
        })))
    }
}

/// What the page needs next: an example that is none of `skip`, how many wait, and how far this is.
pub fn next(skip: &[String], aside: bool) -> Result<Row, No> {
    let (waiting, far) = {
        let mut held = held();
        (held.queue(aside)?, held.progress()?)
    };
    let item = waiting.iter().find(|one| !skip.iter().any(|id| id == one.id())).or(waiting.first());
    let example = item.map(|item| shown(item, None)).transpose()?;
    Ok(row(json!({"example": example, "waiting": waiting.len(), "far": far})))
}

/// The example of an answer that was taken back, with that answer in it.
pub fn again(back: &Row) -> Result<Option<Row>, No> {
    let waiting = held().waiting(&text(back, "id")).ok();
    waiting.map(|waiting| shown(&waiting, Some(back))).transpose()
}

// ---- the model's own answer, where it was not asked at the time -----------------------------------------------------

/// Ask the rig's model every waiting order that this model has not answered yet. Answers how many it did; it stops at the
/// first that gets no answer, because then nobody is there.
pub fn ask_the_model() -> Result<usize, No> {
    static ASKING: Mutex<()> = Mutex::new(());
    let _one = match ASKING.try_lock() {
        Ok(one) => one,
        Err(TryLockError::Poisoned(one)) => one.into_inner(),
        Err(TryLockError::WouldBlock) => return Ok(0),
    };
    let rig = Rig::now()?;
    if setting(&rig).is_empty() {
        return Ok(0);
    }
    held().trouble.clear();
    files::folder(&home()?)?;
    let mut n = 0;
    if let Err(why) = ask_all(&rig, &mut n) {
        held().trouble = why.to_string(); // nobody is there, or a model that reads something else
        return Ok(0);
    }
    Ok(n)
}

fn ask_all(rig: &Rig, n: &mut usize) -> Result<(), No> {
    let (name, file) = (model::whose(rig), home()?.join("answers.jsonl"));
    held().models.insert(setting(rig), name.clone());
    let asks = model::the_rigs(rig, "", "", 60.0)?;
    let asks = |ask: &Ask, form: &Value| asks(ask, form);
    let mut done: HashSet<String> = HashSet::new();
    done.extend(files::rows(&file).iter().filter(|row| at(row, "model") == &name).map(|row| text(row, "id")));
    let first = model::form(rig, &asks, &name)?;
    let waiting = queue(false)?;
    for Waiting { item, .. } in waiting {
        if done.contains(&item.id) || (!item.model.nothing() && item.model_name == name) {
            continue;
        }
        let (mut out, mut lines) = (row(json!({"id": item.id, "model": name})), Vec::new());
        for piece in &item.pieces {
            // it reads one sentence at a time
            match say::understood(&orders::song_of(&item.mix), &piece.text, &asks, &first) {
                Ok(made) => lines.extend(made),
                Err(no) if no.is_an_answer() => {
                    out.entry("said").or_insert_with(|| no.to_string().into());
                }
                Err(why) => return Err(why),
            }
        }
        if !lines.is_empty() {
            out.insert("lines".into(), json!(lines));
        }
        files::add(&file, &[out])?;
        *n += 1;
    }
    Ok(())
}
