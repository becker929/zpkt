//! Render a project: a graph of small jobs, each named by a fingerprint of everything that made it, run in parallel
//! (`zpkt.daw.render`).
//!
//! A job's fingerprint is made from its settings and its inputs' fingerprints, never from audio. So the whole graph is
//! known before anything runs, and a job whose file is in the cache is not run again. The names are Python's own: a
//! cache serves both.

use std::collections::{BTreeMap, HashMap, HashSet};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{Receiver, channel};
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::time::{Instant, UNIX_EPOCH};

use zpkt_base::json::{Map, json};
use zpkt_base::project::{get, id, list, number, text, yes};
use zpkt_base::rig::Rig;
use zpkt_base::{Error, Project, Result, Value, fingerprint};
use zpkt_dsp::envelope::{Clock, MixerMoves, Scale, glide, mixer_gains};

use crate::clips::{EDGE_FADE_S, beats_to_frames, clip_frame, fade_curve, pan_gains, placed, waited};
use crate::plan::{self, Source, Stage};
use crate::store::{Store, cut};
use crate::{Sound, knobs, lacks, places, returns, silence, wav};

pub const RATE: u32 = 44100;
/// What makes a track one stem of Live's, fader and all.
const MIXER_FLAGS: [&str; 4] = ["mixer automation", "track delay", "frozen", "clip envelopes"];
/// A key taken after the keying track's fader.
const POST_MIXER_TAPS: [&str; 2] = ["TrackOut", "PostMixerOut"];
/// Raise it, here and in Python, when the renderer's own sound changes.
pub const ENGINE: i64 = 10;
/// `zpkt.daw.host.VERSION` and `zpkt.daw.drumrack.VERSION`.
pub const HOST: i64 = 3;
pub const RACK: i64 = 1;
/// Every job renders this many beats past the range asked for, and what goes out is cut to the range.
pub const TAIL_BEATS: f64 = 1.0;
/// A set longer than this is no song (a collage of raw takes): its ranges are rendered alone.
const WHOLE_MAX_S: f64 = 900.0;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Kind {
    Clips,
    Mix,
    Late,
    Send,
    Fader,
    Refader,
    Ours,
    Live,
}

impl Kind {
    pub fn said(self) -> &'static str {
        match self {
            Kind::Clips => "clips",
            Kind::Mix => "mix",
            Kind::Late => "late",
            Kind::Send => "send",
            Kind::Fader => "fader",
            Kind::Refader => "refader",
            Kind::Ours => "ours",
            Kind::Live => "live",
        }
    }
}

/// One signal of the song.
#[derive(Clone, Debug)]
pub struct Job {
    /// The fingerprint: the job's name, and its file's in the cache.
    pub fp: String,
    pub kind: Kind,
    /// The jobs whose sound it needs.
    pub deps: Vec<String>,
    pub track: i64,
    pub track_name: String,
    /// What else the job says, by its kind (`zpkt.daw.jobs`).
    pub more: Value,
}

impl Job {
    /// Nothing but Live's devices in the renderer's own version? Then no plug-in has to be opened for it.
    pub fn arithmetic(&self) -> bool {
        let devices = list(&self.more, "devices");
        self.kind == Kind::Ours && !devices.is_empty() && devices.iter().all(plan::arithmetic_device)
    }

    /// A stage with a plug-in in it: it goes to the crew.
    pub fn heavy(&self) -> bool {
        self.kind == Kind::Ours && !self.arithmetic()
    }

    pub fn input(&self) -> Option<&str> {
        get(&self.more, "input").as_str()
    }
}

pub type Jobs = HashMap<String, Arc<Job>>;

/// Who renders the stages with plug-ins (`zpkt.daw.workers.Crew`, and the house of plug-ins that are kept open).
pub trait Crew: Send + Sync {
    /// The whole render that the chains are of.
    fn know(&self, _jobs: &Jobs, _frames: usize) {}
    /// This chain will run: open its devices as soon as there is room.
    fn expect(&self, name: &str, devices: &[Value], blobs: &Path, rate: u32) -> Result<()>;
    /// Run the job, as `zpkt_host::hosted::run_chain` takes it. The answer is what ran, or why it did not.
    fn run(&self, name: &str, job: &Value) -> Result<Receiver<Result<Value>>>;
    /// End everything at once, whatever it is doing: every `run` fails.
    fn stop(&self) {}
    /// Send home whoever still waits.
    fn close(&self) {}
}

/// New processes, one for each chain.
impl Crew for zpkt_host::crew::Crew {
    fn expect(&self, name: &str, devices: &[Value], blobs: &Path, rate: u32) -> Result<()> {
        self.expect(name, devices, blobs, rate)
    }

    fn run(&self, name: &str, job: &Value) -> Result<Receiver<Result<Value>>> {
        self.run(name, job)
    }

    fn stop(&self) {
        self.stop();
    }

    fn close(&self) {
        self.close();
    }
}

/// Hires a crew of so many, for a quick render or not.
pub type Hire = Arc<dyn Fn(usize, bool) -> Result<Arc<dyn Crew>> + Send + Sync>;
pub type Say = Arc<dyn Fn(&str) + Send + Sync>;
/// `importer.mixer_as_saved`: the track's fader and balance as the set has them.
pub type Saved = Arc<dyn Fn(&Project, &Value) -> Result<Value> + Send + Sync>;

#[derive(Clone)]
pub struct Options {
    pub rate: u32,
    /// How many chains run at once (0: as many as there are cores, less two).
    pub workers: usize,
    pub merge: bool,
    /// Use no cache: names that nobody will ask for again.
    pub salt: String,
    /// Every job is made over the whole song and the range is cut out of it.
    pub whole: bool,
    /// Take plug-ins that are kept open, and what only they make.
    pub quick: bool,
    /// Where files go that are no render of the song's. None: its renders folder.
    pub into: Option<PathBuf>,
    pub log: Say,
    pub hire: Hire,
    pub saved: Saved,
}

impl Default for Options {
    fn default() -> Options {
        Options {
            rate: RATE,
            workers: 0,
            merge: true,
            salt: String::new(),
            whole: true,
            quick: false,
            into: None,
            log: Arc::new(|_| ()),
            hire: Arc::new(|size, _quick| Ok(Arc::new(zpkt_host::crew::Crew::new(size)))),
            saved: Arc::new(zpkt_project::importer::mixer_as_saved),
        }
    }
}

/// Why a render did not come to its end.
#[derive(Debug)]
pub enum Stopped {
    /// It reached stages that the renderer cannot run: which devices, by track.
    NeedsLive(lacks::ByTrack),
    Failed(Error),
}

impl std::fmt::Display for Stopped {
    fn fmt(&self, to: &mut std::fmt::Formatter) -> std::fmt::Result {
        match self {
            Stopped::NeedsLive(missing) => to.write_str(&lacks::said(missing)),
            Stopped::Failed(why) => why.fmt(to),
        }
    }
}

impl From<Error> for Stopped {
    fn from(why: Error) -> Self {
        Stopped::Failed(why)
    }
}

/// What a render made.
#[derive(Clone, Debug)]
pub struct Done {
    pub files: Vec<(String, PathBuf)>,
    pub fingerprints: Vec<(String, Option<String>)>,
    /// {"jobs", "cached", "ours", "live", "light", "waves", "ranged"}
    pub counts: Value,
    pub record: Vec<Value>,
    pub spent: Value,
    pub seconds: f64,
    pub exact: bool,
}

/// What the states of a project share in one render.
pub struct Shared {
    pub store: Arc<Store>,
    jobs: Mutex<Jobs>,
    crew: Mutex<Option<Arc<dyn Crew>>>,
    halted: AtomicBool,
    /// Whole songs that are the one of before with an edit's stretch in it.
    pub joined: Mutex<HashSet<String>>,
    /// Those of `joined` that the plug-ins which are kept open hold as well.
    pub taken: Mutex<HashSet<String>>,
    /// Chains made anew that a quick render had made: how far off it was.
    pub proven: Mutex<Vec<Value>>,
}

fn lock<T>(what: &Mutex<T>) -> MutexGuard<'_, T> {
    what.lock().unwrap_or_else(PoisonError::into_inner)
}

/// One render of a range of a project.
#[derive(Clone)]
pub struct Render {
    project: Arc<Project>,
    pub options: Options,
    pub asked_start: f64,
    pub asked_end: f64,
    pub tempo: f64,
    /// Where every job starts, and where it stops.
    pub start: f64,
    pub end: f64,
    pub frames: usize,
    pub asked_frames: usize,
    pub offset: usize,
    base: Value,
    near: Option<PathBuf>,
    rig: Rig,
    pub shared: Arc<Shared>,
    post: HashMap<i64, Option<String>>,
    pre: HashMap<i64, Option<String>>,
}

/// A Python number: whole ones stay whole, since a fingerprint tells 1 from 1.0.
#[derive(Clone, Copy)]
struct Num(f64, bool);

impl Num {
    fn of(value: &Value) -> Num {
        Num(value.as_f64().unwrap_or_default(), !value.is_f64())
    }

    fn plus(self, other: Num) -> Num {
        Num(self.0 + other.0, self.1 && other.1)
    }

    fn less(self, other: Num) -> Num {
        Num(self.0 - other.0, self.1 && other.1)
    }

    fn value(self) -> Value {
        if self.1 { json!(self.0 as i64) } else { json!(self.0) }
    }
}

/// Every note the MIDI clips play in [start, end), with its beat counted from `start`; loops are played out.
pub fn expand_notes(clips: &[Value], start: f64, end: f64) -> Vec<Value> {
    let mut out: Vec<[Value; 4]> = Vec::new();
    for clip in clips.iter().filter(|clip| text(clip, "kind") == "midi") {
        let of = |key: &str| Num::of(get(clip, key));
        let (begins, ends, loop_start, loop_end) = (of("start"), of("end"), of("loop_start"), of("loop_end"));
        let (looped, rel) = (yes(clip, "loop_on"), of("start_rel"));
        let turn = loop_end.less(loop_start);
        let offset = loop_start.plus(rel); // the clip-time that sounds at the clip's first beat
        let rounds =
            if looped && turn.0 > 0.0 { ((ends.less(begins).0 + rel.0) / turn.0).ceil() as i64 + 1 } else { 1 };
        for round in 0..rounds {
            for note in list(clip, "notes") {
                let part = |n: usize| note.get(n).cloned().unwrap_or_default();
                let (at, long) = (Num::of(&part(1)), Num::of(&part(2)));
                if looped && at.0 < loop_start.0 && round > 0 {
                    continue; // a note before the loop is heard only on the way in, in the first round
                }
                if looped && at.0 >= loop_end.0 && (round > 0 || offset.0 < loop_end.0) {
                    continue; // the clip turns back at the loop's end and never gets to it
                }
                let song = begins.plus(at.less(offset)).plus(Num(round as f64 * turn.0, turn.1));
                let stop = song.plus(long);
                let stop = if ends.0 < stop.0 { ends } else { stop };
                if song.0 < begins.0 || song.0 >= ends.0 || song.0 >= end || song.0 < start {
                    continue;
                }
                out.push([part(0), json!(song.0 - start), stop.less(song).value(), part(3)]);
            }
        }
    }
    let of = |value: &Value| value.as_f64().unwrap_or_default();
    out.sort_by(|a, b| of(&a[1]).total_cmp(&of(&b[1])).then(of(&a[0]).total_cmp(&of(&b[0]))));
    out.into_iter().map(|note| Value::from(note.to_vec())).collect()
}

/// A track's name as a file can have it.
fn safe(name: &str) -> String {
    name.chars().map(|ch| if ch.is_alphanumeric() || ch == '-' || ch == '_' { ch } else { '_' }).collect()
}

/// `f"{value:g}"`, for the beats in a file's name.
pub fn short(value: f64) -> String {
    if value == 0.0 {
        return "0".into();
    }
    let power = format!("{value:.5e}").split_once('e').and_then(|(_, power)| power.parse::<i32>().ok()).unwrap_or(0);
    let trimmed = |text: String| match text.split_once('.') {
        Some(_) => text.trim_end_matches('0').trim_end_matches('.').to_owned(),
        None => text,
    };
    if (-4..6).contains(&power) {
        return trimmed(format!("{value:.*}", (5 - power).max(0) as usize));
    }
    let said = format!("{value:.5e}");
    let (digits, _) = said.split_once('e').unwrap_or((&said, ""));
    format!("{}e{}{:02}", trimmed(digits.to_owned()), if power < 0 { '-' } else { '+' }, power.abs())
}

/// What stands for a track or a device in a fingerprint: its XML, less what Live changes on every save, and the knobs that
/// are turned since, also in the racks inside of it.
fn same(thing: &Value) -> Value {
    let its = if yes(thing, "print") { get(thing, "print").clone() } else { get(thing, "xml").clone() };
    let knobs = knobs::turned(thing);
    if knobs.is_empty() { its } else { json!([its, knobs]) }
}

/// `round(value, 6)`, to tell whether two clips touch.
fn six(value: f64) -> String {
    format!("{value:.6}")
}

impl Render {
    pub fn new(project: Project, rig: &Rig, start: f64, end: Option<f64>, options: Options) -> Result<Render> {
        project.whole()?;
        let (rate, tempo) = (options.rate, project.tempo());
        let asked_end = end.unwrap_or_else(|| project.end_beat());
        let song = project.end_beat().max(asked_end);
        let whole = options.whole && song * 60.0 / tempo <= WHOLE_MAX_S;
        let from = if whole { 0.0 } else { start };
        let to = if whole { song } else { asked_end } + TAIL_BEATS;
        let mut base = vec![json!(ENGINE), json!(from), json!(to), json!(rate), json!(tempo)];
        if !options.salt.is_empty() {
            base.push(options.salt.clone().into());
        }
        places::move_in(rig, &project, &*options.log)?; // once, after the rig named a fast disk
        let cache = places::cache(rig, &project);
        std::fs::create_dir_all(&cache)?;
        if options.salt.is_empty() {
            places::current(rig, &project, &*options.log)?;
        }
        let frames = beats_to_frames(to - from, tempo, rate).max(0) as usize;
        let near = places::near(rig, &project);
        let project = Arc::new(knobs::ready(rig, project, &*options.log));
        let own = rig.clone();
        let (rig, looked) = (rig.clone(), project.clone());
        let look = Box::new(move || places::elsewhere(&rig, &looked));
        let store = Arc::new(Store::new(cache, frames, options.quick, look));
        Ok(Render {
            asked_start: start,
            asked_end,
            tempo,
            start: from,
            end: to,
            frames,
            asked_frames: beats_to_frames(asked_end - start, tempo, rate).max(0) as usize,
            offset: (clip_frame(start, tempo, rate) - clip_frame(from, tempo, rate)).max(0) as usize,
            base: base.into(),
            near,
            rig: own,
            project,
            options,
            shared: Arc::new(Shared {
                store,
                jobs: Mutex::default(),
                crew: Mutex::default(),
                halted: AtomicBool::new(false),
                joined: Mutex::default(),
                taken: Mutex::default(),
                proven: Mutex::default(),
            }),
            post: HashMap::new(),
            pre: HashMap::new(),
        })
    }

    pub fn project(&self) -> &Project {
        &self.project
    }

    pub fn project_arc(&self) -> Arc<Project> {
        self.project.clone()
    }

    pub fn store(&self) -> &Arc<Store> {
        &self.shared.store
    }

    pub fn job(&self, fp: &str) -> Option<Arc<Job>> {
        lock(&self.shared.jobs).get(fp).cloned()
    }

    pub fn jobs(&self) -> Jobs {
        lock(&self.shared.jobs).clone()
    }

    fn log(&self, line: &str) {
        (self.options.log)(line);
    }

    /// The same render of another state of the project. The two share their jobs and the cache, so what they have in
    /// common is made once.
    pub fn fork(&self, project: Project) -> Render {
        let (post, pre) = (HashMap::new(), HashMap::new());
        let project = Arc::new(knobs::ready(&self.rig, project, &*self.options.log));
        Render { project, post, pre, ..self.clone() }
    }

    /// End `run` from another thread: it fails.
    pub fn halt(&self) {
        self.shared.halted.store(true, Ordering::SeqCst);
        if let Some(crew) = lock(&self.shared.crew).as_ref() {
            crew.stop();
        }
    }

    // ---- the graph --------------------------------------------------------------------------------------------------

    fn add(&self, kind: Kind, deps: Vec<String>, track: &Value, more: Value, identity: Option<Value>) -> String {
        let named = [
            kind.said().into(),
            self.base.clone(),
            deps.iter().cloned().map(Value::from).collect(),
            identity.unwrap_or_else(|| more.clone()),
        ];
        let fp = fingerprint(&named);
        lock(&self.shared.jobs).entry(fp.clone()).or_insert_with(|| {
            let track_name = text(track, "name").to_owned();
            Arc::new(Job { fp: fp.clone(), kind, deps, track: id(track), track_name, more })
        });
        fp
    }

    /// What arrives at the top of the track's chain: its own clips and everything that plays into it.
    fn input(&mut self, track: &Value) -> Result<Option<String>> {
        let project = self.project.clone();
        let mut parts: Vec<(String, Value)> = Vec::new();
        let one = || json!(1.0);
        if plan::source(track) == Source::Clips
            && let Some(clips) = self.clips(track)?
        {
            parts.push((clips, one()));
        }
        for feeder in project.feeders(track) {
            let Some(mut fp) = self.post(feeder)? else { continue };
            if text(feeder, "kind") == "return" && text(track, "kind") != "main" {
                let late = self.late(feeder, track); // Live lines a return up for the main, not for this track
                if late != 0 {
                    fp = self.add(Kind::Late, vec![fp], feeder, json!({"samples": late}), None);
                }
            }
            parts.push((fp, one()));
        }
        if text(track, "kind") == "return" {
            let index = plan::return_index(&project, track);
            for sender in project.tracks().iter().filter(|sender| plan::sends(sender, index)) {
                // Set to "Pre", a return takes the sender before its fader and balance. A track that is switched off
                // sends nothing either way.
                let fp = if !yes(track, "pre") {
                    self.post(sender)?
                } else if yes(sender, "on") {
                    self.pre(sender)?
                } else {
                    None
                };
                let Some(fp) = fp else { continue };
                let drawn = get(get(sender, "send_moves"), &index.to_string());
                if zpkt_base::project::truthy(drawn) {
                    let more = json!({"moves": drawn, "to": get(track, "id")});
                    parts.push((self.add(Kind::Send, vec![fp], sender, more, None), one()));
                } else {
                    parts.push((fp, list(sender, "sends")[index].clone()));
                }
            }
        }
        if parts.is_empty() {
            return Ok(None);
        }
        if parts.len() == 1 && parts[0].1.as_f64() == Some(1.0) {
            return Ok(parts.pop().map(|part| part.0));
        }
        let (deps, gains): (Vec<String>, Vec<Value>) = parts.into_iter().unzip();
        Ok(Some(self.add(Kind::Mix, deps, track, json!({ "gains": gains }), None)))
    }

    fn clips(&self, track: &Value) -> Result<Option<String>> {
        // Only two default edges that meet are crossfaded. A fade drawn on either side keeps the two clips apart: the
        // earlier one fades to nothing at the seam, and the later one starts from nothing there.
        let own = list(track, "clips"); // every one is audio, as `source` says
        let edge = |clip: &Value, key: &str| clip.get(key).is_none_or(zpkt_base::project::truthy);
        let ends: HashSet<String> =
            own.iter().filter(|clip| edge(clip, "edge_out")).map(|clip| six(number(clip, "end"))).collect();
        let starts: HashSet<String> = own.iter().map(|clip| six(number(clip, "start"))).collect();
        let lead = EDGE_FADE_S * self.tempo / 60.0; // a clip that touches the one before is heard 4 ms early
        let (mut clips, mut stamps) = (Vec::new(), Vec::new());
        for clip in own {
            let (begins, ends_at) = (number(clip, "start"), number(clip, "end"));
            let butt = edge(clip, "edge_in") && ends.contains(&six(begins));
            if ends_at <= self.start || begins - if butt { lead } else { 0.0 } >= self.end {
                continue;
            }
            let mut clip = clip.clone();
            clip["butt"] = butt.into();
            clip["met"] = starts.contains(&six(ends_at)).into();
            let file = text(&clip, "file");
            let held = std::fs::metadata(file).map_err(|why| Error(format!("{file}: {why}")))?;
            let since = held.modified()?.duration_since(UNIX_EPOCH).unwrap_or_default();
            let time = since.as_secs() as f64 + 1e-9 * f64::from(since.subsec_nanos());
            let mut stamp = vec![json!(clip), json!(time), json!(held.len())];
            if waited(&clip) {
                stamp.push("waits".into());
            }
            stamps.push(Value::from(stamp));
            clips.push(clip);
        }
        if clips.is_empty() {
            return Ok(None);
        }
        let more = json!({"clips": clips, "as_imported": !yes(track, "clips_edited")});
        Ok(Some(self.add(Kind::Clips, Vec::new(), track, more, Some(stamps.into()))))
    }

    /// How many samples later than the track's other inputs a return's sound enters the track that it plays into.
    fn late(&self, ret: &Value, into: &Value) -> i64 {
        returns::known(&self.project, ret, self.options.rate).unwrap_or_else(|| {
            self.log(&format!(
                "{} plays into {} at once here; in Live it is late by a delay that has not been measured (a render \
                 with Live measures it)",
                text(ret, "name"),
                text(into, "name")
            ));
            0
        })
    }

    /// The fingerprint of the track's signal after its chain, before its fader (none: the track is silent).
    pub fn pre(&mut self, track: &Value) -> Result<Option<String>> {
        let its = id(track);
        if let Some(known) = self.pre.get(&its) {
            return Ok(known.clone());
        }
        self.pre.insert(its, None); // a routing loop ends here
        let source = plan::source(track);
        let mut signal = self.input(track)?;
        let mut stages = plan::stages(track);
        if signal.is_none() && matches!(source, Source::None | Source::Clips) {
            stages.clear(); // nothing plays into it
        }
        // Stages in a row that Live gets, as one stage: one track of a patch set. A plug-in of ours behind a stage of
        // Live's goes to Live with it. So do devices of Live's in our own version right before one.
        let mut run: Option<(Stage, bool)> = None;
        let many = stages.len();
        for (n, stage) in stages.into_iter().enumerate() {
            let mut to_live =
                !stage.ours || run.is_some() || signal.as_deref().is_some_and(|signal| self.from_live(signal));
            if !to_live && n + 1 < many && !stage.devices.is_empty() {
                to_live =
                    stage.devices.iter().all(|index| device_at(track, *index).is_some_and(plan::arithmetic_device));
            }
            if self.options.merge && to_live {
                let (run, _) = run.get_or_insert_with(|| {
                    (Stage { ours: false, devices: Vec::new(), source: stage.source, keys: Vec::new() }, n == 0)
                });
                run.devices.extend(stage.devices);
                run.keys.extend(stage.keys);
                continue;
            }
            signal = Some(self.stage(track, &stage, signal, n == 0)?);
        }
        if let Some((run, first)) = run {
            signal = Some(self.stage(track, &run, signal, first)?);
        }
        self.pre.insert(its, signal.clone());
        Ok(signal)
    }

    /// Does any part of this signal come from a stage of Live's?
    pub fn from_live(&self, fp: &str) -> bool {
        let jobs = lock(&self.shared.jobs);
        let (mut seen, mut stack) = (HashSet::new(), vec![fp]);
        while let Some(fp) = stack.pop() {
            let Some(job) = jobs.get(fp).filter(|_| seen.insert(fp)) else { continue };
            if job.kind == Kind::Live {
                return true;
            }
            stack.extend(job.deps.iter().map(String::as_str));
        }
        false
    }

    /// The job for one stage of a track's chain, fed `signal`.
    fn stage(&mut self, track: &Value, stage: &Stage, signal: Option<String>, first: bool) -> Result<String> {
        let devices: Vec<Value> = stage.devices.iter().filter_map(|index| device_at(track, *index)).cloned().collect();
        let mut identity = Map::new();
        identity.insert("devices".into(), devices.iter().map(same).collect());
        let from_notes = plan::source(track) == Source::Midi && first;
        let mut deps: Vec<String> = signal.iter().cloned().collect();
        if stage.ours {
            let notes = if from_notes { expand_notes(list(track, "clips"), self.start, self.end) } else { Vec::new() };
            identity.insert("notes".into(), notes.clone().into());
            if devices.iter().any(|device| text(device, "kind") != "live") {
                identity.insert("host".into(), json!(HOST));
            }
            if devices.iter().any(|device| !get(device, "rack").is_null()) {
                identity.insert("rack".into(), json!([RACK, HOST])); // its pads' plug-ins are in the host too
            }
            // A keyed Compressor of ours, by its place in the stage: the sound of the track that keys it.
            let keyed = |device: &Value| yes(get(device, "native"), "keyed");
            let mut heard = Map::new();
            for (n, device) in devices.iter().enumerate().filter(|(_, device)| yes(device, "key") && keyed(device)) {
                heard.insert(n.to_string(), self.key(get(device, "key"))?.into());
            }
            if !heard.is_empty() {
                identity.insert("keys".into(), Value::Object(heard.clone()));
            }
            if devices.iter().any(|device| keyed(device) && yes(get(device, "native"), "key_cut")) {
                identity.insert("key_cut".into(), "key".into());
            }
            deps.extend(heard.values().filter_map(Value::as_str).filter(|fp| !fp.is_empty()).map(str::to_owned));
            // The chain itself, whatever it is fed: the plug-ins that are kept open are known by it.
            let mut chain = identity.clone();
            chain.shift_remove("notes");
            chain.shift_remove("keys");
            let mut places: Vec<&String> = heard.keys().collect();
            places.sort();
            let slot = fingerprint(&["slot".into(), self.base.clone(), json!([id(track), places]), chain.into()]);
            let more = json!({
                "devices": devices, "notes": notes, "input": signal, "keys": heard, "slot": slot,
            });
            return Ok(self.add(Kind::Ours, deps, track, more, Some(identity.into())));
        }
        let keys = self.keys(stage.keys.iter())?;
        let source = stage.source || from_notes;
        if source {
            if yes(track, "clips_edited") {
                return Err(Error(format!(
                    "{}: its clips were edited in the project, and they are played by Live (an instrument of Live's, \
                     or a clip only Live can play): the renderer cannot have them heard yet",
                    text(track, "name")
                )));
            }
            identity.insert("source".into(), same(track));
        }
        let fps: Vec<Value> = keys.iter().map(|key| get(key, "fp").clone()).collect();
        deps.extend(fps.iter().filter_map(Value::as_str).map(str::to_owned));
        identity.insert("keys".into(), fps.into());
        let more = json!({
            "devices": stage.devices, "source": source, "input": signal, "keys": keys, "take": 0, "ident": identity,
        });
        Ok(self.add(Kind::Live, deps, track, more, Some(identity.into())))
    }

    /// The fingerprint of what a sidechain listens to (none: silence, or a track that the set no longer has).
    fn key(&mut self, key: &Value) -> Result<Option<String>> {
        let project = self.project.clone();
        let Some(by) = get(key, "track").as_i64().and_then(|track| project.by_id(track)) else { return Ok(None) };
        if POST_MIXER_TAPS.contains(&text(key, "tap")) { self.post(by) } else { self.pre(by) }
    }

    /// What each sidechain of a stage of Live's listens to.
    fn keys<'a>(&mut self, keys: impl Iterator<Item = &'a Value>) -> Result<Vec<Value>> {
        keys.map(|key| Ok(json!({"track": get(key, "track"), "fp": self.key(key)?}))).collect()
    }

    /// The fingerprint of what the track sends on, after its fader and balance (none: silent).
    pub fn post(&mut self, track: &Value) -> Result<Option<String>> {
        let its = id(track);
        if let Some(known) = self.post.get(&its) {
            return Ok(known.clone());
        }
        self.post.insert(its, None);
        let signal = if yes(track, "on") && !plan::flagged(track, &MIXER_FLAGS).is_empty() {
            let whole = self.whole(track)?;
            self.refaded(track, whole)?
        } else {
            let signal = if plan::opened(track, false) { self.pre(track)? } else { None };
            self.faded(track, signal)
        };
        self.post.insert(its, signal.clone());
        Ok(signal)
    }

    /// `signal`, the end of the track's chain, behind the track's fader and balance.
    pub fn faded(&self, track: &Value, signal: Option<String>) -> Option<String> {
        let signal = signal?;
        let (volume, pan) = (get(track, "volume"), get(track, "pan"));
        if yes(track, "moves") {
            let more = json!({"volume": volume, "pan": pan, "moves": get(track, "moves")});
            return Some(self.add(Kind::Fader, vec![signal], track, more, None));
        }
        if volume.as_f64() != Some(1.0) || pan.as_f64() != Some(0.0) {
            return Some(self.add(Kind::Fader, vec![signal], track, json!({"volume": volume, "pan": pan}), None));
        }
        Some(signal)
    }

    /// A job that asks Live for the track as one stem, after its fader. Without Live its sound is in the cache, or the
    /// render says what is missing.
    fn whole(&mut self, track: &Value) -> Result<Option<String>> {
        let source = plan::source(track);
        let signal = if source == Source::None { self.input(track)? } else { None };
        if source == Source::None && signal.is_none() {
            return Ok(None); // a group or a return that nothing plays into
        }
        let active: Vec<&Value> = list(track, "devices").iter().filter(|device| plan::active(device)).collect();
        let project = self.project.clone();
        let mut keys = Vec::new();
        for key in active.iter().map(|device| get(device, "key")).filter(|key| zpkt_base::project::truthy(key)) {
            let by = get(key, "track").as_i64().and_then(|track| project.by_id(track));
            if by.is_none() {
                return Err(Error(format!("no track {} in the project", get(key, "track"))));
            }
            keys.push(json!({"track": get(key, "track"), "fp": self.key(key)?}));
        }
        let fps: Vec<Value> = keys.iter().map(|key| get(key, "fp").clone()).collect();
        let deps = signal.iter().cloned().chain(fps.iter().filter_map(Value::as_str).map(str::to_owned)).collect();
        let devices: Value = active.iter().map(|device| same(device)).collect();
        let identity = json!({"whole": same(track), "devices": devices, "input": signal, "keys": fps});
        let indices: Vec<&Value> = active.iter().map(|device| get(device, "index")).collect();
        let more = json!({
            "devices": indices, "source": source != Source::None, "input": signal, "keys": keys, "whole": true,
            "ident": identity,
        });
        Ok(Some(self.add(Kind::Live, deps, track, more, Some(identity))))
    }

    /// `whole`, a stem of Live's with the fader and balance that the set has, as it sounds with the project's.
    fn refaded(&self, track: &Value, whole: Option<String>) -> Result<Option<String>> {
        let Some(whole) = whole else { return Ok(None) };
        let was = (self.options.saved)(&self.project, track)?;
        let name = text(track, "name");
        let mut now = [number(track, "volume"), number(track, "pan")];
        let held = [number(&was, "volume"), number(&was, "pan")];
        for (n, control) in ["volume", "pan"].into_iter().enumerate() {
            if now[n] != held[n] && list(&was, "automated").iter().any(|name| name == control) {
                self.log(&format!("{name}: its {control} is automated in the set, so the edit of it is not heard"));
                now[n] = held[n];
            }
        }
        if now == held {
            return Ok(Some(whole));
        }
        if now[0] <= plan::MIN_GAIN {
            return Ok(None);
        }
        let sides = |[volume, pan]: [f64; 2]| {
            let (left, right) = pan_gains(pan);
            [volume * left, volume * right]
        };
        let (want, then) = (sides(now), sides(held));
        if want.iter().zip(&then).any(|(new, old)| *new > plan::MIN_GAIN && *old <= plan::MIN_GAIN) {
            self.log(&format!(
                "{name}: Live renders this track behind its fader, and the set has a side of it silent: raise it in \
                 Live, the edit here is not heard"
            ));
            return Ok(Some(whole));
        }
        let change = |n: usize| if then[n] > plan::MIN_GAIN { want[n] / then[n] } else { 0.0 };
        let more = json!({"left": change(0), "right": change(1)});
        Ok(Some(self.add(Kind::Refader, vec![whole], track, more, None)))
    }

    // ---- running it -------------------------------------------------------------------------------------------------

    /// The audio of `fp` over the range that was asked for (silence for none).
    pub fn heard(&self, fp: Option<&str>) -> Result<Sound> {
        match fp {
            None => Ok(silence(self.asked_frames)),
            Some(fp) => self.store().piece(fp, self.offset, self.offset + self.asked_frames),
        }
    }

    /// The jobs that are plain arithmetic: placing clips, summing, the fader, and Live's devices in the renderer's own
    /// version. The sound is `frames` long from beat `start`, and `load` answers that stretch of what it is made of.
    pub fn worked_out(
        &self,
        job: &Job,
        load: &dyn Fn(&str) -> Result<Arc<Sound>>,
        start: f64,
        frames: usize,
    ) -> Result<Arc<Sound>> {
        let rate = self.options.rate;
        let clock = Clock { rate: f64::from(rate), tempo: self.tempo, start_beat: start };
        let more = &job.more;
        let first = || job.deps.first().map_or_else(|| Ok(Arc::new(silence(frames))), |fp| load(fp));
        let out = match job.kind {
            Kind::Live => return Err(Error(format!("{}: Live has not made its sound", job.track_name))),
            Kind::Ours => {
                let mut sound = match job.input() {
                    Some(input) => load(input)?,
                    None => Arc::new(silence(frames)),
                };
                for (n, device) in list(more, "devices").iter().enumerate() {
                    let key = get(get(more, "keys"), &n.to_string()).as_str().map(load).transpose()?;
                    sound = Arc::new(run_device(&self.project, device, &sound, key.as_deref(), clock)?);
                }
                return Ok(sound);
            }
            Kind::Clips => placed(list(more, "clips"), start, frames, self.tempo, rate)?,
            Kind::Mix => {
                let mut out = silence(frames);
                for (dep, gain) in job.deps.iter().zip(list(more, "gains")) {
                    let (sound, gain) = (load(dep)?, gain.as_f64().unwrap_or_default() as f32);
                    for (out, side) in out.iter_mut().zip(sound.iter()) {
                        out.iter_mut().zip(side).for_each(|(out, sample)| *out += sample * gain);
                    }
                }
                out
            }
            Kind::Late => {
                let (held, sound) = (get(more, "samples").as_u64().unwrap_or_default() as usize, first()?);
                sound.each_ref().map(|side| {
                    let mut out = vec![0.0; held.min(frames)];
                    out.extend(&side[..frames - out.len()]);
                    out
                })
            }
            Kind::Fader if yes(more, "moves") => {
                let moves: MixerMoves = serde_json::from_value(get(more, "moves").clone())?;
                times(&*first()?, &mixer_gains(&moves, number(more, "volume"), number(more, "pan"), frames, clock))
            }
            Kind::Send => {
                let events: Vec<(f64, Value)> = serde_json::from_value(get(more, "moves").clone())?;
                let gains = glide(&events, frames, clock, Scale::Send, 0.0);
                times(&*first()?, &[gains.clone(), gains])
            }
            Kind::Fader => {
                let (left, right) = pan_gains(number(more, "pan"));
                let (volume, sound) = (number(more, "volume") as f32, first()?);
                let by = |side: &[f32], pan: f64| side.iter().map(|sample| sample * volume * pan as f32).collect();
                [by(&sound[0], left), by(&sound[1], right)]
            }
            Kind::Refader => {
                let sound = first()?;
                let by = |side: &[f32], gain: f64| side.iter().map(|sample| sample * gain as f32).collect();
                [by(&sound[0], number(more, "left")), by(&sound[1], number(more, "right"))]
            }
        };
        Ok(Arc::new(out))
    }

    /// The audio of `fp` is made.
    pub fn keep(&self, fp: &str, sound: Arc<Sound>) {
        let near = self.job(fp).is_some_and(|job| job.deps.iter().any(|dep| self.store().is_near(dep)));
        self.store().keep(fp, sound, near);
    }

    /// The audio of `fp` as a first listen gave it: close, and none of what it is made of is there.
    pub fn join(&self, fp: &str, sound: Arc<Sound>) {
        lock(&self.shared.joined).insert(fp.to_owned());
        self.store().keep(fp, sound, true);
    }

    /// Run the plug-in chains that a joined song went past. So the plug-ins that are kept open hold it, and what they
    /// make can be proved, chain by chain.
    pub fn catch_up(&mut self) -> std::result::Result<(), Stopped> {
        let mut joined: Vec<String> = lock(&self.shared.joined).iter().cloned().collect();
        joined.sort();
        let wanted = self.needed(&joined);
        let chains: Vec<String> = wanted.into_iter().filter(|fp| self.job(fp).is_some_and(|job| job.heavy())).collect();
        self.store().settle_all()?;
        for fp in joined.iter().filter(|fp| chains.contains(fp)) {
            // A track without a fader: its last chain makes this one itself.
            let _ = std::fs::remove_file(self.store().near_path(fp));
        }
        if !joined.is_empty() {
            let extra: Vec<String> = chains.into_iter().filter(|fp| !self.store().have(fp)).collect();
            self.run(&[], false, &extra)?;
        }
        Ok(())
    }

    /// The fingerprints of every job that the targets depend on, inputs before what uses them.
    pub fn needed(&self, targets: &[String]) -> Vec<String> {
        fn walk(jobs: &Jobs, fp: &str, seen: &mut HashSet<String>, order: &mut Vec<String>) {
            if !seen.insert(fp.to_owned()) {
                return;
            }
            for dep in jobs.get(fp).map(|job| job.deps.as_slice()).unwrap_or_default() {
                walk(jobs, dep, seen, order);
            }
            order.push(fp.to_owned());
        }
        let jobs = lock(&self.shared.jobs);
        let (mut order, mut seen) = (Vec::new(), HashSet::new());
        targets.iter().for_each(|fp| walk(&jobs, fp, &mut seen, &mut order));
        order
    }

    /// The job as `host.run_chain` takes it.
    pub fn asks(&self, job: &Job) -> Value {
        let store = self.store();
        let path = |fp: &str| store.path(fp).to_string_lossy().into_owned();
        let keys: Map<String, Value> = get(&job.more, "keys")
            .as_object()
            .into_iter()
            .flatten()
            .filter_map(|(place, fp)| Some((place.clone(), path(fp.as_str()?).into())))
            .collect();
        json!({
            "before": [],
            "steady": null,
            "rate": self.options.rate,
            "frames": self.frames,
            "tempo": self.tempo,
            "start_beat": self.start,
            "input": job.input().map(path),
            "keys": keys,
            "notes": get(&job.more, "notes"),
            "devices": get(&job.more, "devices"),
            "blobs": self.project.dir.join("blobs").to_string_lossy(),
            "output": store.to(&job.fp).to_string_lossy(),
        })
    }

    fn hire(&self) -> Result<Arc<dyn Crew>> {
        let cores = std::thread::available_parallelism().map_or(4, usize::from);
        let size = if self.options.workers > 0 { self.options.workers } else { cores.saturating_sub(2).max(2) };
        let crew = (self.options.hire)(size, self.options.quick)?;
        crew.know(&lock(&self.shared.jobs), self.frames);
        *lock(&self.shared.crew) = Some(crew.clone());
        Ok(crew)
    }

    /// Render the named tracks (after the fader, or `pre` before it) and answer their files. `extra` names more jobs to
    /// finish in the same run (their audio stays in the cache).
    pub fn run(&mut self, targets: &[&str], pre: bool, extra: &[String]) -> std::result::Result<Done, Stopped> {
        let began = Instant::now();
        let project = self.project.clone();
        let mut wanted: Vec<(String, Option<String>)> = Vec::new();
        for name in targets {
            let track = project.track(name)?;
            let made = if pre { self.pre(track)? } else { self.post(track)? };
            wanted.push((text(track, "name").to_owned(), made));
        }
        let goals: Vec<String> = wanted.iter().filter_map(|(_, fp)| fp.clone()).chain(extra.iter().cloned()).collect();
        let order = self.needed(&goals);
        let store = self.store().clone();
        // What a quick render joined, to be told how far off it was once it is made anew.
        let joins: Vec<(Arc<Job>, Sound)> = if self.options.quick {
            Vec::new()
        } else {
            let jobs = goals.iter().filter_map(|fp| self.job(fp)).filter(|job| job.kind != Kind::Ours);
            jobs.filter_map(|job| Some((job.clone(), was_near(&store, &job.fp)?))).collect()
        };
        let mut todo: Vec<Arc<Job>> = self.missing(&goals, &order);
        let mut tally = Tally { jobs: order.len(), cached: order.len() - todo.len(), ..Tally::default() };
        let lives: Vec<&Job> = todo.iter().filter(|job| job.kind == Kind::Live).map(AsRef::as_ref).collect();
        if !lives.is_empty() {
            return Err(Stopped::NeedsLive(lacks::missing(&project, lives))); // before anything is rendered
        }
        self.log(&format!("{} jobs, {} already in the cache", tally.jobs, tally.cached));
        let crew = if todo.iter().any(|job| job.heavy()) { Some(self.hire()?) } else { None };
        if let Some(crew) = &crew {
            // Every plug-in chain that this run will make opens its plug-ins while the chains before it run.
            for job in todo.iter().filter(|job| job.heavy()) {
                crew.expect(&job.fp, list(&job.more, "devices"), &project.dir.join("blobs"), self.options.rate)?;
            }
        }
        let made = self.make(&mut todo, crew.as_ref(), &mut tally);
        if let Some(crew) = crew {
            crew.close();
            *lock(&self.shared.crew) = None;
        }
        store.release();
        made?;
        for (job, was) in &joins {
            self.prove(job, was)?;
        }
        let writing = Instant::now();
        let mut files = Vec::new();
        for (name, fp) in &wanted {
            files.push((name.clone(), self.write(name, fp.as_deref())?));
        }
        if lock(&self.shared.joined).is_empty() {
            store.settle_all()?; // else whoever proves it waits for the cache, and who asked need not
        }
        let tenth = |seconds: f64| (seconds * 10.0).round_ties_even() / 10.0;
        Ok(Done {
            files,
            fingerprints: wanted,
            counts: json!({
                "jobs": tally.jobs, "cached": tally.cached, "ours": tally.ours, "live": 0, "light": tally.light,
                "waves": 0, "ranged": 0,
            }),
            record: tally.record,
            spent: json!({
                "ours": tenth(tally.seconds), "live": 0.0, "back": 0.0, "files": tenth(writing.elapsed().as_secs_f64()),
            }),
            seconds: (began.elapsed().as_secs_f64() * 100.0).round_ties_even() / 100.0,
            exact: !goals.iter().any(|fp| store.is_near(fp)),
        })
    }

    /// Is there a stage that only Live can make, and that is not in the cache, on the way to these goals?
    pub fn for_live(&self, goals: &[String]) -> bool {
        self.missing(goals, &self.needed(goals)).iter().any(|job| job.kind == Kind::Live)
    }

    /// What still has to be made: a goal that is not there, and what a job that has to be made needs.
    fn missing(&self, goals: &[String], order: &[String]) -> Vec<Arc<Job>> {
        let (mut must, mut stack) = (HashSet::new(), goals.to_vec());
        while let Some(fp) = stack.pop() {
            if !must.contains(&fp) && !self.store().have(&fp) {
                stack.extend(self.job(&fp).map(|job| job.deps.clone()).unwrap_or_default());
                must.insert(fp);
            }
        }
        order.iter().filter(|fp| must.contains(*fp)).filter_map(|fp| self.job(fp)).collect()
    }

    /// Make these, each as soon as what it needs is there.
    fn make(&self, todo: &mut Vec<Arc<Job>>, crew: Option<&Arc<dyn Crew>>, tally: &mut Tally) -> Result<()> {
        type Answer = (Arc<Job>, f64, Result<Option<Value>>);
        let store = self.store();
        let cores = std::thread::available_parallelism().map_or(4, usize::from);
        let began = Instant::now();
        let mut waits: HashSet<String> = todo.iter().map(|job| job.fp.clone()).collect();
        let mut was: BTreeMap<String, Sound> = BTreeMap::new();
        let done = std::thread::scope(|threads| {
            let (tell, told) = channel::<Answer>();
            let (mut working, mut away) = (0, 0);
            let mut go = || loop {
                if self.shared.halted.load(Ordering::SeqCst) {
                    return Err(Error::from("the render was told to stop"));
                }
                let mut at = 0;
                while at < todo.len() {
                    let ready = todo[at].deps.iter().all(|dep| !waits.contains(dep));
                    if !ready || (!todo[at].heavy() && working >= cores) {
                        at += 1;
                        continue;
                    }
                    let (job, tell) = (todo.remove(at), tell.clone());
                    if job.heavy() {
                        let crew = crew.ok_or("nobody here can run a plug-in")?;
                        store.settle(job.deps.iter().map(String::as_str))?; // a host reads files
                        if let Some(sound) = was_near(store, &job.fp) {
                            was.insert(job.fp.clone(), sound);
                        }
                        if self.options.quick {
                            store.mark_near(&job.fp, true); // until it is known how it was made
                        }
                        let answer = crew.run(&job.fp, &self.asks(&job))?;
                        away += 1;
                        threads.spawn(move || {
                            let found = answer.recv().unwrap_or_else(|_| Err("a plug-in chain's worker died".into()));
                            let _ = tell.send((job, 0.0, found.map(Some)));
                        });
                    } else {
                        working += 1;
                        threads.spawn(move || {
                            let began = Instant::now();
                            let made = self.worked_out(&job, &|fp| store.load(fp), self.start, self.frames);
                            let made = made.map(|sound| {
                                self.keep(&job.fp, sound);
                                None
                            });
                            let _ = tell.send((job, began.elapsed().as_secs_f64(), made));
                        });
                    }
                }
                if working + away == 0 {
                    return if todo.is_empty() {
                        Ok(())
                    } else {
                        Err(Error::from("the render cannot go on: jobs wait on inputs that never arrive"))
                    };
                }
                let Ok((job, seconds, answer)) = told.recv() else { return Ok(()) };
                match answer? {
                    None => {
                        working -= 1;
                        self.said_light(&job, seconds, tally);
                    }
                    Some(answer) => {
                        away -= 1;
                        self.said_heavy(&job, answer, was.remove(&job.fp).as_ref(), tally)?;
                    }
                }
                waits.remove(&job.fp);
            };
            let done = go();
            if done.is_err()
                && let Some(crew) = crew
            {
                crew.stop(); // now: the threads that wait for the other chains end before this scope does
            }
            done
        });
        tally.seconds += began.elapsed().as_secs_f64();
        done
    }

    fn said_light(&self, job: &Job, seconds: f64, tally: &mut Tally) {
        if job.kind != Kind::Ours {
            tally.light += 1;
            return;
        }
        tally.ours += 1; // a stage of Live's devices in the renderer's own version
        let names: Vec<&str> = list(&job.more, "devices").iter().map(|device| text(device, "tag")).collect();
        self.log(&format!("ours  {}: {} (native), {seconds:.2} s", job.track_name, names.join(", ")));
    }

    fn said_heavy(&self, job: &Job, answer: Value, was: Option<&Sound>, tally: &mut Tally) -> Result<()> {
        let store = self.store();
        tally.ours += 1;
        let ran = list(&answer, "devices");
        let kept = kept_open(ran, self.options.rate);
        if self.options.quick && kept.is_empty() && !job.deps.iter().any(|dep| store.is_near(dep)) {
            let near = store.near_path(&job.fp);
            store.mark_near(&job.fp, false);
            std::fs::rename(near, store.to(&job.fp))?;
        }
        if let Some(was) = was.filter(|_| !self.options.quick) {
            self.prove(job, was)?;
        }
        let seconds = |of: &Value| number(of, "seconds");
        let slow = ran.iter().rev().max_by(|a, b| seconds(a).total_cmp(&seconds(b)));
        self.log(&format!(
            "ours  {}: {} devices, {} s (its plug-ins were opened in {} s beforehand; the slowest, {}, ran {} s){kept}",
            job.track_name,
            list(&job.more, "devices").len(),
            seconds(&answer),
            zpkt_base::json::repr(number(&answer, "opening")),
            slow.map_or("", |slow| text(slow, "name")),
            slow.map_or(0.0, seconds),
        ));
        let mut row = Map::from_iter([("track".to_owned(), job.track_name.clone().into())]);
        row.extend(answer.as_object().cloned().unwrap_or_default());
        row.insert("output".into(), job.fp.clone().into());
        tally.record.push(row.into());
        Ok(())
    }

    /// This has been made anew: how far off is what a quick render had made (`was`)?
    fn prove(&self, job: &Job, was: &Sound) -> Result<()> {
        let now = self.store().load(&job.fp)?;
        let _ = std::fs::remove_file(self.store().near_path(&job.fp));
        if was[0].len() != now[0].len() {
            return Ok(());
        }
        let mut row = Map::from_iter([
            ("track".to_owned(), job.track_name.clone().into()),
            ("fp".to_owned(), job.fp.clone().into()),
            ("devices".to_owned(), if job.kind == Kind::Ours { get(&job.more, "devices").clone() } else { json!([]) }),
        ]);
        row.extend(compared(&now, was, self.options.rate));
        lock(&self.shared.proven).push(row.into());
        Ok(())
    }

    /// The audio of `fp` as a file in the project's renders folder, or in the one that was asked for.
    pub fn write(&self, name: &str, fp: Option<&str>) -> Result<PathBuf> {
        let folder = self.options.into.clone().unwrap_or_else(|| self.project.dir.join("renders"));
        std::fs::create_dir_all(&folder)?;
        let sound = self.heard(fp)?;
        if sound.iter().flatten().any(|sample| !sample.is_finite()) {
            return Err(Error(format!(
                "{name} has NaN or infinite samples: a stage upstream blew up; render it --fresh"
            )));
        }
        let stem = format!("{}_{}-{}", safe(name), short(self.asked_start), short(self.asked_end));
        let file = folder.join(format!("{stem}_{}.wav", &fp.unwrap_or("silent")[..fp.map_or(6, |fp| fp.len().min(8))]));
        let own = self.options.into.is_none(); // else it is read once, and gone
        let what = if own { folder.join(stem).to_string_lossy().into_owned() } else { String::new() };
        wav::write(&file, &Arc::new(sound), self.options.rate, &what, self.near.as_deref().filter(|_| own))?;
        Ok(file)
    }

    /// A few bars that are there before the song, as a file. The next such takes its place, unless each has a `mark` of
    /// its own.
    pub fn write_first(&self, name: &str, mut sound: Sound, mark: &str) -> Result<PathBuf> {
        let mark = if mark.is_empty() { String::new() } else { format!("_{}", &mark[..mark.len().min(8)]) };
        let mut file = self.project.dir.join("renders").join(format!("{}_first{mark}.wav", safe(name)));
        let folder = self.project.dir.join("renders");
        std::fs::create_dir_all(&folder)?;
        if let Some(near) = self.near.as_ref().filter(|near| mark.is_empty() && wav::nearer(near, &folder)) {
            // Nobody keeps it, so it need not go to a slow disk. One from another time is not left there to be taken
            // for it.
            let first = near.join("first").join(file.file_name().unwrap_or_default());
            let old = std::mem::replace(&mut file, first);
            std::fs::create_dir_all(near.join("first"))?;
            wav::put_off(move || drop(std::fs::remove_file(old)));
        }
        let frames = sound[0].len();
        let fade = fade_curve(frames.min((0.02 * f64::from(self.options.rate)) as usize)); // it ends mid-song
        for side in &mut sound {
            side[frames - fade.len()..].iter_mut().zip(&fade).for_each(|(sample, fade)| *sample *= 1.0 - fade);
        }
        wav::write(&file, &Arc::new(sound), self.options.rate, "", None)?;
        Ok(file)
    }

    /// Take this render's audio out of the cache again: for a run that was told to use none of it.
    pub fn discard(&self) -> Result<()> {
        let fps = lock(&self.shared.jobs).keys().cloned().collect();
        self.store().discard(&fps)
    }
}

#[derive(Default)]
struct Tally {
    jobs: usize,
    cached: usize,
    ours: usize,
    light: usize,
    seconds: f64,
    record: Vec<Value>,
}

fn device_at(track: &Value, index: i64) -> Option<&Value> {
    list(track, "devices").iter().find(|device| get(device, "index").as_i64() == Some(index))
}

fn was_near(store: &Store, fp: &str) -> Option<Sound> {
    let near = store.near_path(fp);
    near.exists().then(|| crate::store::read(&near, 0, store.frames).ok()).flatten()
}

fn times(sound: &Sound, gains: &[Vec<f64>; 2]) -> Sound {
    let by = |n: usize| sound[n].iter().zip(&gains[n]).map(|(sample, gain)| sample * *gain as f32).collect();
    [by(0), by(1)]
}

/// A device of Live's in the renderer's own version, over this sound (`native.run_device`).
pub fn run_device(
    project: &Project,
    device: &Value,
    sound: &Sound,
    key: Option<&Sound>,
    clock: Clock,
) -> Result<Sound> {
    let wide = |sound: &Sound| sound.each_ref().map(|side| side.iter().map(|sample| f64::from(*sample)).collect());
    let xml = if yes(device, "moves") {
        Some(String::from_utf8_lossy(&project.blob(text(device, "xml"))?).into_owned())
    } else {
        None
    };
    let run: zpkt_dsp::device::Device = serde_json::from_value(device.clone())?;
    let made = run.run(xml.as_deref(), wide(sound), key.map(wide), clock);
    let made = made.map_err(|why| Error(format!("{}: {why}", text(device, "name"))))?;
    if zpkt_dsp::near::stopped() {
        return Err("stopped".into());
    }
    Ok(made.map(|side| side.into_iter().map(|sample| sample as f32).collect()))
}

/// What plug-ins that were kept open had to render of the song, for the log.
pub fn kept_open(ran: &[Value], rate: u32) -> String {
    fn each<'a>(rows: &'a [Value], out: &mut Vec<&'a Value>) {
        for row in rows {
            out.push(row);
            each(list(row, "inside"), out);
        }
    }
    let mut rows = Vec::new();
    each(ran, &mut rows);
    let parts: Vec<String> = rows
        .into_iter()
        .filter(|row| yes(row, "kept"))
        .map(|row| {
            let did = get(row, "kept");
            let mut said = format!(
                "{} {:.0} s of song in {:.2} s",
                text(row, "name"),
                (number(did, "to") - number(did, "from") - number(did, "rested")) / f64::from(rate),
                number(did, "seconds")
            );
            if number(did, "stretches") > 1.0 {
                said += &format!(", {} stretches", get(did, "stretches"));
            }
            if yes(did, "forks") {
                said += &format!(" ({})", text(did, "forks"));
            }
            if let Some(seam) = get(did, "seam_db").as_f64().filter(|seam| *seam > -400.0) {
                said += &format!(", joined at {seam:.0} dB");
            }
            said
        })
        .collect();
    if parts.is_empty() { String::new() } else { format!("; kept open, rendered: {}", parts.join("; ")) }
}

const SEAM_S: f64 = 0.5; // two takes are compared in pieces of this length
const HEARD: f64 = 1e-5; // -100 dB: below it a place is silent and proves nothing

/// How far two takes of one place are from each other, against the first's level. None: both are silent.
pub fn apart_db(one: &Sound, other: &Sound, begin: usize, end: usize) -> Option<f64> {
    let count = ((end - begin) * 2).max(1) as f64;
    let (mut level, mut left) = (0.0, 0.0);
    for (one, other) in one.iter().zip(other) {
        for (one, other) in one[begin..end].iter().zip(&other[begin..end]) {
            level += f64::from(*one) * f64::from(*one);
            left += f64::from(one - other).powi(2);
        }
    }
    let (level, left) = ((level / count).sqrt(), (left / count).sqrt());
    if level <= HEARD {
        return if left <= HEARD { None } else { Some(0.0) };
    }
    Some(20.0 * (left.max(1e-15) / level).log10())
}

/// How far `other` is from `right` as a whole (`apart_db`), and where it is furthest (`worst_s`, `worst_db`).
pub fn compared(right: &Sound, other: &Sound, rate: u32) -> Map<String, Value> {
    let size = (SEAM_S * f64::from(rate)) as usize;
    let frames = right[0].len();
    let off = |begin: usize| -> f64 {
        let end = (begin + size).min(frames);
        let sides = right.iter().zip(other);
        sides.flat_map(|(a, b)| a[begin..end].iter().zip(&b[begin..end])).map(|(a, b)| f64::from(a - b).powi(2)).sum()
    };
    let mut worst = (0, f64::NEG_INFINITY);
    for begin in (0..frames).step_by(size) {
        let off = off(begin);
        if off > worst.1 {
            worst = (begin, off);
        }
    }
    let tenth = |value: f64| (value * 10.0).round_ties_even() / 10.0;
    let there = apart_db(right, other, worst.0, (worst.0 + size).min(frames)).map(tenth);
    let found = json!({
        "apart_db": apart_db(right, other, 0, frames).map(tenth),
        "worst_s": tenth(worst.0 as f64 / f64::from(rate)),
        "worst_db": there,
    });
    found.as_object().cloned().unwrap_or_default()
}

/// Frames of a sound that is in memory.
pub fn part(sound: &Sound, begin: usize, end: usize) -> Sound {
    cut(sound, begin, end)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::pool::{Enough, Scratch};
    use std::time::Duration;

    /// One chain fails soon. The others go on for `LONG`, unless they are stopped.
    struct Busy(Arc<Enough>);
    const LONG: Duration = Duration::from_secs(5);

    impl Crew for Busy {
        fn expect(&self, _name: &str, _devices: &[Value], _blobs: &Path, _rate: u32) -> Result<()> {
            Ok(())
        }

        fn run(&self, name: &str, _job: &Value) -> Result<Receiver<Result<Value>>> {
            let (tell, answer) = channel();
            let (enough, fails) = (self.0.clone(), name == "fails");
            std::thread::spawn(move || {
                enough.wait(if fails { Duration::from_millis(20) } else { LONG });
                let _ = tell.send(Err(if fails { "a plug-in failed" } else { "stopped" }.into()));
            });
            Ok(answer)
        }

        fn stop(&self) {
            self.0.say();
        }
    }

    #[test]
    fn where_one_chain_fails_nobody_waits_for_the_others() {
        let folder = Scratch::new("fails").unwrap();
        let home = folder.0.to_string_lossy().into_owned();
        std::fs::write(folder.0.join("project.json"), r#"{"name": "a", "tempo": 120.0, "tracks": []}"#).unwrap();
        let rig = Rig::load(&|name| match name {
            "ZPKT_RIG_CONFIG" => Some(format!("{home}/none")),
            "ZPKT_DATA_DIR" | "HOME" => Some(home.clone()),
            _ => None,
        })
        .unwrap();
        let project = Project::load(&home).unwrap();
        let render = Render::new(project, &rig, 0.0, Some(4.0), Options::default()).unwrap();
        let job = |fp: &str| {
            let more = json!({"devices": [{"kind": "vst3", "name": "a"}]});
            let (fp, track_name) = (fp.to_owned(), "a".to_owned());
            Arc::new(Job { fp, kind: Kind::Ours, deps: Vec::new(), track: 1, track_name, more })
        };
        let crew: Arc<dyn Crew> = Arc::new(Busy(Arc::default()));
        let began = Instant::now();
        let mut todo = vec![job("goes on"), job("fails"), job("goes on too")];
        let made = render.make(&mut todo, Some(&crew), &mut Tally::default());
        assert_eq!(made.unwrap_err().0, "a plug-in failed");
        assert!(began.elapsed() < LONG / 2, "{:?}", began.elapsed());
    }
}
