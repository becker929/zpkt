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

/// Whose token of the app's an Authorization header carries.
fn whose_token(header: &str) -> Option<&'static str> {
    let (scheme, sent) = header.split_once(' ').unwrap_or((header, ""));
    if !scheme.eq_ignore_ascii_case("bearer") || sent.trim().is_empty() {
        return None;
    }
    let files =
        [("agent", "app-token-agent"), ("booth", "app-token-booth"), ("demo", "app-token-demo"), ("cli", "app-token")];
    let held = files.map(|(who, file)| (who, std::fs::read_to_string(config().join(file)).unwrap_or_default()));
    held.iter().filter(|(_, token)| same(sent.trim(), token.trim())).map(|(who, _)| *who).next_back()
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

impl Server {
    pub fn new(mounts: Vec<(&'static str, Mount)>, home: Option<Mount>, app: Option<Box<dyn App>>) -> Server {
        let hosts = std::env::var(HOSTS).unwrap_or_default();
        let hosts = hosts.split(',').map(str::trim).filter(|name| !name.is_empty()).map(str::to_owned).collect();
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
        if let Some(home) = self.home.as_ref().filter(|_| path == "/") {
            return Some((home, String::new()));
        }
        let rest = |prefix: &str| path.strip_prefix(prefix).filter(|rest| rest.is_empty() || rest.starts_with('/'));
        let hit = self.mounts.iter().filter_map(|(prefix, mount)| Some((prefix.len(), mount, rest(prefix)?)));
        hit.max_by_key(|(long, ..)| *long).map(|(_, mount, rest)| (mount, rest.trim_end_matches('/').to_owned()))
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
    if !version.starts_with("HTTP/1.") || !target.starts_with('/') {
        return None;
    }
    let headers =
        lines.map(|line| line.split_once(':').map(|(name, value)| (name.to_owned(), value.trim().to_owned())));
    let (path, query) = target.split('#').next()?.split_once('?').unwrap_or((target, ""));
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

fn read_body(asked: &Request, line: &mut TcpStream, begun: Vec<u8>) -> Result<Vec<u8>, Reply> {
    if asked.header("Transfer-Encoding").is_some() {
        return Err(Reply::error(411, "say how long the body is"));
    }
    let long = asked.header("Content-Length").map_or(Ok(0), str::parse::<usize>);
    let long = long.map_err(|_| Reply::error(400, "Content-Length is not a number"))?;
    if long > MOST {
        return Err(Reply::error(413, "the body is over 16 MB"));
    }
    let mut body = begun;
    body.truncate(long);
    let left = (long - body.len()) as u64;
    match line.take(left).read_to_end(&mut body) {
        Ok(n) if n as u64 == left => Ok(body),
        _ => Err(Reply::error(400, "the body is cut off")),
    }
}

fn send(line: &mut TcpStream, reply: &Reply, with_body: bool) {
    let said = match reply.code {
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
    };
    let mut head = format!(
        "HTTP/1.1 {} {said}\r\nContent-Type: {}\r\nContent-Length: {}\r\nCache-Control: {}\r\nConnection: close\r\n",
        reply.code,
        reply.kind,
        reply.body.len(),
        reply.cache
    );
    for (name, value) in &reply.more {
        head += &format!("{name}: {value}\r\n");
    }
    head += "\r\n";
    let mut all = head.into_bytes();
    if with_body {
        all.extend_from_slice(&reply.body);
    }
    // The page may have gone: a reload in the middle of an answer.
    let _ = line.write_all(&all).and_then(|()| line.shutdown(Shutdown::Write));
    // What is still on its way is read before the line closes, or the page would lose its answer too.
    let _ = line.set_read_timeout(Some(Duration::from_millis(500)));
    let _ = std::io::copy(&mut line.take(MOST as u64), &mut std::io::sink());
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
    let head = String::from_utf8_lossy(head);
    let kept = head.trim_end().split("\r\n").filter(|one| {
        let name = one.split(':').next().unwrap_or("");
        !name.eq_ignore_ascii_case("connection") && !name.eq_ignore_ascii_case("keep-alive")
    });
    let head = kept.collect::<Vec<_>>().join("\r\n") + "\r\nConnection: close\r\n\r\n";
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
    }
}
