//! When there is no internet: `zpkt daw chat` with a small model on this machine (`crate::chat`).
//!
//! **It is off until `daw_chat_offline` in `rig.toml` names a model's file.** Then it is asked only when openrouter.ai can't be
//! reached. A host that is busy, a key that isn't taken or an account without money is no such case, and is said as it is.
//!
//! **It takes only simple messages.** The model can't tell which those are, so `why_not` looks at the words. The answer is held
//! against the message by the checks of `zpkt_words::say_several`. If they refuse any edit, none is made: half a message is
//! worse than none here.
//!
//! **The model is open only while it is needed** (`Server`): it starts with the first message that it may take, on a port of its
//! own, and ends after `IDLE`, or when OpenRouter answers again. One that a person asked by its button stays until `IDLE`.

use std::net::TcpListener;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};

use serde_json::Value;
use zpkt_host::memory;
use zpkt_words::message::Message;
use zpkt_words::orders::Edit;
use zpkt_words::say::Ask;
use zpkt_words::say_several::{self, Song};
use zpkt_words::{Project, Row, model, net, rx};

use crate::{Wrong, checks};

/// Tracks that a message may name.
const MOST: usize = 4;
const IDLE: Duration = Duration::from_secs(600);
/// It reads its file from the disk.
const READY: Duration = Duration::from_secs(60);
/// 9 of 10 answers took 1 to 1.5 s.
const ANSWER_S: f64 = 5.0;
/// Bytes that have to be free before it starts: open plug-ins hold several GB.
const UNUSED: u64 = 3 << 30;

/// Why the small model may not take this message, or "". It goes by words and names alone.
pub fn why_not(song: &Song, text: &str) -> &'static str {
    let message = Message::new(song, text);
    if text.contains('?') {
        return "this is a question";
    }
    let bare = checks::without_names(song, text, true); // words inside a track's name don't count
    if song.sections.is_empty() && checks::section().has(&bare) {
        return "this names a part of the song, and not its bars";
    }
    let all_of_it = rx!(r"(?i)\b(?:all|every) (?:the )?(?:way|song)\b").sub(&bare, |_| String::new());
    let compare = rx!(
        r"(?i)\b(?:every(?:thing|where)?|all|any|each|whatever|wherever|what|which|only|except|but not|other|others|swap|same|as|than|half ?way|between|loud(?:er|est)|quiet(?:est)|panned|rest|both|time|further|opposite|instead|right after|leave|alone)\b"
    );
    if compare.has(&all_of_it) {
        return "this compares or gathers tracks";
    }
    if rx!(r"(?i)\b(?:no|wait|hold on|actually|i mean|sorry|scrap that)\b[ ,.]").has(&bare) {
        return "this takes something back";
    }
    let knob_or_fade = rx!(
        r"(?i)\b(?:fade[sd]?|fading|swell|sweep|cutoff|resonance|drive|feedback|depth|rate|width|filter|chorus amount|dips?)\b"
    );
    if knob_or_fade.has(&bare) {
        return "this is about a knob or a fade";
    }
    if rx!(r"(?i)\b(?:copy|repeat|move|shift|shove|paste)\b").has(&bare) {
        return "this copies or moves something";
    }
    if message.hits.is_empty() {
        return "this names no track";
    }
    if message.hits.iter().any(|hit| hit.names.len() != 1) {
        return "this has a name that fits several tracks";
    }
    if message.hits.len() > MOST {
        return "this names many tracks";
    }
    let split = rx!(r"[.;!?]\s+|,\s+(?:and\s+|then\s+)?|\s+and\s+(?:then\s+)?|\s+then\s+");
    let more = rx!(r"(?i)\b(?:more|less|a bit|a little|a touch|some|too much|louder|quieter|softer)\b");
    let number = rx!(
        r"(?i)\d|\b(?:one|two|three|four|five|six|seven|eight|nine|ten|twelve|fifteen|twenty|thirty|forty|fifty|half)\b"
    );
    let off = rx!(r"(?i)\b(?:mute[sd]?|unmute|out|off|lose|kill|drop|gone|solo|silent|no)\b");
    let open = split.split(&message.text).into_iter().any(|part| more.has(part) && !number.has(part));
    if open || !(number.has(text) || off.has(text)) {
        return "this doesn't say by how much";
    }
    ""
}

/// `llama-server` with the model, started when it is needed.
pub struct Server {
    pub model: PathBuf,
    runner: String,
    ran: Mutex<Option<Ran>>,
    /// A person asked it, and not the chat in place of another one.
    picked: AtomicBool,
}

struct Ran {
    it: Child,
    url: String,
    /// When it was asked last.
    last: Instant,
}

/// Those that run, for the end of this program.
static RUNS: Mutex<Vec<u32>> = Mutex::new(Vec::new());

/// This program ends, so its servers do.
pub fn end_all() {
    for id in RUNS.lock().unwrap_or_else(PoisonError::into_inner).drain(..) {
        // SAFETY: a signal to a child of this process that was not waited for yet.
        unsafe { libc::kill(id as i32, libc::SIGTERM) };
    }
}

impl Drop for Ran {
    fn drop(&mut self) {
        let mut runs = RUNS.lock().unwrap_or_else(PoisonError::into_inner);
        runs.retain(|id| *id != self.it.id());
        drop(runs);
        // SAFETY: a signal to a child of this process that was not waited for yet.
        unsafe { libc::kill(self.it.id() as i32, libc::SIGTERM) };
        let until = Instant::now() + Duration::from_secs(5);
        while Instant::now() < until && matches!(self.it.try_wait(), Ok(None)) {
            std::thread::sleep(Duration::from_millis(20));
        }
        let _ = self.it.kill();
        let _ = self.it.wait();
    }
}

fn on_the_path(name: &str) -> Option<PathBuf> {
    if name.contains('/') {
        return Some(PathBuf::from(name)).filter(|file| file.is_file());
    }
    let path = std::env::var_os("PATH")?;
    std::env::split_paths(&path).map(|folder| folder.join(name)).find(|file| file.is_file())
}

/// If `daw_chat_offline` is configured as an already-running `llama-server` URL
/// (`http://127.0.0.1:8081`), return the normalized base URL without spawning a child process.
pub fn external_url(path: &Path) -> Option<String> {
    let raw = path.to_str()?.trim();
    if raw.starts_with("http://") || raw.starts_with("https://") {
        Some(raw.trim_end_matches('/').to_owned())
    } else {
        None
    }
}

impl Server {
    /// `runner`: the rig's program of llama.cpp. Its server stands beside it.
    pub fn new(model: PathBuf, runner: String) -> Server {
        Server { model, runner, ran: Mutex::default(), picked: AtomicBool::new(false) }
    }

    /// Short display label for the local model (works for both file paths and always-on URLs).
    pub fn label(&self) -> String {
        if let Some(url) = external_url(&self.model) {
            let props = net::ask(&format!("{url}/props"), None, Duration::from_secs(1)).ok();
            if let Some(name) = props
                .and_then(|body| serde_json::from_slice::<Value>(&body).ok())
                .and_then(|v| v.get("model_path").and_then(Value::as_str).map(PathBuf::from))
                .and_then(|p| p.file_stem().map(|s| s.to_string_lossy().into_owned()))
                .filter(|s| !s.is_empty())
            {
                return name;
            }
            return "lfm3".into();
        }
        self.model.file_stem().unwrap_or_default().to_string_lossy().into_owned()
    }

    fn ran(&self) -> MutexGuard<'_, Option<Ran>> {
        self.ran.lock().unwrap_or_else(PoisonError::into_inner)
    }

    pub fn open(&self) -> bool {
        external_url(&self.model).is_some()
            || self.ran().as_mut().is_some_and(|ran| matches!(ran.it.try_wait(), Ok(None)))
    }

    /// Where it answers. For an always-on URL (`http://...`) it returns immediately; otherwise starts `llama-server`.
    fn url(self: &Arc<Server>) -> Result<String, Wrong> {
        if let Some(url) = external_url(&self.model) {
            return Ok(url);
        }
        let mut held = self.ran();
        if let Some(ran) = held.as_mut()
            && matches!(ran.it.try_wait(), Ok(None))
        {
            ran.last = Instant::now();
            return Ok(ran.url.clone());
        }
        let ran = self.start()?;
        let url = ran.url.clone();
        *held = Some(ran);
        let own = Arc::downgrade(self);
        std::thread::spawn(move || {
            loop {
                std::thread::sleep(Duration::from_secs(5));
                let Some(own) = own.upgrade() else { return };
                let mut held = own.ran();
                match held.as_ref() {
                    Some(ran) if ran.last.elapsed() < IDLE => {}
                    _ => {
                        own.picked.store(false, Ordering::Relaxed);
                        return drop(held.take());
                    }
                }
            }
        });
        Ok(url)
    }

    fn start(&self) -> Result<Ran, Wrong> {
        let beside = || on_the_path(&self.runner).map(|file| file.with_file_name("llama-server"));
        let program = on_the_path("llama-server").or_else(|| beside().filter(|file| file.is_file()));
        let program = program.ok_or_else(|| Wrong::new("llama-server is not there: it comes with llama.cpp"))?;
        if !self.model.is_file() {
            let why = format!("no model at {}: daw_chat_offline in rig.toml names it", self.model.display());
            return Err(Wrong::new(why));
        }
        if let Some(free) = Some(memory::unused(Duration::ZERO)).filter(|free| *free < UNUSED) {
            let free = free as f64 / (1u64 << 30) as f64;
            return Err(Wrong::new(format!("only {free:.1} GB of memory are free, and the small model waits for 3")));
        }
        let port = TcpListener::bind("127.0.0.1:0").and_then(|one| Ok(one.local_addr()?.port()));
        let port = port.map_err(|why| Wrong::new(why.to_string()))?.to_string();
        let it = Command::new(program)
            .arg("-m")
            .arg(&self.model)
            .args(["--host", "127.0.0.1", "--port", &port, "-c", "8192", "-np", "1", "--jinja"])
            .stdin(Stdio::null())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()
            .map_err(|why| Wrong::new(why.to_string()))?;
        RUNS.lock().unwrap_or_else(PoisonError::into_inner).push(it.id());
        let mut ran = Ran { it, url: format!("http://127.0.0.1:{port}"), last: Instant::now() };
        let until = Instant::now() + READY;
        while Instant::now() < until {
            if !matches!(ran.it.try_wait(), Ok(None)) {
                let name = self.model.file_name().unwrap_or_default().to_string_lossy().into_owned();
                return Err(Wrong::new(format!("llama-server can't open {name}")));
            }
            let health = net::ask(&format!("{}/health", ran.url), None, Duration::from_secs(2));
            let health = health.ok().and_then(|held| serde_json::from_slice::<Value>(&held).ok());
            if health.is_some_and(|health| health["status"] == "ok") {
                return Ok(ran);
            }
            std::thread::sleep(Duration::from_millis(50));
        }
        Err(Wrong::new(format!("the small model was not ready after {} s", READY.as_secs())))
    }

    /// The person asks it by its button, so an answer of another model doesn't close it: that took its own answer away.
    pub fn pick(&self) {
        self.picked.store(true, Ordering::Relaxed);
    }

    /// The internet is back, so it isn't needed in place of another model any more.
    pub fn close(&self) {
        let mut held = self.ran();
        if !self.picked.load(Ordering::Relaxed) {
            drop(held.take());
        }
    }
}

/// The edits of a simple message, and the parts that the model left open. It says so when it isn't sure.
pub fn edits(
    project: &Project,
    song: &Song,
    text: &str,
    server: &Arc<Server>,
) -> Result<(Vec<Edit>, Vec<String>), Wrong> {
    let asks = model::served(&server.url()?, ANSWER_S);
    let asks = |ask: &Ask, form: &Value| asks(ask, form);
    let got = say_several::understood_as(project, song, text, &asks)?;
    let made: Vec<Edit> = got.made.iter().filter(|one| one.why.is_empty()).map(|one| one.edit.clone()).collect();
    let refused = made.len() < got.made.len();
    let both: Vec<(Edit, Edit)> = made.iter().map(|edit| (edit.clone(), edit.clone())).collect();
    if refused || made.is_empty() || !checks::doubts(song, text, &both, &[], &Default::default(), false).is_empty() {
        return Err(Wrong::new("I'm not sure that I read this right"));
    }
    Ok((made, got.open))
}

/// Pure pre-check for the multi-model cascade (`daw_chat_passes_on`): catches ordinal/contextual
/// references and bulk group gathers that LFM3 (single-turn, no group selector) reliably misreads.
pub fn needs_context_or_group(song: &Song, text: &str) -> bool {
    let bare = checks::without_names(song, text, true);
    // Strip bar ranges like "first 8 bars" or "last 4 bars" before checking ordinal references.
    let no_bar_ord = rx!(r"(?i)\b(?:first|last)\s+\d+\s+bars?\b").sub(&bare, |_| String::new());
    let ordinal = rx!(
        r"(?i)\b(?:first|second|third|fourth|fifth|1st|2nd|3rd|4th|5th|last|former|latter|earlier|previous|(?:one|1)\s+of)\b"
    );
    if ordinal.has(&no_bar_ord) {
        return true;
    }
    let all_of_song = rx!(r"(?i)\b(?:all|every)\s+(?:the\s+)?(?:way|song|bars?|time)\b").sub(text, |_| String::new());
    let bulk = rx!(
        r"(?i)\b(?:all\s+(?:the\s+)?(?:tracks?|[a-z]+s)|every(?:thing|\s+(?:the\s+)?[a-z]+)|(?:mute|unmute|solo|unsolo)\s+all)\b"
    );
    bulk.has(&all_of_song)
}

/// Pure pre-check for the multi-model cascade (`daw_chat_passes_on`): catches subjective/creative
/// mix asks, multi-option requests, questions, and take-backs that LFM3 (single-turn, quantitative)
/// cannot handle, so they escalate to DeepSeek immediately with zero local latency wasted.
pub fn needs_creative_or_open(song: &Song, text: &str) -> bool {
    let trimmed = text.trim();
    if trimmed.is_empty() || trimmed.contains('?') {
        return true;
    }
    let bare = checks::without_names(song, trimmed, true);
    let question_lead = rx!(r"(?i)^(?:what|which|how|why|where|does|is|are|can|could|should|tell me|explain)\b");
    if question_lead.has(&bare) {
        return true;
    }
    let take_back =
        rx!(r"(?i)\b(?:undo|revert|scrap that|never ?mind|take (?:it|that) back)\b|\b(?:wait|actually|hold on)\s*,");
    if take_back.has(&bare) {
        return true;
    }
    let creative_or_options = rx!(
        r"(?i)\b(?:punch(?:y|ier)|warm(?:er)?|bright(?:er)?|dark(?:er)?|clean(?:er)?|tight(?:er)?|wid(?:e|er)|fat(?:ter)?|thick(?:er)?|crisp(?:er)?|smooth(?:er)?|harsh(?:er)?|heav(?:y|ier)|mudd(?:y|ier)|airier|groovy|groovier|energy|presence|depth|space|vibe|feel|options?|variations?|ideas?|versions?|compare|reference)\b"
    );
    if creative_or_options.has(&bare) {
        return true;
    }
    // Qualitative level shifts without a concrete number (e.g. "make bass a bit quieter" vs "bass down 3 dB").
    let qual_shift = rx!(
        r"(?i)\b(?:a bit|a little|slightly|a touch|somewhat|some|way)\s+(?:more|less|louder|quieter|softer|higher|lower|up|down)\b"
    );
    let has_number = rx!(
        r"(?i)\d|\b(?:one|two|three|four|five|six|seven|eight|nine|ten|twelve|fifteen|twenty|thirty|forty|fifty|half)\b"
    );
    qual_shift.has(&bare) && !has_number.has(&bare)
}

/// Pure post-check: rejects LFM3 edits that touch any track not matched in the prompt (hallucination guard).
pub fn touches_unmentioned_track(song: &Song, text: &str, edits: &[Edit]) -> bool {
    let message = Message::new(song, text);
    let mentioned: std::collections::HashSet<&str> =
        message.hits.iter().flat_map(|hit| hit.names.iter().map(String::as_str)).collect();
    edits.iter().any(|edit| {
        edit.get("track").and_then(Value::as_str).is_some_and(|track| !track.is_empty() && !mentioned.contains(track))
    })
}

fn extract_explicit_dbs(text: &str) -> Vec<f64> {
    let mut out = Vec::new();
    let lower = text.to_lowercase();
    let bytes = lower.as_bytes();
    let mut i = 0;
    while i < bytes.len() {
        let start = i;
        if (bytes[i] == b'+' || bytes[i] == b'-') && i + 1 < bytes.len() && bytes[i + 1].is_ascii_digit() {
            i += 1;
        }
        if i < bytes.len() && bytes[i].is_ascii_digit() {
            while i < bytes.len() && (bytes[i].is_ascii_digit() || bytes[i] == b'.') {
                i += 1;
            }
            let num_str = &lower[start..i];
            let mut j = i;
            while j < bytes.len() && bytes[j].is_ascii_whitespace() {
                j += 1;
            }
            if lower[j..].starts_with("db")
                && !lower[j + 2..].chars().next().is_some_and(char::is_alphabetic)
                && let Ok(val) = num_str.parse::<f64>()
            {
                out.push(val);
            }
        } else {
            i += 1;
        }
    }
    out
}

/// Layer 3 strict deterministic semantic post-verifier for always-on LFM3 edits.
/// Verifies track grounding, clause completeness, sign/magnitude agreement, extreme-move guard,
/// bar bounds, and mute/unmute no-ops before accepting any local edit.
pub fn verify_edits(song: &Song, state: &Row, text: &str, edits: &[Edit]) -> Result<(), &'static str> {
    if edits.is_empty() {
        return Err("empty edits");
    }
    let message = Message::new(song, text);
    let mentioned: std::collections::HashSet<&str> =
        message.hits.iter().flat_map(|hit| hit.names.iter().map(String::as_str)).collect();

    // 1. Track grounding: every touched track must be mentioned in the prompt.
    let mut touched: std::collections::HashSet<&str> = std::collections::HashSet::new();
    for edit in edits {
        if let Some(track) = edit.get("track").and_then(Value::as_str).filter(|t| !t.is_empty()) {
            if !mentioned.contains(track) {
                return Err("touched unmentioned track");
            }
            touched.insert(track);
        }
    }

    // 2. Clause completeness: every unambiguous mentioned track must appear in the edits.
    for hit in &message.hits {
        if hit.names.len() == 1 && !touched.contains(hit.names[0].as_str()) {
            return Err("dropped mentioned track");
        }
    }

    // 3. Direction, explicit dB magnitude, and extreme-move checks for level edits.
    let bare = checks::without_names(song, text, true);
    let wants_down = rx!(r"(?i)\b(?:quieter|down|lower|softer|cut|reduce|decrease|drop|less)\b").has(&bare);
    let wants_up = rx!(r"(?i)\b(?:louder|up|boost|raise|increase|more)\b").has(&bare);
    let explicit_dbs = extract_explicit_dbs(&bare);
    let max_explicit_db = explicit_dbs.iter().map(|v| v.abs()).fold(0.0_f64, f64::max);

    let level_edits: Vec<f64> = edits
        .iter()
        .filter(|e| e.get("do").and_then(Value::as_str) == Some("level"))
        .filter_map(|e| e.get("by").and_then(Value::as_f64))
        .collect();

    for &by in &level_edits {
        if !by.is_finite() || by.abs() < 1e-6 {
            return Err("zero level change");
        }
        if wants_down && !wants_up && by > 0.0 {
            return Err("level sign inverted (expected quieter)");
        }
        if wants_up && !wants_down && by < 0.0 {
            return Err("level sign inverted (expected louder)");
        }
        if by.abs() > 18.0 && max_explicit_db <= 18.0 {
            return Err("unrequested extreme level jump");
        }
    }
    if level_edits.len() == 1 && explicit_dbs.len() == 1 {
        let want = explicit_dbs[0].abs();
        if (level_edits[0].abs() - want).abs() > 0.51 {
            return Err("level magnitude disagrees with prompt dB");
        }
    }

    // 4. Bar-range bounds check.
    if song.bars > 0 {
        for edit in edits {
            if let Some(bars) = edit.get("bars").and_then(Value::as_array)
                && bars.len() == 2
                && let (Some(a), Some(b)) = (bars[0].as_i64(), bars[1].as_i64())
                && (a < 1 || b < a || b > song.bars)
            {
                return Err("edit bar range out of bounds");
            }
        }
    }

    // 5. No-op guard for pure mute/unmute edits against current track state.
    if let Some(tracks) = state.get("tracks").and_then(Value::as_array) {
        let all_noop_mutes = edits.iter().all(|edit| {
            let Some(op) = edit.get("do").and_then(Value::as_str) else { return false };
            if op != "mute" && op != "unmute" {
                return false;
            }
            if edit.get("bars").is_some() {
                return false;
            }
            let Some(name) = edit.get("track").and_then(Value::as_str) else { return false };
            tracks
                .iter()
                .find(|t| t.get("name").and_then(Value::as_str) == Some(name))
                .and_then(|t| t.get("on").and_then(Value::as_bool))
                .is_some_and(|on| (op == "mute" && !on) || (op == "unmute" && on))
        });
        if all_noop_mutes {
            return Err("no-op mute/unmute on already matching state");
        }
    }

    Ok(())
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    fn sample_song() -> Song {
        let state = json!({
            "bars": 16,
            "tracks": [
                {"name": "Kick", "kind": "audio", "on": true, "heard": [[1, 16]], "plays": true},
                {"name": "Offbeat hat", "kind": "audio", "on": true, "heard": [[1, 16]], "plays": true},
                {"name": "Closed hats", "kind": "audio", "on": true, "heard": [[1, 16]], "plays": true},
                {"name": "Bass", "kind": "audio", "on": true, "heard": [[1, 16]], "plays": true},
                {"name": "Saw chord", "kind": "midi", "on": true, "heard": [[1, 16]], "plays": true},
                {"name": "Vocals", "kind": "audio", "on": false, "heard": [], "plays": true}
            ]
        });
        checks::song_of(state.as_object().unwrap())
    }

    #[test]
    fn cascade_guards_catch_ordinals_bulk_gathers_and_hallucinated_tracks() {
        let song = sample_song();
        // Real HW003 regression: LFM3 hallucinated muting Offbeat hat + Closed hats on ordinal chord ask
        let ordinal_msg = "The third chord is relies one to keep. Mute the first two";
        assert!(needs_context_or_group(&song, ordinal_msg));
        let hallucinated: Vec<Edit> = vec![
            json!({"do": "mute", "track": "Offbeat hat"}).as_object().unwrap().clone(),
            json!({"do": "mute", "track": "Closed hats"}).as_object().unwrap().clone(),
        ];
        assert!(touches_unmentioned_track(&song, ordinal_msg, &hallucinated));

        // Bulk gathers pass on to DeepSeek instead of double-dipping buses or muting Premaster
        assert!(needs_context_or_group(&song, "all hats down 2 dB in bars 17 to 24"));
        assert!(needs_context_or_group(&song, "Please unmute all tracks"));
        assert!(needs_context_or_group(&song, "Unmute one of the drum tracks"));
        assert!(needs_context_or_group(&song, "mute everything except kick"));

        // Simple named edits and song-wide edits stay fast & local on LFM3
        for simple in [
            "bass down 3 dB",
            "unmute the vocals",
            "mute Offbeat hat in bars 1 to 4",
            "mute kick in the first 8 bars",
            "keep kick muted all song",
            "tempo 130",
        ] {
            assert!(!needs_context_or_group(&song, simple), "should keep {simple:?} local on LFM3");
        }
        let valid_bass: Vec<Edit> =
            vec![json!({"do": "level", "track": "Bass", "by": -3}).as_object().unwrap().clone()];
        assert!(!touches_unmentioned_track(&song, "bass down 3 dB", &valid_bass));
        let valid_tempo: Vec<Edit> = vec![json!({"do": "tempo", "to": 130}).as_object().unwrap().clone()];
        assert!(!touches_unmentioned_track(&song, "tempo 130", &valid_tempo));
    }

    #[test]
    fn cascade_escalates_creative_options_questions_and_keeps_quantitative_edits_local() {
        let song = sample_song();
        for escalate in [
            "give me 2 punchier mix options",
            "make the mix warmer and tighter",
            "clean up the muddy low end",
            "how does the bass compare to the reference?",
            "what tracks are muted right now",
            "undo the last change",
            "wait, actually lower bass instead",
            "make bass a bit quieter",
            "compare against the reference track",
        ] {
            assert!(needs_creative_or_open(&song, escalate), "should escalate {escalate:?} past LFM3");
        }
        for local_ok in [
            "bass down 3 dB",
            "make the bass 3 dB quieter",
            "turn down the bass by 3 dB",
            "mute hats",
            "mute the Offbeat hat in bars 1 to 4",
            "unmute vocals",
            "pan Saw chord 25% left",
            "tempo 126",
            "boost Kick 2 dB",
        ] {
            assert!(!needs_creative_or_open(&song, local_ok), "should keep {local_ok:?} local on LFM3");
        }
    }

    #[test]
    fn always_on_external_url_detection_and_server_open() {
        assert_eq!(external_url(Path::new("http://127.0.0.1:8081/")), Some("http://127.0.0.1:8081".into()));
        assert_eq!(external_url(Path::new("https://localhost:8081")), Some("https://localhost:8081".into()));
        assert_eq!(external_url(Path::new("/tmp/night-3-more.gguf")), None);

        let srv = Server::new(PathBuf::from("http://127.0.0.1:8081"), String::new());
        assert!(srv.open(), "external always-on URL must report open immediately");
    }

    #[test]
    fn layer3_post_verifier_enforces_grounding_sign_magnitude_completeness_bounds_and_noop() {
        let state = json!({
            "bars": 16,
            "tracks": [
                {"name": "Kick", "kind": "audio", "on": true, "heard": [[1, 16]], "plays": true},
                {"name": "Offbeat hat", "kind": "audio", "on": true, "heard": [[1, 16]], "plays": true},
                {"name": "Bass", "kind": "audio", "on": true, "heard": [[1, 16]], "plays": true},
                {"name": "Vocals", "kind": "audio", "on": false, "heard": [], "plays": true}
            ]
        });
        let row = state.as_object().unwrap();
        let song = checks::song_of(row);

        // Valid edits pass
        let ok_bass = vec![json!({"do": "level", "track": "Bass", "by": -3.0}).as_object().unwrap().clone()];
        assert_eq!(verify_edits(&song, row, "bass down 3 dB", &ok_bass), Ok(()));

        let ok_multi = vec![
            json!({"do": "level", "track": "Bass", "by": -3.0}).as_object().unwrap().clone(),
            json!({"do": "mute", "track": "Offbeat hat"}).as_object().unwrap().clone(),
        ];
        assert_eq!(verify_edits(&song, row, "bass down 3 dB and mute Offbeat hat", &ok_multi), Ok(()));

        // 1. Hallucinated unmentioned track rejected
        let bad_track = vec![json!({"do": "mute", "track": "Kick"}).as_object().unwrap().clone()];
        assert_eq!(verify_edits(&song, row, "mute Offbeat hat", &bad_track), Err("touched unmentioned track"));

        // 2. Half-completed multi-track edit rejected
        let half_edit = vec![json!({"do": "level", "track": "Bass", "by": -3.0}).as_object().unwrap().clone()];
        assert_eq!(
            verify_edits(&song, row, "bass down 3 dB and mute Offbeat hat", &half_edit),
            Err("dropped mentioned track")
        );

        // 3. Inverted sign rejected
        let wrong_sign = vec![json!({"do": "level", "track": "Bass", "by": 3.0}).as_object().unwrap().clone()];
        assert_eq!(
            verify_edits(&song, row, "make Bass 3 dB quieter", &wrong_sign),
            Err("level sign inverted (expected quieter)")
        );

        // 4. Magnitude mismatch rejected
        let wrong_db = vec![json!({"do": "level", "track": "Bass", "by": -8.0}).as_object().unwrap().clone()];
        assert_eq!(
            verify_edits(&song, row, "Bass down 3 dB", &wrong_db),
            Err("level magnitude disagrees with prompt dB")
        );

        // 5. Extreme unrequested jump rejected
        let extreme = vec![json!({"do": "level", "track": "Bass", "by": -30.0}).as_object().unwrap().clone()];
        assert_eq!(verify_edits(&song, row, "lower Bass", &extreme), Err("unrequested extreme level jump"));

        // 6. Out-of-bounds bar range rejected
        let oob = vec![json!({"do": "mute", "track": "Kick", "bars": [17, 24]}).as_object().unwrap().clone()];
        assert_eq!(verify_edits(&song, row, "mute Kick in bars 17 to 24", &oob), Err("edit bar range out of bounds"));

        // 7. No-op mute on already-muted Vocals rejected
        let noop = vec![json!({"do": "mute", "track": "Vocals"}).as_object().unwrap().clone()];
        assert_eq!(verify_edits(&song, row, "mute Vocals", &noop), Err("no-op mute/unmute on already matching state"));
    }
}
