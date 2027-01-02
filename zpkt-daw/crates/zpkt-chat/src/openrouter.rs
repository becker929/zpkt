//! The way out of this machine for `zpkt daw chat` (`crate::chat`): one question to a model at OpenRouter, and its answer.
//!
//! Nothing else in this program goes over the network. This goes only while `daw_chat` is on in `rig.toml`; a `Door` is made
//! nowhere else than behind that switch.
//!
//! - **The key** is read from the file that `daw_chat_key` names, when the first question is asked. It goes to OpenRouter in
//!   the request's header and nowhere else. It is never printed or written down, and an error's text is told without it.
//! - **Who runs the model** is named with each question (`Mind::hosts`). When one is busy, breaks off or is slow to begin, the
//!   next one is asked, and then the next model.
//! - **An answer counts only when it is whole.** One that ends early is thrown away, and the next host is asked. So nobody
//!   ever acts on half an answer.

use std::io::{ErrorKind, Read, Write};
use std::net::{TcpStream, ToSocketAddrs};
use std::os::fd::AsRawFd;
use std::path::{Path, PathBuf};
use std::sync::{Arc, LazyLock, Mutex, PoisonError};
use std::time::{Duration, Instant};

use rustls::pki_types::ServerName;
use rustls::{ClientConfig, ClientConnection, RootCertStore, StreamOwned};
use serde_json::{Value, json};
use zpkt_words::{py, rx};

use crate::words::Said;

const HOST: &str = "openrouter.ai";
const PATH: &str = "/api/v1/chat/completions";
/// A connection that nothing used for this long is opened again.
const IDLE: Duration = Duration::from_secs(30);
/// It took 0.05 s all night: after this long there is no way to it.
const CONNECT: Duration = Duration::from_secs(2);
const MOST_TOKENS: i64 = 12_000;
/// Dollars that are counted for a question whose cost nobody said.
const UNTOLD: f64 = 0.01;
/// The port of a stand-in for OpenRouter on this machine, for the tests. Nothing goes over the network then.
const STAND_IN: &str = "ZPKT_CHAT_STAND_IN";

/// A model, and who runs it.
#[derive(Debug)]
pub struct Mind {
    /// For people.
    pub name: &'static str,
    model: &'static str,
    pub hosts: &'static [&'static str],
    /// How long a host may take to begin, and to end.
    first_s: f64,
    whole_s: f64,
    /// Claude keeps in its cache what is marked. The others do it by themselves.
    marks: bool,
    /// Reasoning effort passed to OpenRouter ("low", "medium", "high").
    effort: &'static str,
}

impl Mind {
    /// One that no question to OpenRouter reaches: a program on this machine asks it.
    pub const fn here(name: &'static str) -> Mind {
        Mind { name, model: "", hosts: &[], first_s: 0.0, whole_s: 0.0, marks: false, effort: "low" }
    }
}

/// DeepSeek baseline intelligence tiers on OpenRouter:
/// - `SUPERFAST` (Haiku tier, SMSM): DeepSeek V4.1 Flash
/// - `POWER` (Sonnet tier, TM): DeepSeek V4.1 Flash 1214
/// - `DEPTH` (Opus tier, TMS): DeepSeek V4 Pro 0813
pub static SUPERFAST: Mind = Mind {
    name: "DeepSeek Superfast",
    model: "deepseek/deepseek-v4.1-flash",
    hosts: &["auto"],
    first_s: 12.0,
    whole_s: 35.0,
    marks: false,
    effort: "low",
};
pub static POWER: Mind = Mind {
    name: "DeepSeek Power",
    model: "deepseek/deepseek-v4.1-flash-1214",
    hosts: &["auto"],
    first_s: 20.0,
    whole_s: 60.0,
    marks: false,
    effort: "medium",
};
pub static DEPTH: Mind = Mind {
    name: "DeepSeek Depth",
    model: "deepseek/deepseek-v4-pro-0813",
    hosts: &["auto"],
    first_s: 45.0,
    whole_s: 120.0,
    marks: false,
    effort: "high",
};
pub static QUICK: Mind = Mind {
    name: "DeepSeek V4.1 Flash",
    model: "deepseek/deepseek-v4.1-flash-1214",
    hosts: &["auto"],
    first_s: 6.0,
    whole_s: 25.0,
    marks: false,
    effort: "low",
};
pub static CAREFUL: Mind = Mind {
    name: "DeepSeek V4 Pro",
    model: "deepseek/deepseek-v4-pro-0813",
    hosts: &["auto"],
    first_s: 15.0,
    whole_s: 60.0,
    marks: false,
    effort: "high",
};

/// No answer.
#[derive(Clone, Debug, Default)]
pub struct Failed {
    pub why: String,
    /// What each host said.
    pub tried: Vec<Value>,
    /// No other host can help, as when the key is not taken.
    pub fatal: bool,
    pub dollars: f64,
    /// There is no way to OpenRouter at all.
    pub offline: bool,
    /// The person decides what comes next, so no other model is asked in its place: the day's money is spent.
    pub ends: bool,
}

impl Failed {
    pub fn new(why: impl Into<String>) -> Failed {
        Failed { why: why.into(), ..Failed::default() }
    }

    pub fn cost(why: impl Into<String>, dollars: f64) -> Failed {
        Failed { dollars, ..Failed::new(why) }
    }
}

pub struct Answer {
    pub text: String,
    pub mind: &'static str,
    pub host: &'static str,
    pub dollars: f64,
    /// Those that were asked before, and why they did not do.
    pub tried: Vec<Value>,
}

/// All that leaves this machine for one question, but the key.
pub fn body_of(mind: &Mind, host: &str, rules: &str, song: &str, turns: &[Said]) -> Value {
    let mut first = vec![json!({"type": "text", "text": rules}), json!({"type": "text", "text": song})];
    if mind.marks {
        first[1]["cache_control"] = json!({"type": "ephemeral"});
    }
    let said = turns.iter().map(|(who, said)| json!({"role": who, "content": said}));
    let messages: Vec<Value> = [json!({"role": "system", "content": first})].into_iter().chain(said).collect();
    let mut body = json!({
        "model": mind.model, "stream": true, "max_tokens": MOST_TOKENS, "reasoning": {"effort": mind.effort},
        "messages": messages,
    });
    if !host.is_empty() && host != "auto" {
        body["provider"] = json!({"only": [host], "allow_fallbacks": false, "require_parameters": true});
    }
    body
}

fn extract_key(held: &str) -> Option<String> {
    rx!(r"sk-or-[\w-]+").find(held).map(|found| found.all().to_owned())
}

fn key_in(file: &Path) -> Result<String, Failed> {
    let held = std::fs::read_to_string(file).unwrap_or_default(); // there may be more in the file
    extract_key(&held).ok_or_else(|| {
        let why = format!("there is no OpenRouter key in {}: daw_chat_key in rig.toml names the file", file.display());
        Failed { fatal: true, ..Failed::new(why) }
    })
}

// ---- a connection -----------------------------------------------------------------------------------------------------

trait Wire: Read + Write + Send {
    fn socket(&self) -> &TcpStream;
}

impl Wire for TcpStream {
    fn socket(&self) -> &TcpStream {
        self
    }
}

impl Wire for StreamOwned<ClientConnection, TcpStream> {
    fn socket(&self) -> &TcpStream {
        &self.sock
    }
}

#[derive(Clone)]
struct To {
    host: String,
    port: u16,
    /// http and not https, for a stand-in on this machine.
    plain: bool,
}

// The other provider that rustls has is a large library in C. This one lacks only what guards against quantum computers.
#[expect(
    deprecated,
    reason = "ring has no post-quantum key exchange, and TLS 1.3 without it is what most servers speak"
)]
static TLS: LazyLock<Arc<ClientConfig>> = LazyLock::new(|| {
    let roots = RootCertStore { roots: webpki_roots::TLS_SERVER_ROOTS.to_vec() };
    let how = ClientConfig::builder_with_provider(Arc::new(rustls::crypto::ring::default_provider()));
    let how = how.with_safe_default_protocol_versions().expect("ring knows TLS 1.3");
    Arc::new(how.with_root_certificates(roots).with_no_client_auth())
});

impl To {
    fn open(&self) -> std::io::Result<Box<dyn Wire>> {
        let mut last = std::io::Error::new(ErrorKind::NotFound, "it has no address");
        for at in (self.host.as_str(), self.port).to_socket_addrs()? {
            let mut line = match TcpStream::connect_timeout(&at, CONNECT) {
                Ok(line) => line,
                Err(why) => {
                    last = why;
                    continue;
                }
            };
            line.set_nodelay(true)?;
            if self.plain {
                return Ok(Box::new(line));
            }
            line.set_read_timeout(Some(CONNECT))?;
            line.set_write_timeout(Some(CONNECT))?;
            let name = ServerName::try_from(self.host.clone()).map_err(std::io::Error::other)?;
            let mut held = ClientConnection::new(TLS.clone(), name).map_err(std::io::Error::other)?;
            while held.is_handshaking() {
                held.complete_io(&mut line)?;
            }
            return Ok(Box::new(StreamOwned::new(held, line)));
        }
        Err(last)
    }
}

/// Has the other side said something, though nothing was asked? It hung up then.
fn stirs(line: &TcpStream) -> bool {
    let mut one = libc::pollfd { fd: line.as_raw_fd(), events: libc::POLLIN, revents: 0 };
    // SAFETY: one descriptor that is open, and a wait of no time.
    unsafe { libc::poll(&raw mut one, 1, 0) != 0 }
}

/// A connection that stays open between two questions.
struct Line {
    key: String,
    to: To,
    open: Option<Box<dyn Wire>>,
    last: Instant,
    used: bool,
}

struct Heard {
    text: String,
    dollars: f64,
}

impl Line {
    fn new(key: String, to: To) -> Line {
        Line { key, to, open: None, last: Instant::now(), used: false }
    }

    fn warm(&mut self) -> std::io::Result<&mut Box<dyn Wire>> {
        let good = |line: &dyn Wire| self.last.elapsed() <= IDLE && !(self.used && stirs(line.socket()));
        if !self.open.as_deref().is_some_and(good) {
            self.open = None;
            self.open = Some(self.to.open()?);
            (self.last, self.used) = (Instant::now(), false);
        }
        Ok(self.open.as_mut().expect("it was opened"))
    }

    fn without_key(&self, text: &str) -> String {
        redact_key(text, &self.key)
    }

    /// The answer's words, and what it cost.
    fn ask(&mut self, body: &Value, mind: &Mind) -> Result<Heard, Failed> {
        let (key, host) = (self.key.clone(), self.to.host.clone());
        let line = self.warm().map_err(|why| {
            // every host is behind this one address, so asking another is no use
            let why = format!("OpenRouter can't be reached: {why}");
            Failed { fatal: true, offline: true, ..Failed::new(why) }
        })?;
        let heard = asked(line.as_mut(), &host, &key, body, mind);
        (self.last, self.used) = (Instant::now(), true);
        match heard {
            Ok((heard, stays)) => {
                if !stays {
                    self.open = None;
                }
                Ok(heard)
            }
            Err(why) => {
                self.open = None; // the rest of that answer must not be taken for the next one
                Err(Failed { why: self.without_key(&why.why), ..why })
            }
        }
    }
}

/// What came over a connection, with the time that it may take.
struct Coming<'a> {
    line: &'a mut dyn Wire,
    held: Vec<u8>,
    at: usize,
    until: Instant,
}

fn slow() -> Failed {
    Failed::cost("it was too slow", UNTOLD)
}

fn gone(why: &std::io::Error) -> Failed {
    match why.kind() {
        ErrorKind::WouldBlock | ErrorKind::TimedOut => slow(),
        _ => Failed::new(format!("no connection: {why}")),
    }
}

impl Coming<'_> {
    /// Some more. False: the other side has ended.
    fn more(&mut self) -> Result<bool, Failed> {
        let left = self.until.saturating_duration_since(Instant::now());
        if left.is_zero() {
            return Err(slow());
        }
        self.line.socket().set_read_timeout(Some(left)).map_err(|why| gone(&why))?;
        self.held.drain(..std::mem::take(&mut self.at));
        let mut some = [0; 16384];
        let n = loop {
            match self.line.read(&mut some) {
                Err(why) if why.kind() == ErrorKind::Interrupted => {}
                Err(why) if why.kind() == ErrorKind::UnexpectedEof => break 0,
                other => break other.map_err(|why| gone(&why))?,
            }
        };
        self.held.extend_from_slice(&some[..n]);
        Ok(n > 0)
    }

    /// A line without its end. None: there is none any more.
    fn line(&mut self) -> Result<Option<Vec<u8>>, Failed> {
        let mut from = 0;
        loop {
            if let Some(n) = self.held[self.at + from..].iter().position(|b| *b == b'\n') {
                let end = self.at + from + n;
                let line = self.held[self.at..end].to_vec();
                self.at = end + 1;
                return Ok(Some(line.strip_suffix(b"\r").map(<[u8]>::to_vec).unwrap_or(line)));
            }
            from = self.held.len() - self.at;
            if !self.more()? {
                return Ok(None);
            }
        }
    }

    /// What is there of the next `most` bytes, one at least. Empty: the end.
    fn some(&mut self, most: usize) -> Result<Vec<u8>, Failed> {
        if self.at == self.held.len() && !self.more()? {
            return Ok(vec![]);
        }
        let end = self.held.len().min(self.at.saturating_add(most));
        let some = self.held[self.at..end].to_vec();
        self.at = end;
        Ok(some)
    }
}

/// How an answer's body ends.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Long {
    Chunks,
    Bytes(usize),
    /// With the connection.
    Open,
}

struct Body<'a> {
    from: Coming<'a>,
    long: Long,
    /// Of this chunk.
    left: usize,
    begun: bool,
    done: bool,
    held: Vec<u8>,
}

impl Body<'_> {
    fn cut_off() -> Failed {
        Failed::cost("its answer is not whole (it broke off)", UNTOLD)
    }

    fn more(&mut self) -> Result<(), Failed> {
        match self.long {
            Long::Chunks => {
                if self.left == 0 {
                    if self.begun {
                        self.from.line()?; // the end of the chunk before
                    }
                    self.begun = true;
                    let line = self.from.line()?.ok_or_else(Body::cut_off)?;
                    let text = String::from_utf8_lossy(&line);
                    self.left = parse_chunk_size(&text).ok_or_else(Body::cut_off)?;
                    if self.left == 0 {
                        while self.from.line()?.is_some_and(|line| !line.is_empty()) {}
                        self.done = true;
                        return Ok(());
                    }
                }
                let some = self.from.some(self.left)?;
                if some.is_empty() {
                    return Err(Body::cut_off());
                }
                self.left -= some.len();
                self.held.extend(some);
            }
            Long::Bytes(left) => {
                let some = if left == 0 { vec![] } else { self.from.some(left)? };
                self.done = some.is_empty();
                self.long = Long::Bytes(left - some.len());
                self.held.extend(some);
            }
            Long::Open => {
                let some = self.from.some(usize::MAX)?;
                self.done = some.is_empty();
                self.held.extend(some);
            }
        }
        Ok(())
    }

    /// The next line of it, None at the end.
    fn line(&mut self) -> Result<Option<String>, Failed> {
        let mut from = 0;
        loop {
            if let Some(n) = self.held[from..].iter().position(|b| *b == b'\n') {
                let line: Vec<u8> = self.held.drain(..=from + n).collect();
                return Ok(Some(String::from_utf8_lossy(&line).trim().to_owned()));
            }
            from = self.held.len();
            if self.done {
                let rest = std::mem::take(&mut self.held);
                return Ok((!rest.is_empty()).then(|| String::from_utf8_lossy(&rest).trim().to_owned()));
            }
            self.more()?;
        }
    }
}

/// Replace any occurrence of `key` in `text` without corrupting output when `key` is empty.
fn redact_key(text: &str, key: &str) -> String {
    if key.is_empty() { text.to_owned() } else { text.replace(key, "(the key)") }
}

/// Parse a chunked-transfer hex size line (ignoring optional `;extension`).
fn parse_chunk_size(line: &str) -> Option<usize> {
    let size = line.split(';').next().unwrap_or_default().trim();
    usize::from_str_radix(size, 16).ok()
}

/// Frame an HTTP/1.1 POST request to OpenRouter.
fn build_http_request(host: &str, key: &str, body_bytes: &[u8]) -> Vec<u8> {
    let mut said = format!(
        "POST {PATH} HTTP/1.1\r\nHost: {host}\r\nAccept-Encoding: identity\r\nContent-Length: {}\r\n\
         Authorization: Bearer {key}\r\nContent-Type: application/json\r\n\r\n",
        body_bytes.len()
    )
    .into_bytes();
    said.extend_from_slice(body_bytes);
    said
}

/// Parse the numeric HTTP status code from a status line like `HTTP/1.1 200 OK`.
fn parse_status_code(status_line: &str) -> u16 {
    status_line.split(' ').nth(1).and_then(|code| code.parse().ok()).unwrap_or(0)
}

/// Determine body framing (`Long`) and keep-alive (`stays`) from HTTP response header lines.
fn parse_response_headers(lines: &[String]) -> (Long, bool) {
    let (mut long, mut stays) = (Long::Open, true);
    for field in lines {
        let (name, value) = field.split_once(':').unwrap_or((field, ""));
        let (name, value) = (name.trim().to_lowercase(), value.trim().to_lowercase());
        match name.as_str() {
            "transfer-encoding" if value.contains("chunked") => long = Long::Chunks,
            "content-length" if !matches!(long, Long::Chunks) => {
                long = value.parse().map_or(Long::Open, Long::Bytes);
            }
            "connection" if value == "close" => stays = false,
            _ => {}
        }
    }
    stays &= !matches!(long, Long::Open);
    (long, stays)
}

/// Pure accumulator for an OpenRouter SSE completion stream.
struct StreamState {
    text: String,
    dollars: f64,
    ended: String,
    first_seen: bool,
}

impl StreamState {
    fn new() -> Self {
        Self { text: String::new(), dollars: UNTOLD, ended: String::new(), first_seen: false }
    }

    /// Process one trimmed SSE line; returns `Ok(true)` on the line that delivers the first token/reasoning.
    fn apply_line(&mut self, line: &str) -> Result<bool, Failed> {
        let data = line.strip_prefix("data:").map(str::trim).filter(|data| *data != "[DONE]");
        let read = data.map_or(Ok(Value::Null), serde_json::from_str);
        let data: Value = read.map_err(|why| Failed::new(format!("no connection: {why}")))?;
        if data.get("error").is_some_and(py::truthy) {
            return Err(Failed::cost(format!("it broke off: {}", why_of(&data)), UNTOLD));
        }
        let mut became_first = false;
        for choice in data["choices"].as_array().into_iter().flatten() {
            let (delta, words) = (&choice["delta"], choice["delta"]["content"].as_str().unwrap_or_default());
            let thinks = |name: &str| delta.get(name).is_some_and(py::truthy);
            if !self.first_seen
                && (!words.is_empty()
                    || thinks("reasoning")
                    || thinks("reasoning_content")
                    || thinks("reasoning_details"))
            {
                self.first_seen = true;
                became_first = true;
            }
            self.text += words;
            if let Some(why) = choice["finish_reason"].as_str().filter(|why| !why.is_empty()) {
                self.ended = why.to_owned();
            }
        }
        if data.get("usage").is_some_and(py::truthy) {
            if let Some(cost) = data["usage"]["cost"].as_f64().filter(|c| c.is_finite() && *c >= 0.0) {
                self.dollars = cost;
            } else {
                self.dollars = UNTOLD;
            }
        }
        Ok(became_first)
    }

    fn finish(self) -> Result<Heard, Failed> {
        if self.ended != "stop" {
            let how = if self.ended.is_empty() { "it broke off" } else { &self.ended };
            return Err(Failed::cost(format!("its answer is not whole ({how})"), self.dollars));
        }
        Ok(Heard { text: self.text, dollars: self.dollars })
    }
}

/// One question on an open connection. Answers whether the connection stays good, too.
fn asked(line: &mut dyn Wire, host: &str, key: &str, body: &Value, mind: &Mind) -> Result<(Heard, bool), Failed> {
    let (began, first_s) = (Instant::now(), Duration::from_secs_f64(mind.first_s));
    let whole = began + Duration::from_secs_f64(mind.whole_s);
    let body_bytes = serde_json::to_vec(body).map_err(|why| Failed::new(why.to_string()))?;
    let said = build_http_request(host, key, &body_bytes);
    line.socket().set_write_timeout(Some(first_s)).map_err(|why| gone(&why))?;
    line.write_all(&said).and_then(|()| line.flush()).map_err(|why| gone(&why))?;
    let mut from = Coming { line, held: Vec::new(), at: 0, until: began + first_s };
    let text = |line: Vec<u8>| String::from_utf8_lossy(&line).into_owned();
    let top = from.line()?.map(text).ok_or_else(|| Failed::new("no connection: it hung up"))?;
    let status = parse_status_code(&top);
    let mut headers = Vec::new();
    while let Some(field) = from.line()?.map(text).filter(|field| !field.is_empty()) {
        headers.push(field);
    }
    let (long, stays) = parse_response_headers(&headers);
    let mut body = Body { from, long, left: 0, begun: false, done: false, held: Vec::new() };
    if status != 200 {
        while !body.done && body.held.len() < 2000 {
            body.more()?;
        }
        let held = &body.held[..body.held.len().min(2000)];
        return Err(refused(status, &String::from_utf8_lossy(held)));
    }
    let mut stream = StreamState::new();
    while let Some(line) = body.line()? {
        if Instant::now() > whole {
            return Err(Failed::cost(format!("it was not done after {} s", py::g(mind.whole_s)), UNTOLD));
        }
        if stream.apply_line(&line)? {
            body.from.until = whole;
        }
        if !stream.first_seen && began.elapsed() > first_s {
            return Err(Failed::cost(format!("nothing came for {} s", py::g(mind.first_s)), UNTOLD));
        }
    }
    Ok((stream.finish()?, stays))
}

fn why_of(data: &Value) -> String {
    let error = &data["error"];
    let said = if error.is_object() { &error["message"] } else { error };
    py::first(&py::text_of(said), 300).to_owned()
}

fn refused(status: u16, text: &str) -> Failed {
    let fatal = |why: &str| Failed { fatal: true, ..Failed::new(why) };
    match status {
        401 => fatal("OpenRouter does not take this key"),
        402 => fatal("the OpenRouter account has no money left, or this key has reached its limit"),
        429 | 503 => Failed::new("it is too busy"),
        _ => {
            let read = serde_json::from_str::<Value>(text).ok().filter(Value::is_object);
            let why = read.map_or_else(|| py::first(text, 300).to_owned(), |data| why_of(&data));
            Failed::new(format!("it answered {status}: {why}"))
        }
    }
}

// ---- the door ---------------------------------------------------------------------------------------------------------

/// Asks questions, several at once where a message has several parts.
pub struct Door {
    file: PathBuf,
    to: To,
    key: Mutex<String>,
    idle: Mutex<Vec<Line>>,
}

impl Door {
    pub fn new(file: PathBuf) -> Door {
        let stand_in = std::env::var(STAND_IN).ok().and_then(|port| port.parse().ok());
        let to = match stand_in {
            Some(port) => To { host: "127.0.0.1".into(), port, plain: true },
            None => To { host: HOST.into(), port: 443, plain: false },
        };
        Door { file, to, key: Mutex::default(), idle: Mutex::default() }
    }

    fn line(&self) -> Result<Line, Failed> {
        let mut key = self.key.lock().unwrap_or_else(PoisonError::into_inner);
        if key.is_empty() {
            *key = key_in(&self.file)?;
        }
        let idle = self.idle.lock().unwrap_or_else(PoisonError::into_inner).pop();
        Ok(idle.unwrap_or_else(|| Line::new(key.clone(), self.to.clone())))
    }

    fn put_back(&self, line: Line) {
        self.idle.lock().unwrap_or_else(PoisonError::into_inner).push(line);
    }

    /// Opens a connection before anybody waits for one. Nothing is said on it. Where that fails, the question will say so.
    pub fn warm(&self) {
        if let Ok(mut line) = self.line()
            && line.warm().is_ok()
        {
            self.put_back(line);
        }
    }

    /// The first whole answer, of the first host that gives one.
    fn ask(&self, minds: &[&'static Mind], rules: &str, song: &str, turns: &[Said]) -> Result<Answer, Failed> {
        let mut line = self.line()?;
        let (mut tried, mut dollars) = (Vec::new(), 0.0);
        let mut out = None;
        for (mind, host) in minds.iter().flat_map(|mind| mind.hosts.iter().map(move |host| (*mind, *host))) {
            match line.ask(&body_of(mind, host, rules, song, turns), mind) {
                Ok(heard) => {
                    let (text, dollars) = (heard.text, dollars + heard.dollars);
                    out = Some(Ok(Answer { text, mind: mind.name, host, dollars, tried: std::mem::take(&mut tried) }));
                    break;
                }
                Err(why) => {
                    dollars += why.dollars;
                    tried.push(json!({"model": mind.name, "host": host, "why": why.why}));
                    if why.fatal {
                        out = Some(Err(Failed { tried: std::mem::take(&mut tried), dollars, ..why }));
                        break;
                    }
                }
            }
        }
        self.put_back(line);
        out.unwrap_or_else(|| {
            let why = format_nobody_answered(&tried);
            Err(Failed { tried, dollars, ..Failed::new(why) })
        })
    }

    /// Several questions side by side, each on a connection of its own.
    pub fn ask_all(
        &self,
        minds: &[&'static Mind],
        rules: &str,
        song: &str,
        each: &[Vec<Said>],
    ) -> Vec<Result<Answer, Failed>> {
        if let [one] = each {
            return vec![self.ask(minds, rules, song, one)];
        }
        std::thread::scope(|all| {
            let asks: Vec<_> = each.iter().map(|turns| all.spawn(|| self.ask(minds, rules, song, turns))).collect();
            let ends = asks.into_iter().map(|one| one.join().unwrap_or_else(|_| Err(Failed::new("zpkt failed here"))));
            ends.collect()
        })
    }
}

fn format_nobody_answered(tried: &[Value]) -> String {
    let one = |row: &Value| format!("{}: {}", py::text_of(&row["host"]), py::text_of(&row["why"]));
    let said = tried.iter().map(one).collect::<Vec<_>>().join("; ");
    format!("nobody answered ({said})")
}

#[cfg(test)]
mod tests {
    use super::*;

    struct Rng(u64);

    impl Rng {
        fn new(seed: u64) -> Self {
            Self(seed)
        }

        fn next_u64(&mut self) -> u64 {
            self.0 = self.0.wrapping_add(0x9e37_79b9_7f4a_7c15);
            let mut z = self.0;
            z = (z ^ (z >> 30)).wrapping_mul(0xbf58_476d_1ce4_e5b9);
            z = (z ^ (z >> 27)).wrapping_mul(0x94d0_49bb_1331_11eb);
            z ^ (z >> 31)
        }

        fn usize(&mut self, max: usize) -> usize {
            if max == 0 { 0 } else { (self.next_u64() as usize) % max }
        }

        fn str(&mut self, max_len: usize) -> String {
            const CHARS: &[u8] = b"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789:-_ ;./{}[]\"'\r\n";
            let len = self.usize(max_len);
            (0..len).map(|_| CHARS[self.usize(CHARS.len())] as char).collect()
        }
    }

    #[test]
    fn extract_and_redact_key_guard_empty_key() {
        assert_eq!(extract_key("key=sk-or-v1-abc_123\n").as_deref(), Some("sk-or-v1-abc_123"));
        assert_eq!(extract_key("no key here"), None);
        assert_eq!(redact_key("err with sk-or-123", "sk-or-123"), "err with (the key)");
        assert_eq!(redact_key("unchanged", ""), "unchanged");
    }

    #[test]
    fn http_framing_and_header_parsers_handle_chunked_length_and_close() {
        let req = build_http_request("openrouter.ai", "sk-or-abc", b"{\"a\":1}");
        let text = String::from_utf8(req).unwrap();
        assert!(text.starts_with("POST /api/v1/chat/completions HTTP/1.1\r\n"));
        assert!(text.contains("Content-Length: 7\r\n"));
        assert!(text.ends_with("\r\n\r\n{\"a\":1}"));

        assert_eq!(parse_status_code("HTTP/1.1 200 OK"), 200);
        assert_eq!(parse_status_code("HTTP/1.1 429 Too Many Requests"), 429);
        assert_eq!(parse_status_code("garbage"), 0);
        assert_eq!(parse_chunk_size("1a;ext=1"), Some(0x1a));
        assert_eq!(parse_chunk_size("zz"), None);

        let (long, stays) = parse_response_headers(&["Transfer-Encoding: chunked".into(), "Content-Length: 99".into()]);
        assert_eq!(long, Long::Chunks);
        assert!(stays);

        let (long, stays) = parse_response_headers(&["Content-Length: 42".into(), "Connection: close".into()]);
        assert_eq!(long, Long::Bytes(42));
        assert!(!stays);
    }

    #[test]
    fn stream_state_accumulates_text_cost_and_errors() {
        let mut s = StreamState::new();
        assert!(!s.apply_line(": keepalive").unwrap());
        assert!(s.apply_line("data: {\"choices\":[{\"delta\":{\"content\":\"hi \"}}]}").unwrap());
        let done = "data: {\"choices\":[{\"delta\":{\"content\":\"there\"},\"finish_reason\":\"stop\"}],\"usage\":{\"cost\":0.002}}";
        assert!(!s.apply_line(done).unwrap());
        assert!(!s.apply_line("data: [DONE]").unwrap());
        let heard = s.finish().unwrap();
        assert_eq!(heard.text, "hi there");
        assert!((heard.dollars - 0.002).abs() < 1e-12);

        let mut cut = StreamState::new();
        cut.apply_line("data: {\"choices\":[{\"delta\":{\"content\":\"half\"}}]}").unwrap();
        assert!(cut.finish().is_err());

        let mut neg_cost = StreamState::new();
        neg_cost.apply_line("data: {\"choices\":[{\"delta\":{\"content\":\"ok\"},\"finish_reason\":\"stop\"}],\"usage\":{\"cost\":-5.0}}").unwrap();
        assert_eq!(neg_cost.finish().unwrap().dollars, UNTOLD);
    }

    #[test]
    fn refused_and_body_of_cover_status_and_cache_control() {
        assert!(refused(401, "").fatal);
        assert!(refused(402, "").fatal);
        assert!(!refused(429, "").fatal);
        assert_eq!(refused(500, "{\"error\":{\"message\":\"boom\"}}").why, "it answered 500: boom");

        let quick_body = body_of(&SUPERFAST, "auto", "r", "s", &[("user", "hi".into())]);
        assert!(quick_body["messages"][0]["content"][1].get("cache_control").is_none());
        assert!(quick_body.get("provider").is_none());
        assert_eq!(quick_body["reasoning"]["effort"], "low");

        let depth_body = body_of(&DEPTH, "auto", "r", "s", &[]);
        assert_eq!(depth_body["reasoning"]["effort"], "high");

        let marked = Mind { marks: true, ..Mind::here("Marked") };
        let marked_body = body_of(&marked, "h", "r", "s", &[]);
        assert!(marked_body["messages"][0]["content"][1].get("cache_control").is_some());
        assert_eq!(marked_body["provider"]["only"][0], "h");
    }

    #[test]
    fn fuzz_openrouter_pure_helpers() {
        let mut rng = Rng::new(0x5a50_4b54_1999_0008);
        for _ in 0..1_000 {
            let s = rng.str(80);
            let k = rng.str(20);
            let _ = extract_key(&s);
            let redacted = redact_key(&s, &k);
            if !k.is_empty() && !"(the key)".contains(&k) {
                assert!(!redacted.contains(&k));
            }
            let _ = parse_status_code(&s);
            let _ = parse_chunk_size(&s);
            let _ = build_http_request(&k, &k, s.as_bytes());

            let hcount = rng.usize(6);
            let headers: Vec<String> = (0..hcount).map(|_| rng.str(40)).collect();
            let (long, stays) = parse_response_headers(&headers);
            if matches!(long, Long::Open) {
                assert!(!stays);
            }

            let status = (rng.next_u64() % 600) as u16;
            let _ = refused(status, &s);
            let mut stream = StreamState::new();
            let _ = stream.apply_line(&s);
            let _ = stream.finish();
            let _ = format_nobody_answered(&[json!({"host": k, "why": s})]);
        }
    }
}
