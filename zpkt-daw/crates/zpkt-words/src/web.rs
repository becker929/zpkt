//! The server of zpkt daw's pages, on this machine alone.
//!
//! It answers only for its own names (localhost, the name of the tailnet's proxy, the names in ZPKT_APP_HOSTS), and takes
//! writes only from its own pages. Each page it sends carries a cookie with a secret, and a write that only the person may
//! make has to bring that back (`Request::person`). A token of a program does not count there.
//!
//! What has no page here is handed on to zpkt's app, where there is one (`App`): so both are at one address.

use std::collections::HashMap;
use std::io::{ErrorKind, Read, Write};
use std::net::{Shutdown, SocketAddr, TcpListener, TcpStream};
use std::path::PathBuf;
use std::sync::Arc;
use std::time::Duration;

use serde_json::{Value, json};

use crate::no::No;
use crate::py;

pub const HOSTS: &str = "ZPKT_APP_HOSTS";
const COOKIE: &str = "zpkt_page";
const MOST: usize = 16 << 20; // bytes of a body
const HEAD: usize = 64 << 10; // and of what stands before it
const PATIENCE: Duration = Duration::from_secs(30);

/// What is asked.
pub struct Request {
    pub method: String,
    /// The path without the query.
    pub path: String,
    /// The path behind the prefix of the page that answers, without a "/" at its end.
    pub rest: String,
    pub query: HashMap<String, String>,
    headers: Vec<(String, String)>,
    body: Vec<u8>,
    secret: String,
}

/// What is answered.
pub struct Reply {
    pub code: u16,
    pub body: Vec<u8>,
    pub kind: &'static str,
    /// How long a browser may keep it.
    pub cache: &'static str,
    /// It is for zpkt's app to answer. Where there is none, this is the answer.
    pub for_the_app: bool,
    more: Vec<(&'static str, String)>,
}

impl Reply {
    pub fn new(code: u16, body: impl Into<Vec<u8>>, kind: &'static str) -> Reply {
        Reply { code, body: body.into(), kind, cache: "no-store", for_the_app: false, more: vec![] }
    }

    pub fn page(body: &'static str) -> Reply {
        Reply::new(200, body, "text/html; charset=utf-8")
    }

    pub fn json(code: u16, value: &Value) -> Reply {
        Reply::new(code, py::dumps(value), "application/json")
    }

    pub fn error(code: u16, why: &str) -> Reply {
        Reply::json(code, &json!({"ok": false, "error": why}))
    }

    pub fn not_found() -> Reply {
        Reply::new(404, "not found", "text/plain")
    }

    /// Go to another page of this server.
    pub fn go_to(path: &str) -> Reply {
        Reply { more: vec![("Location", path.to_owned())], ..Reply::new(302, "", "text/plain") }
    }
}

/// zpkt's app, which has the pages that are not here.
pub trait App: Send + Sync {
    /// Where it listens. `visit`: a person opens one of its pages, so it may be started for that. Err: it is not there.
    fn at(&self, visit: bool) -> Result<SocketAddr, String>;
    /// A question of somebody's is with it: more than 0 begin, less end.
    fn busy(&self, _more: isize) {}
}

impl App for SocketAddr {
    fn at(&self, _visit: bool) -> Result<SocketAddr, String> {
        Ok(*self)
    }
}

/// The routes under one path.
pub type Mount = Box<dyn Fn(&Request) -> Result<Reply, No> + Send + Sync>;

impl Request {
    pub fn header(&self, name: &str) -> Option<&str> {
        self.headers.iter().find(|(own, _)| own.eq_ignore_ascii_case(name)).map(|(_, value)| value.as_str())
    }

    /// Does a person open a page with it? A page's own questions, and the news that an open page waits for, are none.
    pub fn visits(&self) -> bool {
        self.method == "GET" && self.header("Accept").is_some_and(|kinds| kinds.contains("text/html"))
    }

    /// Does it only look?
    pub fn looks(&self) -> bool {
        matches!(self.method.as_str(), "GET" | "HEAD")
    }

    /// The JSON that came with it, where that is shorter than `limit`: else an empty object.
    pub fn json(&self, limit: usize) -> Result<Value, No> {
        let body = if self.body.is_empty() || self.body.len() >= limit { b"{}" } else { self.body.as_slice() };
        serde_json::from_slice(body).map_err(|why| No::Form(why.to_string()))
    }

    /// Did a page that this server served send this? Its cookie carries the page's secret. An Origin alone can be written by
    /// any program on this machine.
    fn of_our_page(&self) -> bool {
        let cookies = self.header("Cookie").unwrap_or("").split(';').filter_map(|one| one.trim().split_once('='));
        let own = cookies.filter(|(name, _)| *name == COOKIE).map(|(_, value)| value.trim_matches('"')).next_back();
        own.is_some_and(|own| same(own, &self.secret))
    }

    /// Is this request yours: from a page that this server served, or with the token of a program you run? An agent's token
    /// is not.
    pub fn yours(&self) -> bool {
        match self.header("Authorization").and_then(whose_token) {
            None => self.of_our_page(),
            Some(who) => who != "agent",
        }
    }

    /// Is this write a tap on a page that this server served? No program's token will do, not even one of yours. A page asks
    /// this for an answer that only the person can give. A program that runs as you can still pass for a page.
    pub fn person(&self) -> bool {
        let of_a_page = self.header("Origin").is_some_and(|origin| !origin.is_empty());
        of_a_page && self.header("Authorization").unwrap_or("").is_empty() && self.of_our_page()
    }
}

/// Are they the same? It takes as long for a wrong one.
fn same(one: &str, other: &str) -> bool {
    let differ = one.bytes().zip(other.bytes()).fold(0, |all, (a, b)| all | (a ^ b));
    !other.is_empty() && one.len() == other.len() && differ == 0
}

/// `~/.config/zpkt`, or the folder that ZPKT_CONFIG_DIR names.
fn config() -> PathBuf {
    let own = std::env::var("ZPKT_CONFIG_DIR").ok().filter(|own| !own.is_empty());
    zpkt_base::rig::expanded(own.as_deref().unwrap_or("~/.config/zpkt"), &zpkt_base::rig::env)
}

/// Extracts a trimmed Bearer token from an Authorization header value.
fn extract_bearer_token(header: &str) -> Option<&str> {
    let (scheme, sent) = header.split_once(' ')?;
    if !scheme.eq_ignore_ascii_case("bearer") {
        return None;
    }
    let sent = sent.trim();
    (!sent.is_empty()).then_some(sent)
}

/// Matches a presented token against known `(owner, stored_token)` pairs in constant time per entry.
fn match_token_owner(sent: &str, known: &[(&'static str, String)]) -> Option<&'static str> {
    known.iter().filter(|(_, token)| same(sent, token.trim())).map(|(who, _)| *who).next_back()
}

/// Whose token of the app's an Authorization header carries.
fn whose_token(header: &str) -> Option<&'static str> {
    let sent = extract_bearer_token(header)?;
    let files =
        [("agent", "app-token-agent"), ("booth", "app-token-booth"), ("demo", "app-token-demo"), ("cli", "app-token")];
    let held = files.map(|(who, file)| (who, std::fs::read_to_string(config().join(file)).unwrap_or_default()));
    match_token_owner(sent, &held)
}

/// The secret that the pages of this machine carry, the app's and these. It is made the first time.
fn page_secret() -> Result<String, No> {
    let own = std::env::var("ZPKT_PAGE_SECRET_FILE").ok().filter(|own| !own.is_empty());
    let file = own.unwrap_or_else(|| "~/.config/zpkt/page-secret".to_owned());
    let file = zpkt_base::rig::expanded(&file, &zpkt_base::rig::env);
    let read = || std::fs::read_to_string(&file).map(|text| text.trim().to_owned()).unwrap_or_default();
    let known = read();
    if !known.is_empty() {
        return Ok(known);
    }
    let folder = file.parent().unwrap_or(&file);
    std::fs::create_dir_all(folder)?;
    let mut some = [0u8; 32];
    std::fs::File::open("/dev/urandom")?.read_exact(&mut some)?;
    let secret: String = some.iter().map(|b| format!("{b:02x}")).collect();
    crate::files::put(&file, &secret)?;
    Ok(read())
}

// ---- who may ask ----------------------------------------------------------------------------------------------------

/// A Host header as a name in lower case and a port. None: it is not one name and one port.
fn split_host(host: &str) -> Option<(String, Option<u16>)> {
    if host.is_empty() || host.contains([' ', '/', '?', '#', '@', '\\']) {
        return None;
    }
    let (name, port) = match host.strip_prefix('[') {
        Some(rest) => {
            let (name, port) = rest.split_once(']')?;
            (name, if port.is_empty() { None } else { Some(port.strip_prefix(':')?) })
        }
        None => host.split_once(':').map_or((host, None), |(name, port)| (name, Some(port))),
    };
    let port = match port {
        None | Some("") => None,
        Some(port) => Some(port.parse().ok()?),
    };
    (!name.is_empty()).then(|| (name.to_lowercase(), port))
}

/// Is `host` a name that this server answers for: this machine's own names, a tailnet's (its proxy keeps the name that the
/// phone asked for), or one of `extra`? The port is not judged.
///
/// This is the check against DNS rebinding. A page on evil.example that points its name at 127.0.0.1 is the same site as
/// this server to the browser, so its Origin agrees with its Host; but the Host is still evil.example.
fn host_allowed(host: &str, extra: &[String]) -> bool {
    split_host(host).is_some_and(|(name, _)| {
        matches!(name.as_str(), "127.0.0.1" | "localhost" | "::1")
            || name.ends_with(".ts.net")
            || extra.iter().any(|own| own.to_lowercase() == name)
    })
}

/// Does a browser say that the request comes from a page on another site? A caller that sends no Origin is not a browser's
/// page, and passes. Behind the tailnet's proxy the name asked is the proxy's. The proxy hands it on as Host, and as
/// X-Forwarded-Host with X-Forwarded-Proto; the Origin may agree with either.
fn cross_site(origin: &str, host: &str, forwarded_host: Option<&str>, forwarded_proto: Option<&str>) -> bool {
    if origin.is_empty() {
        return false;
    }
    let Some((scheme, page)) = origin.split_once("://") else { return true };
    let (scheme, forwarded_proto) = (scheme.to_lowercase(), forwarded_proto.filter(|proto| !proto.is_empty()));
    if page.to_lowercase() == host.to_lowercase() && forwarded_proto.is_none() {
        return false; // the same text on both sides: our own page, asked directly
    }
    let own = forwarded_proto.unwrap_or("http").split(',').next().unwrap_or("").trim().to_lowercase();
    let usual = match own.as_str() {
        "http" => Some(80),
        "https" => Some(443),
        _ => None,
    };
    let site = |text: &str| split_host(text).map(|(name, port)| (name, port.or(usual)));
    let page = site(page);
    page.is_none()
        || scheme != own
        || ![Some(host), forwarded_host].into_iter().flatten().any(|asked| site(asked) == page)
}

// ---- the server -----------------------------------------------------------------------------------------------------

pub struct Server {
    mounts: Vec<(&'static str, Mount)>,
    hosts: Vec<String>,
    /// What answers at "/" itself.
    home: Option<Mount>,
    /// For what has no page here.
    app: Option<Box<dyn App>>,
}

/// Parses a comma-separated host allow-list into trimmed, non-empty host names.
fn parse_host_list(raw: &str) -> Vec<String> {
    raw.split(',').map(str::trim).filter(|name| !name.is_empty()).map(str::to_owned).collect()
}

/// Matches a request path against mounted prefixes (longest prefix wins) or the `/` home mount.
fn match_mount<'a, T>(mounts: &'a [(&'static str, T)], home: Option<&'a T>, path: &str) -> Option<(&'a T, String)> {
    if let Some(home) = home.filter(|_| path == "/") {
        return Some((home, String::new()));
    }
    let rest = |prefix: &str| path.strip_prefix(prefix).filter(|rest| rest.is_empty() || rest.starts_with('/'));
    let hit = mounts.iter().filter_map(|(prefix, mount)| Some((prefix.len(), mount, rest(prefix)?)));
    hit.max_by_key(|(long, ..)| *long).map(|(_, mount, rest)| (mount, rest.trim_end_matches('/').to_owned()))
}

impl Server {
    pub fn new(mounts: Vec<(&'static str, Mount)>, home: Option<Mount>, app: Option<Box<dyn App>>) -> Server {
        let hosts = parse_host_list(&std::env::var(HOSTS).unwrap_or_default());
        Server { mounts, hosts, home, app }
    }

    /// Answer whoever asks, for good.
    pub fn serve(self, door: &TcpListener) -> std::io::Result<()> {
        let all = Arc::new(self);
        for line in door.incoming() {
            let Ok(line) = line else { continue };
            let own = all.clone();
            if let Err(why) = std::thread::Builder::new().name("page".into()).spawn(move || own.answer(line)) {
                // The computer has no thread to spare just now. This one asks again, and the pages go on.
                eprintln!("a page could not be answered: {why}");
                std::thread::sleep(Duration::from_millis(100));
            }
        }
        Ok(())
    }

    /// The page of a path, and the path behind its prefix. The longest prefix wins.
    fn find(&self, path: &str) -> Option<(&Mount, String)> {
        match_mount(&self.mounts, self.home.as_ref(), path)
    }

    fn answer(&self, mut line: TcpStream) {
        let _ = line.set_read_timeout(Some(PATIENCE));
        let _ = line.set_write_timeout(Some(PATIENCE));
        let _ = line.set_nodelay(true);
        let Some((head, begun)) = read_head(&mut line) else { return };
        let Some(asked) = parse(&head) else {
            return send(&mut line, &Reply::error(400, "this is no request"), true);
        };
        let (looks, visits) = (asked.method != "HEAD", asked.visits() && self.refused(&asked).is_none());
        let Some((mount, rest)) = self.find(&asked.path) else {
            return match &self.app {
                Some(app) => hand_on(line, app.as_ref(), visits, &head, &begun),
                None => send(&mut line, &Reply::not_found(), looks),
            };
        };
        let (reply, body) = self.reply(asked, mount, rest, &mut line, begun);
        match self.app.as_ref().filter(|_| reply.for_the_app) {
            Some(app) => hand_on(line, app.as_ref(), visits, &head, &body),
            None => send(&mut line, &reply, looks),
        }
    }

    /// The answer, and the body that came with the question.
    fn reply(
        &self,
        mut asked: Request,
        mount: &Mount,
        rest: String,
        line: &mut TcpStream,
        begun: Vec<u8>,
    ) -> (Reply, Vec<u8>) {
        if let Some(no) = self.refused(&asked) {
            return (no, vec![]);
        }
        asked.body = match read_body(&asked, line, begun) {
            Ok(body) => body,
            Err(reply) => return (reply, vec![]),
        };
        asked.rest = rest;
        asked.secret = match page_secret() {
            Ok(secret) => secret,
            Err(why) => return (Reply::error(503, &why.to_string()), vec![]),
        };
        // One page that fails must not end the others.
        let answered = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| mount(&asked)));
        let mut reply = match answered {
            Ok(Ok(reply)) => reply,
            Ok(Err(why)) => Reply::error(503, &why.to_string()),
            Err(_) => Reply::error(500, "zpkt failed here"),
        };
        if reply.kind.starts_with("text/html") {
            // the pages carry it back on every write (SameSite: never from another site)
            let cookie = format!("{COOKIE}={}; Path=/; HttpOnly; SameSite=Strict; Max-Age=31536000", asked.secret);
            reply.more.push(("Set-Cookie", cookie));
        }
        (reply, asked.body)
    }

    /// Why this one gets no answer from any page.
    fn refused(&self, asked: &Request) -> Option<Reply> {
        let host = asked.header("Host").unwrap_or("");
        if !host_allowed(host, &self.hosts) {
            let why = "this server answers for its own names only: localhost, its tailnet name, and the names in";
            return Some(Reply::error(403, &format!("{why} {HOSTS}")));
        }
        let forwarded = asked.header("X-Forwarded-Host").filter(|host| host_allowed(host, &self.hosts));
        let (origin, proto) = (asked.header("Origin").unwrap_or(""), asked.header("X-Forwarded-Proto"));
        let foreign = !asked.looks() && cross_site(origin, host, forwarded, proto);
        foreign.then(|| Reply::error(403, "this server takes writes from its own pages only"))
    }
}

/// All up to the empty line, and what came of the body with it.
fn read_head(line: &mut TcpStream) -> Option<(Vec<u8>, Vec<u8>)> {
    let (mut got, mut some) = (Vec::new(), [0; 8192]);
    loop {
        let n = line.read(&mut some).ok().filter(|n| *n > 0)?;
        let from = got.len().saturating_sub(3);
        got.extend_from_slice(&some[..n]);
        if let Some(at) = got[from..].windows(4).position(|four| four == b"\r\n\r\n") {
            let body = got.split_off(from + at + 4);
            return Some((got, body));
        }
        if got.len() > HEAD {
            return None;
        }
    }
}

fn parse(head: &[u8]) -> Option<Request> {
    let head = std::str::from_utf8(head).ok()?;
    let mut lines = head.trim_end().split("\r\n");
    let mut first = lines.next()?.split(' ');
    let (method, target, version) = (first.next()?, first.next()?, first.next()?);
    if first.next().is_some() || !version.starts_with("HTTP/1.") || !target.starts_with('/') {
        return None;
    }
    let headers =
        lines.map(|line| line.split_once(':').map(|(name, value)| (name.to_owned(), value.trim().to_owned())));
    let before_hash = target.split('#').next()?;
    let (path, query) = before_hash.split_once('?').unwrap_or((before_hash, ""));
    let mut found = HashMap::new();
    for (name, value) in query.split('&').filter_map(|one| one.split_once('=')).filter(|(_, value)| !value.is_empty()) {
        found.entry(plain(name)).or_insert_with(|| plain(value));
    }
    Some(Request {
        method: method.into(),
        path: path.into(),
        rest: String::new(),
        query: found,
        headers: headers.collect::<Option<_>>()?,
        body: vec![],
        secret: String::new(),
    })
}

/// A part of a query without its %20.
fn plain(text: &str) -> String {
    let (bytes, mut out, mut k) = (text.as_bytes(), Vec::new(), 0);
    while k < bytes.len() {
        let two = bytes.get(k + 1..k + 3).and_then(|two| std::str::from_utf8(two).ok());
        match (bytes[k], two.and_then(|two| u8::from_str_radix(two, 16).ok())) {
            (b'%', Some(byte)) => {
                out.push(byte);
                k += 2;
            }
            (b'+', _) => out.push(b' '),
            (byte, _) => out.push(byte),
        }
        k += 1;
    }
    String::from_utf8_lossy(&out).into_owned()
}

/// Validates Transfer-Encoding and Content-Length headers and returns the bounded body length.
fn parse_content_length(transfer_encoding: Option<&str>, content_length: Option<&str>) -> Result<usize, Reply> {
    if transfer_encoding.is_some() {
        return Err(Reply::error(411, "say how long the body is"));
    }
    let long = content_length.map_or(Ok(0), str::parse::<usize>);
    let long = long.map_err(|_| Reply::error(400, "Content-Length is not a number"))?;
    if long > MOST {
        return Err(Reply::error(413, "the body is over 16 MB"));
    }
    Ok(long)
}

fn read_body(asked: &Request, line: &mut TcpStream, begun: Vec<u8>) -> Result<Vec<u8>, Reply> {
    let long = parse_content_length(asked.header("Transfer-Encoding"), asked.header("Content-Length"))?;
    let mut body = begun;
    body.truncate(long);
    let left = (long - body.len()) as u64;
    match line.take(left).read_to_end(&mut body) {
        Ok(n) if n as u64 == left => Ok(body),
        _ => Err(Reply::error(400, "the body is cut off")),
    }
}

/// Returns the HTTP reason phrase for a status code.
fn status_reason(code: u16) -> &'static str {
    match code {
        200 => "OK",
        302 => "Found",
        400 => "Bad Request",
        401 => "Unauthorized",
        403 => "Forbidden",
        404 => "Not Found",
        405 => "Method Not Allowed",
        409 => "Conflict",
        411 => "Length Required",
        413 => "Content Too Large",
        502 => "Bad Gateway",
        503 => "Service Unavailable",
        _ => "Error",
    }
}

/// Serializes an HTTP/1.1 response (sanitizing extra header values against CR/LF injection).
fn format_reply_bytes(reply: &Reply, with_body: bool) -> Vec<u8> {
    let said = status_reason(reply.code);
    let mut head = format!(
        "HTTP/1.1 {} {said}\r\nContent-Type: {}\r\nContent-Length: {}\r\nCache-Control: {}\r\nConnection: close\r\n",
        reply.code,
        reply.kind,
        reply.body.len(),
        reply.cache
    );
    for (name, value) in &reply.more {
        let clean: String = value.chars().filter(|c| *c != '\r' && *c != '\n').collect();
        head += &format!("{name}: {clean}\r\n");
    }
    head += "\r\n";
    let mut all = head.into_bytes();
    if with_body {
        all.extend_from_slice(&reply.body);
    }
    all
}

fn send(line: &mut TcpStream, reply: &Reply, with_body: bool) {
    let all = format_reply_bytes(reply, with_body);
    // The page may have gone: a reload in the middle of an answer.
    let _ = line.write_all(&all).and_then(|()| line.shutdown(Shutdown::Write));
    // What is still on its way is read before the line closes, or the page would lose its answer too.
    let _ = line.set_read_timeout(Some(Duration::from_millis(500)));
    let _ = std::io::copy(&mut line.take(MOST as u64), &mut std::io::sink());
}

/// Rewrites a proxied HTTP request header block to drop hop-by-hop connection headers and force `Connection: close`.
fn rewrite_proxy_head(head: &[u8]) -> String {
    let head = String::from_utf8_lossy(head);
    let kept = head.trim_end().split("\r\n").filter(|one| {
        let name = one.split(':').next().unwrap_or("");
        !name.eq_ignore_ascii_case("connection") && !name.eq_ignore_ascii_case("keep-alive")
    });
    kept.collect::<Vec<_>>().join("\r\n") + "\r\nConnection: close\r\n\r\n"
}

/// Let zpkt's app answer: all that is said goes on as it is, but one line is for one question.
fn hand_on(line: TcpStream, app: &dyn App, visit: bool, head: &[u8], begun: &[u8]) {
    app.busy(1);
    handed_on(line, app, visit, head, begun);
    app.busy(-1);
}

fn handed_on(mut line: TcpStream, app: &dyn App, visit: bool, head: &[u8], begun: &[u8]) {
    let there = app.at(visit).and_then(|at| {
        let there = TcpStream::connect_timeout(&at, Duration::from_secs(2));
        there.map_err(|_| "zpkt's app is not running, and this page is the app's".to_owned())
    });
    let mut there = match there {
        Ok(there) => there,
        Err(why) if visit => return send(&mut line, &Reply::new(502, why, "text/plain; charset=utf-8"), true),
        Err(why) => return send(&mut line, &Reply::error(502, &why), true),
    };
    let head = rewrite_proxy_head(head);
    let _ = there.set_nodelay(true);
    if there.write_all(head.as_bytes()).and_then(|()| there.write_all(begun)).is_err() {
        return;
    }
    // A stream of news stays open for hours, and says something every 15 seconds.
    let _ = line.set_read_timeout(None);
    let _ = there.set_read_timeout(Some(Duration::from_secs(120)));
    let (Ok(mut from), Ok(mut to)) = (line.try_clone(), there.try_clone()) else { return };
    std::thread::spawn(move || {
        let _ = std::io::copy(&mut from, &mut to);
        let _ = to.shutdown(Shutdown::Write);
    });
    let _ = std::io::copy(&mut there, &mut line);
    let _ = line.shutdown(Shutdown::Both);
    let _ = there.shutdown(Shutdown::Both);
}

/// Open the door of this machine at a port. Err: somebody else has it.
pub fn open(port: u16) -> Result<TcpListener, No> {
    TcpListener::bind(("127.0.0.1", port)).map_err(|why| {
        let taken = why.kind() == ErrorKind::AddrInUse;
        No::Project(if taken { format!("port {port} is taken: is zpkt's app on it?") } else { why.to_string() })
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn it_answers_for_its_own_names_only() {
        let extra = vec!["Studio.example".to_owned()];
        for own in ["localhost:8985", "127.0.0.1", "[::1]:8985", "mini.tail1.ts.net", "studio.example:1", "LOCALHOST"] {
            assert!(host_allowed(own, &extra), "{own}");
        }
        for other in
            ["", "evil.example", "localhost.evil.example", "a@localhost", "localhost/x", "localhost:x", "ts.net"]
        {
            assert!(!host_allowed(other, &extra), "{other}");
        }
    }

    #[test]
    fn a_page_of_another_site_is_told_apart() {
        let (own, phone) = ("localhost:8985", "mini.tail1.ts.net");
        assert!(!cross_site("", own, None, None));
        assert!(!cross_site("http://localhost:8985", own, None, None));
        assert!(!cross_site("https://mini.tail1.ts.net", phone, Some(phone), Some("https")));
        assert!(!cross_site(
            "https://mini.tail1.ts.net",
            "127.0.0.1:8985",
            Some("mini.tail1.ts.net:443"),
            Some("https")
        ));
        assert!(!cross_site("https://mini.tail1.ts.net:8985", "mini.tail1.ts.net:8985", None, Some("https")));
        assert!(cross_site("null", own, None, None));
        assert!(cross_site("https://evil.example", own, None, None));
        assert!(cross_site("http://localhost:9999", own, None, None));
        assert!(cross_site("http://mini.tail1.ts.net", phone, Some(phone), Some("https")));
        assert!(cross_site("https://mini.tail1.ts.net", "mini.tail1.ts.net:8985", None, Some("https")));
    }

    #[test]
    fn a_query_is_read() {
        let asked = parse(b"GET /a/b?skip=x%2Cy+z&aside=1&empty= HTTP/1.1\r\nHost: localhost\r\n\r\n").unwrap();
        assert_eq!((asked.path.as_str(), asked.query["skip"].as_str(), asked.query.len()), ("/a/b", "x,y z", 2));
        assert!(parse(b"GET http://x/ HTTP/1.1\r\n\r\n").is_none() && parse(b"nonsense\r\n\r\n").is_none());
        // Fragment without query must be stripped from path
        let frag = parse(b"GET /a/b#section HTTP/1.1\r\nHost: localhost\r\n\r\n").unwrap();
        assert_eq!(frag.path, "/a/b");
        assert!(frag.query.is_empty());
        // Extra trailing token on request line must be rejected
        assert!(parse(b"GET /a/b HTTP/1.1 EXTRA\r\nHost: localhost\r\n\r\n").is_none());
    }

    #[test]
    fn bearer_token_and_owner_matching() {
        assert_eq!(extract_bearer_token("Bearer abc123"), Some("abc123"));
        assert_eq!(extract_bearer_token("bearer   tok  "), Some("tok"));
        assert_eq!(extract_bearer_token("Basic abc123"), None);
        assert_eq!(extract_bearer_token("Bearer   "), None);
        assert_eq!(extract_bearer_token(""), None);

        let known = vec![
            ("agent", "secret-agent\n".to_owned()),
            ("cli", "secret-cli".to_owned()),
            ("empty", "".to_owned()),
        ];
        assert_eq!(match_token_owner("secret-agent", &known), Some("agent"));
        assert_eq!(match_token_owner("secret-cli", &known), Some("cli"));
        assert_eq!(match_token_owner("", &known), None);
        assert_eq!(match_token_owner("wrong", &known), None);
    }

    #[test]
    fn host_list_and_mount_matching() {
        assert_eq!(parse_host_list(" a.local , , b.local "), vec!["a.local", "b.local"]);
        assert!(parse_host_list(" , ").is_empty());

        let mounts = vec![("/api", "api"), ("/api/v2", "v2")];
        let home = "home";
        assert_eq!(match_mount(&mounts, Some(&home), "/"), Some((&"home", String::new())));
        assert_eq!(match_mount(&mounts, Some(&home), "/api/v2/items/"), Some((&"v2", "/items".to_owned())));
        assert_eq!(match_mount(&mounts, Some(&home), "/api/other"), Some((&"api", "/other".to_owned())));
        assert_eq!(match_mount(&mounts, Some(&home), "/apix"), None);
    }

    #[test]
    fn content_length_reply_and_proxy_head() {
        assert_eq!(parse_content_length(None, None).ok(), Some(0));
        assert_eq!(parse_content_length(None, Some("42")).ok(), Some(42));
        assert_eq!(parse_content_length(Some("chunked"), Some("5")).err().map(|r| r.code), Some(411));
        assert_eq!(parse_content_length(None, Some("nope")).err().map(|r| r.code), Some(400));
        assert_eq!(parse_content_length(None, Some(&(MOST + 1).to_string())).err().map(|r| r.code), Some(413));

        // CRLF injection in Location header must be stripped
        let reply = Reply::go_to("/next\r\nSet-Cookie: evil=1");
        let bytes = format_reply_bytes(&reply, true);
        let text = String::from_utf8(bytes).unwrap();
        assert!(text.starts_with("HTTP/1.1 302 Found\r\n"));
        assert!(!text.contains("\r\nSet-Cookie: evil=1"));
        assert!(text.contains("Location: /nextSet-Cookie: evil=1\r\n"));

        // HEAD response omits body bytes while preserving Content-Length
        let ok = Reply::new(200, "hello", "text/plain");
        let head_only = String::from_utf8(format_reply_bytes(&ok, false)).unwrap();
        assert!(head_only.contains("Content-Length: 5\r\n"));
        assert!(head_only.ends_with("\r\n\r\n"));

        // Proxy header rewrite strips Connection and Keep-Alive
        let rewritten = rewrite_proxy_head(
            b"GET /x HTTP/1.1\r\nHost: localhost\r\nConnection: keep-alive\r\nKeep-Alive: timeout=5\r\nX-Test: 1\r\n\r\n",
        );
        assert!(rewritten.contains("Host: localhost\r\n"));
        assert!(rewritten.contains("X-Test: 1\r\n"));
        assert!(!rewritten.to_lowercase().contains("keep-alive"));
        assert!(rewritten.ends_with("\r\nConnection: close\r\n\r\n"));
    }

    struct Rng(u64);

    impl Rng {
        fn new(seed: u64) -> Self {
            Self(seed)
        }
        fn next_u64(&mut self) -> u64 {
            let mut x = self.0;
            x ^= x << 13;
            x ^= x >> 7;
            x ^= x << 17;
            self.0 = x;
            x
        }
        fn range(&mut self, max: usize) -> usize {
            if max == 0 { 0 } else { (self.next_u64() as usize) % max }
        }
        fn coin(&mut self) -> bool {
            self.next_u64() & 1 == 1
        }
        fn text(&mut self, max_len: usize) -> String {
            const ALPHABET: &[u8] = b"abcABC0123456789/ ?#&=%+:,.\r\n\t-_[]:";
            let len = self.range(max_len + 1);
            (0..len).map(|_| ALPHABET[self.range(ALPHABET.len())] as char).collect()
        }
    }

    #[test]
    fn fuzz_web_pure_core() {
        let mut rng = Rng::new(0x7765_625f_6675_7a7a);
        let mounts = vec![("/a", 1usize), ("/a/b", 2usize), ("/status", 3usize)];
        let home = 0usize;

        for _ in 0..1000 {
            let s1 = rng.text(48);
            let s2 = rng.text(48);

            // Bearer token & constant-time comparison
            let _ = same(&s1, &s2);
            assert!(!same(&s1, ""));
            if let Some(tok) = extract_bearer_token(&s1) {
                assert!(!tok.is_empty());
                assert_eq!(tok, tok.trim());
            }
            let known = vec![("agent", s1.clone()), ("cli", s2.clone())];
            let owner = match_token_owner(&s1, &known);
            if !s1.trim().is_empty() && s1 == s1.trim() {
                assert!(owner.is_some());
            }

            // Host parsing & cross-site checks
            let hosts = parse_host_list(&s1);
            assert!(hosts.iter().all(|h| !h.is_empty() && h == h.trim()));
            let _ = split_host(&s1);
            let _ = host_allowed(&s1, &hosts);
            let _ = cross_site(&s1, &s2, Some(&s1), Some(&s2));
            assert!(!cross_site("", &s2, None, None));

            // Mount matching
            let path = format!("/{}", s1.replace(' ', ""));
            if let Some((_, rest)) = match_mount(&mounts, Some(&home), &path) {
                assert!(!rest.ends_with('/'));
            }

            // Request parsing & percent-decoding
            let _ = plain(&s1);
            let raw_req = format!("GET /{} HTTP/1.1\r\nHost: localhost\r\n\r\n", s1.replace(['\r', '\n', ' '], ""));
            if let Some(req) = parse(raw_req.as_bytes()) {
                assert!(req.path.starts_with('/'));
                assert!(!req.path.contains('#'));
                assert!(!req.path.contains('?'));
            }
            let _ = parse(s1.as_bytes());

            // Content-Length validation
            let te = rng.coin().then_some(s1.as_str());
            let cl = rng.coin().then_some(s2.as_str());
            match parse_content_length(te, cl) {
                Ok(n) => assert!(n <= MOST),
                Err(r) => assert!(matches!(r.code, 400 | 411 | 413)),
            }

            // Reply formatting (never injects CR/LF via extra headers)
            let code = rng.range(600) as u16;
            assert!(!status_reason(code).is_empty());
            let reply = Reply::go_to(&s1);
            let formatted = format_reply_bytes(&reply, rng.coin());
            let head_end = formatted.windows(4).position(|w| w == b"\r\n\r\n").unwrap();
            let head_str = std::str::from_utf8(&formatted[..head_end]).unwrap();
            // Exactly 6 header lines: status + 4 standard headers + Location
            assert_eq!(head_str.split("\r\n").count(), 6);

            // Proxy head rewriting
            let rewritten = rewrite_proxy_head(s1.as_bytes());
            assert!(rewritten.ends_with("\r\nConnection: close\r\n\r\n"));
        }
    }
}
