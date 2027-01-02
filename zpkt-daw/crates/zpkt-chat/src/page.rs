//! The chat's page, at /daw/chat. You type, the edit is made, and its card plays before and after.
//!
//! ```text
//! /daw/chat                 the page (src/zpkt/app/static/chat). Nothing is asked of a model before you send a message
//! /daw/chat/songs.json      the songs, the one changed last first, and whether the chat is on
//! /daw/chat/open            POST {song}: the song, what was said lately, and the message that is worked on, if any
//! /daw/chat/say             POST {song, text, here}: {job}. The work goes on when the page is closed. `here` is what you
//!                           listen to: {bars: [first, last], at: the bar that plays, id and key: the card and its key that
//!                           plays}. So the answer plays there, and "this" is the track that you hear alone
//! /daw/chat/send            POST {song, to, text or of, key, here}: {job, id}. A message for one of the models, or that of turn `of`
//!                           for one more. Any of them may be asked while others think (`crate::chat::pool`). `key` is the page's
//!                           own name for the tap: the same one again gets the same job
//! /daw/chat/stop            POST {song, id, to}: this answer isn't wanted any more
//! /daw/chat/keep            POST {song, id, name, heard, key}: {job}. Another version of a message goes into the song
//! /daw/chat/why             POST {song, id, why}: a word on a pick
//! /daw/chat/versions        ?song=: the saved versions of a song, the newest first
//! /daw/chat/save            POST {song, name}: the song as it is, as a version. The name may be empty
//! /daw/chat/put-back        POST {song, n}: a version into the song. What was there is saved first
//! /daw/chat/news            ?job=N&from=K: what is new. It waits up to `WAIT` for something
//! /daw/chat/now             ?song=: the whole song as it is, once it is rendered
//! /daw/chat/whole           ?song=&had=: every track and clip as the Song tab draws them (`crate::timeline`). `rev` names
//!                           this state of the song. With `had` the same as before: {"same": true}
//! /daw/chat/outline/T.json  the outline of a file that a clip of the song plays
//! /daw/chat/sound/T.flac    a sound of an answer; ?bars=1-32 cuts these bars out of a whole song
//! /daw/chat/sound/T.json    which bars of a whole song have sound in them; ?tempo=
//! ```
//!
//! **Only the page itself can use it.** A message changes a song and costs money, so it has to be a tap on this page: no token
//! will do, so no agent can send one here.
//!
//! **A file has a name that says nothing.** The page gets a mark for each sound, never a path. Only sounds that an answer named
//! can be had.
//!
//! **Your picks stay on this machine**, in `<data_dir>/daw/chat/picks.jsonl`, for its owner alone.

use std::collections::{BTreeMap, HashMap};
use std::os::unix::fs::MetadataExt;
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::path::PathBuf;
use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError};
use std::time::Duration;

use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use zpkt_base::rig::Rig;
use zpkt_project::runs;
use zpkt_words::web::{Mount, Reply, Request};
use zpkt_words::words::BAR;
use zpkt_words::{No, Row, clock, files, flac, py, rx};

use crate::chat::{Chat, Tell, Turn, Who};
use crate::{Wrong, sound, timeline};

/// A request for news waits so long: under the half minute after which a phone gives up.
const WAIT: Duration = Duration::from_secs(20);
/// Messages of before that the page shows.
const LATELY: usize = 10;
/// That can be asked for: some more than the last messages have.
const SOUNDS: usize = 400;
const JOBS: usize = 30;
/// Values for a second of a file: more than a phone has pixels for, down to two bars.
const OUTLINE: u32 = 50;
const HTML: &str = include_str!("../../../../src/zpkt/app/static/chat/index.html");
const JS: &str = "text/javascript; charset=utf-8";
const FILES: [(&str, &str, &str); 7] = [
    ("/chat.css", "text/css; charset=utf-8", include_str!("../../../../src/zpkt/app/static/chat/chat.css")),
    ("/chat.js", JS, include_str!("../../../../src/zpkt/app/static/chat/chat.js")),
    ("/chat-api.js", JS, include_str!("../../../../src/zpkt/app/static/chat/chat-api.js")),
    ("/player.js", JS, include_str!("../../../../src/zpkt/app/static/chat/player.js")),
    ("/whole.js", JS, include_str!("../../../../src/zpkt/app/static/chat/whole.js")),
    ("/timeline.js", JS, include_str!("../../../../src/zpkt/app/static/shell/timeline.js")),
    ("/timeline.css", "text/css; charset=utf-8", include_str!("../../../../src/zpkt/app/static/shell/timeline.css")),
];
const OFF: &str = "The chat is off. Put daw_chat = true in ~/.config/zpkt/rig.toml and start the app again";

fn held<T>(lock: &Mutex<T>) -> MutexGuard<'_, T> {
    lock.lock().unwrap_or_else(PoisonError::into_inner)
}

/// One message or pick that is worked on, and all that was told of it.
#[derive(Default)]
struct Job {
    song: String,
    text: String,
    /// The page's name for the tap that began it.
    key: String,
    /// The turn that it is about.
    turn: i64,
    /// The model that is asked, if one is. Once one passed the message on, that is the next.
    to: &'static str,
    passed: bool,
    news: Vec<Value>,
    done: bool,
}

#[derive(Default)]
struct Now {
    talks: HashMap<String, Arc<Chat>>,
    jobs: BTreeMap<i64, Job>,
    last: i64,
    /// The songs that are rendered as they are, and the file of each once it is there.
    renders: HashMap<String, Option<String>>,
}

/// The files that the page may play, each by a mark, the one asked for last at the end. A file that is written anew gets a new
/// mark.
#[derive(Default)]
struct Sounds(Mutex<Vec<(String, PathBuf)>>);

impl Sounds {
    fn mark(&self, file: &str) -> String {
        let Some(made) = Some(file).filter(|file| !file.is_empty()).and_then(|file| std::fs::metadata(file).ok())
        else {
            return String::new();
        };
        let at = i128::from(made.mtime()) * 1_000_000_000 + i128::from(made.mtime_nsec());
        let mark = Sha256::digest(format!("{}|{file}|{at}|{}", flac::MARK, made.len()));
        let mark: String = mark.iter().take(12).map(|byte| format!("{byte:02x}")).collect();
        let mut all = held(&self.0);
        all.retain(|(own, _)| *own != mark);
        all.push((mark.clone(), file.into()));
        let over = all.len().saturating_sub(SOUNDS);
        all.drain(..over);
        mark
    }

    fn find(&self, mark: &str) -> Option<PathBuf> {
        held(&self.0).iter().find(|(own, _)| own == mark).map(|(_, file)| file.clone())
    }
}

/// The conversations that the page has open, one for each song.
pub struct Page {
    rig: Rig,
    now: Mutex<Now>,
    new: Condvar,
    sounds: Sounds,
    /// What the clips play. Only their outlines can be had.
    files: Sounds,
}

impl Page {
    pub fn new(rig: Rig) -> Arc<Page> {
        Arc::new(Page {
            rig,
            // a page from before a restart asks for a job that is no other one now
            now: Mutex::new(Now { last: (clock::now() * 1000.0) as i64, ..Now::default() }),
            new: Condvar::new(),
            sounds: Sounds::default(),
            files: Sounds::default(),
        })
    }

    fn talk(&self, song: &str) -> Result<Arc<Chat>, Wrong> {
        if !runs::projects(&self.rig).contains_key(song) {
            return Err(Wrong::new("this song is not here any more"));
        }
        let mut now = held(&self.now);
        if let Some(talk) = now.talks.get(song) {
            return Ok(talk.clone());
        }
        let (rig, name) = (self.rig.clone(), song.to_owned());
        let talk = Chat::new(self.rig.clone(), Box::new(move || Ok(runs::find(&rig, &name)?)))?;
        talk.settle()?; // this page is the one that works on the song's chat
        now.talks.insert(song.to_owned(), talk.clone());
        Ok(talk)
    }

    // ---- what the page is told ------------------------------------------------------------------------------------------

    fn songs(&self) -> Value {
        let changed =
            |folder: &PathBuf| std::fs::metadata(folder.join("project.json")).and_then(|made| made.modified()).ok();
        let mut found: Vec<_> =
            runs::projects(&self.rig).into_iter().map(|(name, folder)| (changed(&folder), name)).collect();
        found.sort_by_key(|(at, _)| std::cmp::Reverse(*at));
        // `at_work`: an update of zpkt waits until nobody is asked any more
        let at_work: usize = held(&self.now).talks.values().map(|talk| talk.at_work()).sum();
        let songs = found.into_iter().map(|(_, name)| name).collect::<Vec<_>>();
        json!({"on": self.rig.daw_chat, "songs": songs, "at_work": at_work})
    }

    fn open(&self, song: &str) -> Result<Value, Wrong> {
        let talk = self.talk(song)?;
        let project = talk.load()?;
        if talk.on() {
            talk.get_ready()?;
        }
        let going: Vec<Value> = held(&self.now)
            .jobs
            .iter()
            .filter(|(_, job)| job.song == song && !job.done)
            .map(|(id, job)| json!({"job": id, "id": job.turn, "to": job.to, "text": job.text}))
            .collect();
        let models: Vec<Value> = crate::chat::EVERY
            .iter()
            .map(|who| json!({"key": who.key(), "name": who.name(), "why": who.why_not(&self.rig)}))
            .collect();
        let turns = talk.lately();
        let takes: Vec<Value> =
            turns[turns.len().saturating_sub(LATELY)..].iter().map(|turn| self.take(turn)).collect();
        let bars = ((project.end_beat() / BAR).ceil() as i64).max(1);
        Ok(json!({
            "song": {"name": song, "tempo": project.tempo(), "bars": bars}, "on": talk.on(), "takes": takes,
            "jobs": going, "models": models, "options": self.options_get(),
        }))
    }

    /// Creates a new song directly from the page, optionally with starter tracks, and opens it.
    fn create_song(&self, name: &str, tempo: f64, bars: Option<i64>, starter: &str) -> Result<Value, Wrong> {
        let project = zpkt_project::song::new(&self.rig, name, tempo, bars, None)?;
        let starter_lines: &[&str] = match starter {
            "electronic" | "drums" => &[
                "+track Kick audio",
                "+track Hats audio",
                "+track Bass midi",
                "+track Chords midi",
                "+track Lead midi",
            ],
            "band" => &["+track Drums audio", "+track Bass audio", "+track Keys midi", "+track Vocals audio"],
            "" | "blank" => &[],
            other => {
                return Err(Wrong::new(format!("unknown starter {other:?} (use blank, electronic, or band)")));
            }
        };
        if !starter_lines.is_empty() {
            let lines: Vec<String> = starter_lines.iter().map(|s| (*s).to_owned()).collect();
            let updated = zpkt_project::edits::apply(&project, &lines)?;
            updated.save()?;
        }
        let created_name = project.name().to_owned();
        self.open(&created_name)
    }

    fn reference_get(&self, song: &str) -> Result<Value, Wrong> {
        let talk = self.talk(song)?;
        let Some(ref_rec) = crate::reference::load(&talk.dir) else {
            return Ok(json!({"attached": false}));
        };
        let mut out = json!({
            "attached": true,
            "name": ref_rec["name"],
            "sheet": ref_rec["sheet"],
        });
        let song_file = talk.known();
        if !song_file.is_empty()
            && std::path::Path::new(&song_file).is_file()
            && let Ok(song_sheet) = crate::reference::measure_file(std::path::Path::new(&song_file))
        {
            let ref_name = ref_rec["name"].as_str().unwrap_or("reference");
            let comparison = crate::reference::compare_sheets(&song_sheet, &ref_rec["sheet"], ref_name);
            if let Ok(project) = talk.load() {
                let log_file = zpkt_project::logbook::file(&self.rig);
                let _ = zpkt_project::logbook::heard(
                    &log_file,
                    &project,
                    "reference",
                    (0.0, project.end_beat()),
                    &comparison,
                );
            }
            out["comparison"] = comparison;
        }
        Ok(out)
    }

    fn reference_set(&self, song: &str, path: &str) -> Result<Value, Wrong> {
        let talk = self.talk(song)?;
        let ref_rec = crate::reference::attach(&talk.dir, std::path::Path::new(path))?;
        let mut out = json!({
            "attached": true,
            "name": ref_rec["name"],
            "sheet": ref_rec["sheet"],
        });
        let song_file = talk.known();
        if !song_file.is_empty()
            && std::path::Path::new(&song_file).is_file()
            && let Ok(song_sheet) = crate::reference::measure_file(std::path::Path::new(&song_file))
        {
            let ref_name = ref_rec["name"].as_str().unwrap_or("reference");
            out["comparison"] = crate::reference::compare_sheets(&song_sheet, &ref_rec["sheet"], ref_name);
        }
        Ok(out)
    }

    fn reference_clear(&self, song: &str) -> Result<Value, Wrong> {
        let talk = self.talk(song)?;
        crate::reference::clear(&talk.dir)?;
        Ok(json!({"attached": false}))
    }

    fn options_get(&self) -> Value {
        let opts = crate::chat::load_options(&self.rig);
        json!({"cascade_smart_slow": opts.cascade_smart_slow, "ask_all_tiers": opts.ask_all_tiers})
    }

    fn options_set(&self, cascade_smart_slow: Option<bool>, ask_all_tiers: Option<bool>) -> Result<Value, Wrong> {
        let mut opts = crate::chat::load_options(&self.rig);
        if let Some(v) = cascade_smart_slow {
            opts.cascade_smart_slow = v;
        }
        if let Some(v) = ask_all_tiers {
            opts.ask_all_tiers = v;
        }
        crate::chat::save_options(&self.rig, opts)?;
        Ok(json!({"cascade_smart_slow": opts.cascade_smart_slow, "ask_all_tiers": opts.ask_all_tiers}))
    }

    fn aliases_get(&self, song: Option<&str>) -> Result<Value, Wrong> {
        let dir = match song.map(str::trim).filter(|s| !s.is_empty()) {
            Some(name) => Some(self.talk(name)?.dir.clone()),
            None => None,
        };
        Ok(crate::ontology::payload(&self.rig, dir.as_deref()))
    }

    fn aliases_post(
        &self,
        song: &str,
        scope: crate::ontology::Scope,
        alias: &str,
        target: &str,
        remove: bool,
    ) -> Result<Value, Wrong> {
        let song = song.trim();
        let dir = if !song.is_empty() {
            Some(self.talk(song)?.dir.clone())
        } else if scope == crate::ontology::Scope::Song {
            return Err(Wrong::new("choose a song for a song alias"));
        } else {
            None
        };
        if remove {
            crate::ontology::remove_scoped(&self.rig, dir.as_deref(), scope, alias)?;
        } else {
            crate::ontology::set_scoped(&self.rig, dir.as_deref(), scope, alias, target)?;
        }
        Ok(crate::ontology::payload(&self.rig, dir.as_deref()))
    }

    /// A turn (`crate::chat::Turn`) as the page's card. No path is in it.
    fn take(&self, turn: &Row) -> Value {
        crate::chat::state::build_take(turn, |file| self.sounds.mark(file))
    }

    // ---- the work -------------------------------------------------------------------------------------------------------

    fn song_bars(&self, song: &str) -> Option<i64> {
        let project = self.talk(song).ok()?.load().ok()?;
        Some(((project.end_beat() / BAR).ceil() as i64).max(1))
    }

    fn begin(self: &Arc<Page>, job: Job, work: impl FnOnce(Tell) -> Result<Turn, Wrong> + Send + 'static) -> i64 {
        let song = job.song.clone();
        let id = {
            let mut now = held(&self.now);
            // by the clock, so that no number is used again after a restart: a phone may still wait for an old one
            now.last = (now.last + 1).max((clock::now() * 1000.0) as i64);
            let id = now.last;
            now.jobs.insert(id, job);
            while now.jobs.len() > JOBS {
                let Some(done) = now.jobs.iter().find(|(_, job)| job.done).map(|(id, _)| *id) else { break };
                now.jobs.remove(&done);
            }
            id
        };
        let own = self.clone();
        std::thread::spawn(move || {
            let with_bars = |what: &str, turn: &Turn| {
                let mut take = own.take(&turn.row());
                if matches!(what, "edits" | "whole" | "done")
                    && let Some(bars) = own.song_bars(&song)
                {
                    take["song_bars"] = bars.into();
                }
                take
            };
            let tell = |what: &str, turn: &Turn| {
                if what == "passed" {
                    own.goes_on(id, turn);
                }
                own.told(id, json!({"what": what, "take": with_bars(what, turn)}), false);
            };
            let last = match catch_unwind(AssertUnwindSafe(|| work(&tell))) {
                Ok(Ok(turn)) => json!({"what": "done", "take": with_bars("done", &turn)}),
                Ok(Err(why)) => json!({"what": "failed", "why": why.why}),
                Err(_) => json!({"what": "failed", "why": "This went wrong in zpkt"}), // the page has to hear of it
            };
            own.told(id, last, true);
        });
        id
    }

    fn told(&self, id: i64, row: Value, done: bool) {
        if let Some(job) = held(&self.now).jobs.get_mut(&id) {
            job.news.push(row);
            job.done = done;
        }
        self.new.notify_all();
    }

    /// The message went to the next model, and this job follows it.
    fn goes_on(&self, id: i64, turn: &Turn) {
        let to = turn.passed_to();
        if let (Some(to), Some(job)) = (to, held(&self.now).jobs.get_mut(&id)) {
            (job.to, job.passed) = (to.key(), true);
        }
    }

    /// The job of this tap, if it was here already.
    fn known(&self, key: &str) -> Option<(i64, i64)> {
        let now = held(&self.now);
        now.jobs.iter().find(|(_, job)| !key.is_empty() && job.key == key).map(|(id, job)| (*id, job.turn))
    }

    /// A message for one of the models. Answers the job and the turn. `first`: tell of it before anybody answers.
    fn send(self: &Arc<Page>, asked: &Asked, first: bool) -> Result<(i64, i64), Wrong> {
        if let Some(known) = self.known(&asked.key) {
            return Ok(known);
        }
        // a tap on the model that the message is with by now, since another one passed it on
        let same = |job: &Job| {
            job.passed && !job.done && job.song == asked.song && Some(job.turn) == asked.of && job.to == asked.to.key()
        };
        if let Some((id, job)) = held(&self.now).jobs.iter().find(|(_, job)| same(job)) {
            return Ok((*id, job.turn));
        }
        let talk = self.talk(&asked.song)?;
        if !talk.on() {
            return Err(Wrong::new(OFF));
        }
        let place = talk.enter(&asked.text, asked.of, asked.to, &asked.key)?;
        let (id, here) = (place.id, asked.here.clone());
        let job = Job {
            song: asked.song.clone(),
            text: if asked.of.is_none() { asked.text.clone() } else { String::new() },
            key: asked.key.clone(),
            turn: id,
            to: asked.to.key(),
            ..Job::default()
        };
        let work = move |tell: Tell| {
            if let Some(turn) = talk.turn(place.id).filter(|_| first) {
                tell("asked", &turn);
            }
            talk.answered(&place, &here, &|what, turn| {
                if first || what != "said" {
                    tell(what, turn);
                }
            })
        };
        Ok((self.begin(job, work), id))
    }

    /// Sends a new message to multiple models simultaneously on the same turn.
    /// Enters every model into the turn pool BEFORE starting any worker thread so sibling tiers
    /// never race with auto-apply or pass-on.
    fn send_many(self: &Arc<Page>, asked: &Asked, extra: &[Who]) -> Result<(i64, i64, Vec<Value>), Wrong> {
        let mut all_targets = vec![asked.to];
        for &who in extra {
            if !all_targets.contains(&who) {
                all_targets.push(who);
            }
        }
        if let Some((primary_job, id)) = self.known(&asked.key) {
            let mut jobs = vec![json!({"to": asked.to.key(), "job": primary_job})];
            for &other in &all_targets[1..] {
                let sub_key = format!("{}:{}", asked.key, other.key());
                if let Some((sub_job, _)) = self.known(&sub_key) {
                    jobs.push(json!({"to": other.key(), "job": sub_job}));
                }
            }
            return Ok((primary_job, id, jobs));
        }
        let talk = self.talk(&asked.song)?;
        if !talk.on() {
            return Err(Wrong::new(OFF));
        }
        let primary = talk.enter(&asked.text, None, asked.to, &asked.key)?;
        let id = primary.id;
        let mut entered = vec![(asked.to, asked.key.clone(), primary, true)];
        for &other in &all_targets[1..] {
            let sub_key = format!("{}:{}", asked.key, other.key());
            if let Ok(place) = talk.enter("", Some(id), other, &sub_key) {
                entered.push((other, sub_key, place, false));
            }
        }
        let mut jobs = Vec::with_capacity(entered.len());
        let mut primary_job = 0;
        for (idx, (who, key, place, is_primary)) in entered.into_iter().enumerate() {
            let talk = Arc::clone(&talk);
            let here = asked.here.clone();
            let job = Job {
                song: asked.song.clone(),
                text: if is_primary { asked.text.clone() } else { String::new() },
                key,
                turn: id,
                to: who.key(),
                ..Job::default()
            };
            let work = move |tell: Tell| {
                if let Some(turn) = talk.turn(place.id) {
                    tell("asked", &turn);
                }
                talk.answered(&place, &here, tell)
            };
            let job_id = self.begin(job, work);
            if idx == 0 {
                primary_job = job_id;
            }
            jobs.push(json!({"to": who.key(), "job": job_id}));
        }
        Ok((primary_job, id, jobs))
    }

    fn keep(
        self: &Arc<Page>,
        song: &str,
        id: i64,
        name: String,
        heard: Vec<String>,
        (base, key): (String, String),
    ) -> Result<i64, Wrong> {
        if let Some((job, _)) = self.known(&key) {
            return Ok(job);
        }
        let (talk, own) = (self.talk(song)?, self.clone());
        let job = Job { song: song.into(), key, turn: id, ..Job::default() };
        let place = talk.tapped();
        Ok(self.begin(job, move |tell| {
            let turn = talk.pick(id, &name, &base, place, tell)?;
            if turn.kept != name {
                return Ok(turn); // it has to be heard once more first
            }
            let each = turn.versions.iter().map(|version| (py::said(version, "name"), version["edits"].clone()));
            let mut edits: Row = each.collect();
            if edits.is_empty() {
                edits.insert("after".into(), json!(turn.edits));
            }
            own.note(json!({"type": "pick", "song": talk.book.id, "turn": id, "message": turn.message,
                            "versions": edits, "picked": name, "heard": heard}))?;
            Ok(turn)
        }))
    }

    fn versions(&self, song: &str) -> Result<Value, Wrong> {
        let mut saved = self.talk(song)?.saved()?;
        saved.reverse();
        Ok(json!({"versions": saved}))
    }

    /// Opens a version. The messages of before were about another state of the song, so a new conversation begins.
    fn put_back(&self, song: &str, n: i64) -> Result<Value, Wrong> {
        let talk = self.talk(song)?;
        let mut done = talk.open(&n.to_string())?;
        talk.begin_anew()?;
        for note in done["notes"].as_array_mut().into_iter().flatten() {
            *note = rx!(r"\A/.*/").sub(&py::text_of(note), |_| String::new()).into(); // a file's name, and not where it is
        }
        Ok(done)
    }

    /// The song as the Song tab draws it. It is asked for every few seconds, so without a change nothing is read.
    fn whole(&self, song: &str, had: &str) -> Result<Value, Wrong> {
        let known = runs::projects(&self.rig);
        let folder = known.get(song).ok_or_else(|| Wrong::new("this song is not here any more"))?;
        let made = std::fs::metadata(folder.join("project.json"))?;
        let at = i128::from(made.mtime()) * 1_000_000_000 + i128::from(made.mtime_nsec());
        let rev = format!("{at}-{}", made.len());
        if rev == had {
            return Ok(json!({"same": true}));
        }
        let mut found = timeline::view(&runs::find(&self.rig, song)?);
        let files = found.shift_remove("files");
        let files = files.iter().filter_map(Value::as_array).flatten().filter_map(Value::as_str);
        let marks: HashMap<String, String> = files.map(|file| (file.to_owned(), self.files.mark(file))).collect();
        let clips = found.get_mut("clips").and_then(Value::as_object_mut);
        for file in clips.into_iter().flatten().filter_map(|(_, clip)| clip.get_mut("file")) {
            *file = file.as_str().and_then(|own| marks.get(own)).cloned().unwrap_or_default().into();
        }
        found.insert("rev".into(), rev.into());
        Ok(found.into())
    }

    fn note(&self, row: Value) -> Result<(), Wrong> {
        let home = self.rig.home().join("chat");
        files::folder(&home)?;
        let first = [("t".to_owned(), json!(clock::now()))];
        let row = first.into_iter().chain(row.as_object().cloned().unwrap_or_default()).collect();
        Ok(files::add(&home.join("picks.jsonl"), &[row])?)
    }

    fn news(&self, id: i64, since: usize) -> Result<Value, Wrong> {
        let quiet = |now: &mut Now| now.jobs.get(&id).is_some_and(|job| !job.done && job.news.len() <= since);
        let waits = self.new.wait_timeout_while(held(&self.now), WAIT, quiet);
        let (now, _) = waits.unwrap_or_else(PoisonError::into_inner);
        let Some(job) = now.jobs.get(&id) else {
            return Err(Wrong::new("zpkt was started anew meanwhile. Reload the page to see what was done"));
        };
        let new = &job.news[since.min(job.news.len())..];
        Ok(json!({"news": new, "at": job.news.len(), "done": job.done}))
    }

    /// The mark of the whole song as it is. `ready` is false while it is rendered: the page asks again then.
    fn song_now(self: &Arc<Page>, song: &str) -> Result<Value, Wrong> {
        let talk = self.talk(song)?;
        let new = {
            let mut now = held(&self.now);
            let new = !now.renders.contains_key(song);
            now.renders.entry(song.into()).or_default();
            new
        };
        if new {
            let (own, song) = (self.clone(), song.to_owned());
            std::thread::spawn(move || {
                let file = catch_unwind(AssertUnwindSafe(|| talk.now())).unwrap_or_default();
                held(&own.now).renders.insert(song, Some(file));
                own.new.notify_all();
            });
        }
        let going = |now: &mut Now| now.renders.get(song).is_some_and(Option::is_none);
        let waits = self.new.wait_timeout_while(held(&self.now), WAIT, going);
        let (mut now, _) = waits.unwrap_or_else(PoisonError::into_inner);
        match now.renders.get(song).cloned() {
            Some(None) => Ok(json!({"ready": false})),
            file => {
                now.renders.remove(song);
                Ok(json!({"ready": true, "whole": self.sounds.mark(&file.flatten().unwrap_or_default())}))
            }
        }
    }

    // ---- what is asked --------------------------------------------------------------------------------------------------

    fn answer(self: &Arc<Page>, asked: &Request) -> Reply {
        let rest = asked.rest.as_str();
        if asked.looks() && rest.is_empty() {
            return Reply::page(HTML);
        }
        if let Some((_, kind, text)) = FILES.iter().find(|(file, ..)| asked.looks() && *file == rest) {
            return Reply::new(200, *text, kind);
        }
        let done = if asked.looks() {
            if !asked.yours() {
                return error(401, "Open the chat in the app, or reload it");
            }
            self.get(rest, asked)
        } else {
            if asked.method != "POST"
                || ![
                    "/open",
                    "/new",
                    "/reference",
                    "/options",
                    "/aliases",
                    "/say",
                    "/send",
                    "/stop",
                    "/keep",
                    "/why",
                    "/save",
                    "/put-back",
                ]
                .contains(&rest)
            {
                return Reply::not_found();
            }
            if !asked.person() {
                return error(401, "Only this page can do that. Reload it and try again");
            }
            asked.json(20_000).map_err(|_| Bad::Form).and_then(|body| self.post(rest, &body))
        };
        match done {
            Ok(reply) => reply,
            Err(Bad::Wrong(why)) => error(409, &why.why),
            Err(Bad::Form) => error(400, "The page asked for something that isn't there"),
        }
    }

    fn get(self: &Arc<Page>, rest: &str, asked: &Request) -> Result<Reply, Bad> {
        let of = |name: &str| asked.query.get(name).map(String::as_str);
        let song = || of("song").ok_or(Bad::Form);
        let whole = |text: &str| text.trim().parse::<i64>().map_err(|_| Bad::Form);
        let told = match rest {
            "/songs.json" => self.songs(),
            "/news" => {
                let since = usize::try_from(whole(of("from").unwrap_or("0"))?).unwrap_or(0);
                self.news(whole(of("job").ok_or(Bad::Form)?)?, since)?
            }
            "/versions" => self.versions(song()?)?,
            "/reference" => self.reference_get(song()?)?,
            "/options" => self.options_get(),
            "/aliases" => self.aliases_get(of("song"))?,
            "/build-queue" => json!({"items": crate::build_queue::list(&self.rig)}),
            "/now" => self.song_now(song()?)?,
            "/whole" => self.whole(song()?, of("had").unwrap_or_default())?,
            _ => {
                if let Some(mark) = rest.strip_prefix("/outline/").and_then(|name| name.strip_suffix(".json")) {
                    // it may have gone away, or be no sound
                    let drawn = self.files.find(mark).and_then(|file| timeline::outline(&file, OUTLINE).ok());
                    let Some(drawn) = drawn else { return Ok(error(404, "This file is not here any more")) };
                    let mut reply = Reply::json(200, &drawn);
                    reply.cache = "private, max-age=86400, immutable";
                    return Ok(reply);
                }
                let Some(name) = rest.strip_prefix("/sound/") else { return Ok(Reply::not_found()) };
                if let Some(mark) = name.strip_suffix(".json") {
                    let tempo = of("tempo").and_then(py::float).filter(|tempo| *tempo > 0.0).ok_or(Bad::Form)?;
                    let loud = self.sounds.find(mark).and_then(|file| sound::loud_bars(&file, tempo));
                    return Ok(match loud {
                        Some(loud) => Reply::json(200, &json!({"loud": loud})),
                        None => error(404, "This sound is not here any more"),
                    });
                }
                let Some(mark) = name.strip_suffix(".flac") else { return Ok(Reply::not_found()) };
                let bars = match of("bars") {
                    Some(bars) => {
                        let (first, last) = bars.split_once('-').ok_or(Bad::Form)?;
                        let (first, last) = (whole(first)?, whole(last)?);
                        Some((first.max(1), last.max(first).min(first.saturating_add(63))))
                    }
                    None => None,
                };
                let tempo = py::float(of("tempo").unwrap_or("120")).filter(|tempo| *tempo > 0.0).ok_or(Bad::Form)?;
                let made = self.sounds.find(mark).and_then(|file| sound::packed(&file, bars, tempo));
                let Some(made) = made else {
                    return Ok(error(404, "This sound is not here any more. Reload the page"));
                };
                let kind = flac::kind(&made);
                let mut reply = Reply::new(200, made, kind);
                reply.cache = "private, max-age=86400, immutable";
                return Ok(reply);
            }
        };
        Ok(Reply::json(200, &told))
    }

    fn post(self: &Arc<Page>, rest: &str, asked: &Value) -> Result<Reply, Bad> {
        let of = |name: &str| asked.get(name).ok_or(Bad::Form);
        let said = |name: &str, most: usize| Ok::<_, Bad>(py::first(&py::text_of(of(name)?), most).to_owned());
        let whole = |name: &str| py::int(of(name)?).ok_or(Bad::Form);
        if rest == "/new" {
            let name = said("name", 80)?;
            let tempo = asked.get("tempo").and_then(Value::as_f64).unwrap_or(128.0);
            let bars = asked.get("bars").and_then(py::int);
            let starter = asked.get("starter").and_then(Value::as_str).unwrap_or("");
            let told = self.create_song(&name, tempo, bars, starter)?;
            return Ok(Reply::json(200, &told));
        }
        if rest == "/options" {
            let cascade = match asked.get("cascade_smart_slow") {
                Some(v) => Some(v.as_bool().ok_or(Bad::Form)?),
                None => None,
            };
            let ask_all = match asked.get("ask_all_tiers") {
                Some(v) => Some(v.as_bool().ok_or(Bad::Form)?),
                None => None,
            };
            if cascade.is_none() && ask_all.is_none() {
                return Err(Bad::Form);
            }
            let told = self.options_set(cascade, ask_all)?;
            return Ok(Reply::json(200, &told));
        }
        if rest == "/build-queue" {
            let id = said("id", 80)?;
            let action = said("action", 20)?;
            let item = crate::build_queue::set_status(&self.rig, &id, &action)?;
            let items = crate::build_queue::list(&self.rig);
            return Ok(Reply::json(200, &json!({"item": item, "items": items})));
        }
        if rest == "/aliases" {
            let song_name = asked.get("song").and_then(Value::as_str).unwrap_or("");
            let scope_str = asked.get("scope").and_then(Value::as_str).unwrap_or("song");
            let scope = crate::ontology::Scope::parse(scope_str).ok_or(Bad::Form)?;
            let alias = said("alias", 80)?;
            let remove = asked.get("remove").and_then(Value::as_bool).unwrap_or(false);
            let target = if remove { String::new() } else { said("target", 160)? };
            let told = self.aliases_post(song_name, scope, &alias, &target, remove)?;
            return Ok(Reply::json(200, &told));
        }
        let song = &said("song", usize::MAX)?;
        let told = match rest {
            "/open" => self.open(song)?,
            "/reference" => {
                if asked.get("clear").and_then(Value::as_bool) == Some(true) {
                    self.reference_clear(song)?
                } else {
                    let path = said("path", 1024)?;
                    self.reference_set(song, &path)?
                }
            }
            // as it was with one model
            "/say" => {
                let (text, here) = (said("text", 4000)?, asked.get("here").cloned().unwrap_or_default());
                let (key, to) = (String::new(), Who::Superfast);
                json!({"job": self.send(&Asked { song: song.clone(), text, of: None, to, key, here }, false)?.0})
            }
            "/send" => {
                let here = asked.get("here").cloned().unwrap_or_default();
                let to = Who::of(&said("to", 20)?).ok_or(Bad::Form)?;
                let of = asked.get("of").and_then(py::int);
                let text = if of.is_some() { String::new() } else { said("text", 4000)? };
                let req = Asked { song: song.clone(), text: text.clone(), of, to, key: said("key", 80)?, here };
                let opts = crate::chat::load_options(&self.rig);
                if of.is_none() && opts.ask_all_tiers && !self.talk(song)?.is_local_command(&text) {
                    let tiers = crate::chat::enabled_tiers(&self.rig, opts);
                    let (job, id, jobs) = self.send_many(&req, &tiers)?;
                    json!({"job": job, "id": id, "jobs": jobs})
                } else {
                    let (job, id) = self.send(&req, true)?;
                    json!({"job": job, "id": id, "jobs": [{"to": to.key(), "job": job}]})
                }
            }
            "/stop" => {
                let to = said("to", 20)?;
                let id = whole("id")?;
                if to != "zpkt" {
                    self.talk(song)?.stop(id, Who::of(&to).ok_or(Bad::Form)?);
                }
                json!({"ok": true})
            }
            "/save" => {
                let name = asked.get("name").filter(|name| zpkt_base::project::truthy(name));
                self.talk(song)?.save(&name.map(py::text_of).unwrap_or_default())?
            }
            "/put-back" => self.put_back(song, whole("n")?)?,
            "/keep" => {
                let heard = asked.get("heard").and_then(Value::as_array).into_iter().flatten().take(10);
                let heard = heard.map(|one| py::first(&py::text_of(one), 10).to_owned()).collect();
                let own = |name: &str| said(name, 80).unwrap_or_default();
                json!({"job": self.keep(song, whole("id")?, said("name", 10)?, heard, (own("base"), own("key")))?})
            }
            _ => {
                let (talk, id, why) = (self.talk(song)?, whole("id")?, said("why", 2000)?);
                self.note(json!({"type": "why", "song": talk.book.id, "turn": id, "why": why}))?;
                json!({"ok": true})
            }
        };
        Ok(Reply::json(200, &told))
    }
}

/// A message for a model, as the page sends it.
struct Asked {
    song: String,
    text: String,
    /// The turn whose message it is, in place of `text`.
    of: Option<i64>,
    to: Who,
    key: String,
    here: Value,
}

/// Why a question gets no answer.
enum Bad {
    Wrong(Wrong),
    /// It is none that the page asks.
    Form,
}

impl From<Wrong> for Bad {
    fn from(why: Wrong) -> Bad {
        Bad::Wrong(why)
    }
}

fn error(code: u16, why: &str) -> Reply {
    Reply::json(code, &json!({"error": why}))
}

/// The page and what it asks.
pub fn mounts(rig: &Rig) -> Vec<(&'static str, Mount)> {
    let page = Page::new(rig.clone());
    vec![("/daw/chat", Box::new(move |asked: &Request| Ok::<_, No>(page.answer(asked))))]
}
