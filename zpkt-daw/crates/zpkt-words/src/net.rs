//! Asking a server on this machine, the edit model's: one question, one answer, and the line is closed.

use std::io::{Read, Write};
use std::net::{TcpStream, ToSocketAddrs};
use std::time::{Duration, Instant};

const MOST: u64 = 64 << 20;

/// Parses an `http://host[:port][/path]` URL into `(host, path, host_with_port)`.
fn parse_http_url(url: &str) -> Result<(&str, &str, String), String> {
    let rest = url.strip_prefix("http://").ok_or_else(|| format!("{url} does not begin with http://"))?;
    let (host, path) = rest.find('/').map_or((rest, "/"), |at| rest.split_at(at));
    if host.is_empty() || host.contains([' ', '\r', '\n']) || path.contains([' ', '\r', '\n']) {
        return Err(format!("{url} is not a valid http URL"));
    }
    let named = host.rsplit_once(':').is_some_and(|(_, port)| port.parse::<u16>().is_ok());
    let door = if named { host.to_owned() } else { format!("{host}:80") };
    Ok((host, path, door))
}

/// Formats an HTTP/1.0 GET or POST request (with optional JSON body).
fn build_http_request(host: &str, path: &str, body: Option<&str>) -> Vec<u8> {
    let mut head = format!("{} {path} HTTP/1.0\r\nHost: {host}\r\n", if body.is_some() { "POST" } else { "GET" });
    if let Some(body) = body {
        head += &format!("Content-Type: application/json\r\nContent-Length: {}\r\n", body.len());
    }
    format!("{head}\r\n{}", body.unwrap_or("")).into_bytes()
}

/// Parses a raw HTTP response, validating a 2xx status and decoding chunked bodies when signaled.
fn parse_http_response(got: &[u8]) -> Result<Vec<u8>, String> {
    let end = head_of(got).ok_or("Remote end closed connection without response")?;
    let head = String::from_utf8_lossy(&got[..end]);
    let first = head.lines().next().unwrap_or("");
    let code = first.split_whitespace().nth(1).unwrap_or("");
    if !code.starts_with('2') {
        return Err(format!("HTTP Error {code}: {}", first.splitn(3, ' ').nth(2).unwrap_or("")));
    }
    let body = &got[end + 4..];
    if field(&head, "transfer-encoding").is_some_and(|how| how.contains("chunked")) {
        pieces(body)
    } else {
        Ok(body.to_vec())
    }
}

/// Ask `url` (http only) and answer the body of a good answer. `body`: some JSON to send; without it, it only looks.
pub fn ask(url: &str, body: Option<&str>, timeout: Duration) -> Result<Vec<u8>, String> {
    let ends = Instant::now() + timeout;
    let left = || ends.checked_duration_since(Instant::now()).filter(|t| !t.is_zero()).ok_or("timed out");
    let (host, path, door) = parse_http_url(url)?;
    let mut line = None;
    let mut why = format!("{host} is no address");
    for at in door.to_socket_addrs().map_err(|why| why.to_string())? {
        match TcpStream::connect_timeout(&at, left()?) {
            Ok(open) => {
                line = Some(open);
                break;
            }
            Err(no) => why = no.to_string(),
        }
    }
    let mut line = line.ok_or(why)?;
    // HTTP/1.0: the answer comes in one piece, and the line is closed after it
    let request = build_http_request(host, path, body);
    let trouble = |why: std::io::Error| match why.kind() {
        std::io::ErrorKind::WouldBlock | std::io::ErrorKind::TimedOut => "timed out".to_owned(),
        _ => why.to_string(),
    };
    line.set_write_timeout(Some(left()?)).map_err(trouble)?;
    line.write_all(&request).map_err(trouble)?;
    let (mut got, mut some) = (Vec::new(), [0; 16384]);
    loop {
        line.set_read_timeout(Some(left()?)).map_err(trouble)?;
        match line.read(&mut some).map_err(trouble)? {
            0 => break,
            n => got.extend_from_slice(&some[..n]),
        }
        if whole(&got) || got.len() as u64 > MOST {
            break;
        }
    }
    parse_http_response(&got)
}

fn head_of(got: &[u8]) -> Option<usize> {
    got.windows(4).position(|four| four == b"\r\n\r\n")
}

fn field(head: &str, name: &str) -> Option<String> {
    let rows = head.lines().skip(1).filter_map(|line| line.split_once(':'));
    rows.filter(|(key, _)| key.trim().eq_ignore_ascii_case(name)).map(|(_, value)| value.trim().to_lowercase()).next()
}

/// Is all of it there? A server that keeps the line open says how long its answer is.
fn whole(got: &[u8]) -> bool {
    let Some(end) = head_of(got) else { return false };
    let head = String::from_utf8_lossy(&got[..end]);
    if field(&head, "transfer-encoding").is_some_and(|how| how.contains("chunked")) {
        return got.ends_with(b"0\r\n\r\n");
    }
    field(&head, "content-length")
        .and_then(|n| n.parse::<usize>().ok())
        .and_then(|n| end.checked_add(4)?.checked_add(n))
        .is_some_and(|total| got.len() >= total)
}

/// A body that came in chunks.
fn pieces(mut body: &[u8]) -> Result<Vec<u8>, String> {
    let (mut out, wrong) = (Vec::new(), "its answer is cut off");
    loop {
        let end = body.windows(2).position(|two| two == b"\r\n").ok_or(wrong)?;
        let size = std::str::from_utf8(&body[..end]).unwrap_or("").split(';').next().unwrap_or("");
        let size = usize::from_str_radix(size.trim(), 16).map_err(|_| wrong)?;
        if size == 0 {
            return Ok(out);
        }
        let data_start = end.checked_add(2).ok_or(wrong)?;
        let data_end = data_start.checked_add(size).ok_or(wrong)?;
        let next_start = data_end.checked_add(2).ok_or(wrong)?;
        out.extend_from_slice(body.get(data_start..data_end).ok_or(wrong)?);
        if body.get(data_end..next_start) != Some(b"\r\n") {
            return Err(wrong.to_owned());
        }
        body = body.get(next_start..).ok_or(wrong)?;
    }
}

#[cfg(test)]
mod tests {
    use std::net::TcpListener;

    use super::*;

    fn answered(answer: &'static str) -> Result<Vec<u8>, String> {
        let door = TcpListener::bind("127.0.0.1:0").unwrap();
        let url = format!("http://{}/props", door.local_addr().unwrap());
        let there = std::thread::spawn(move || {
            let mut line = door.accept().unwrap().0;
            let _ = line.read(&mut [0; 1024]);
            line.write_all(answer.as_bytes()).unwrap();
            std::thread::sleep(Duration::from_millis(300)); // it does not close the line by itself
        });
        let got = ask(&url, None, Duration::from_secs(5));
        there.join().unwrap();
        got
    }

    #[test]
    fn an_answer_is_read_in_one_piece_and_in_several() {
        assert_eq!(answered("HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}").unwrap(), b"{}");
        let chunks = "HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n3\r\nabc\r\n2\r\nde\r\n0\r\n\r\n";
        assert_eq!(answered(chunks).unwrap(), b"abcde");
        assert_eq!(
            answered("HTTP/1.1 503 Loading\r\nContent-Length: 0\r\n\r\n").unwrap_err(),
            "HTTP Error 503: Loading"
        );
    }

    #[test]
    fn nobody_there_is_said() {
        assert!(ask("http://127.0.0.1:9/props", None, Duration::from_secs(1)).is_err());
        assert!(ask("https://127.0.0.1/props", None, Duration::from_secs(1)).is_err());
    }

    #[test]
    fn url_request_and_response_edge_cases() {
        assert_eq!(
            parse_http_url("http://localhost:8080/props").unwrap(),
            ("localhost:8080", "/props", "localhost:8080".into())
        );
        assert_eq!(parse_http_url("http://localhost").unwrap(), ("localhost", "/", "localhost:80".into()));
        assert!(parse_http_url("http:///props").is_err());
        assert!(parse_http_url("https://localhost/props").is_err());
        assert!(parse_http_url("http://localhost/a b").is_err());

        let get_req = String::from_utf8(build_http_request("localhost", "/p", None)).unwrap();
        assert_eq!(get_req, "GET /p HTTP/1.0\r\nHost: localhost\r\n\r\n");
        let post_req = String::from_utf8(build_http_request("localhost", "/p", Some("{}"))).unwrap();
        assert!(post_req.starts_with(
            "POST /p HTTP/1.0\r\nHost: localhost\r\nContent-Type: application/json\r\nContent-Length: 2\r\n\r\n{}"
        ));

        // Overflowing Content-Length and chunk sizes must not panic
        assert!(!whole(b"HTTP/1.1 200 OK\r\nContent-Length: 18446744073709551615\r\n\r\nabc"));
        assert!(pieces(b"ffffffffffffffff\r\nabc\r\n0\r\n\r\n").is_err());
        // Missing CRLF after chunk payload must be rejected
        assert!(pieces(b"3\r\nabcXX0\r\n\r\n").is_err());
        assert_eq!(
            parse_http_response(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n3\r\nabc\r\n0\r\n\r\n")
                .unwrap(),
            b"abc"
        );
        assert_eq!(parse_http_response(b"HTTP/1.1 503 Loading\r\n\r\n").unwrap_err(), "HTTP Error 503: Loading");
    }

    struct Rng(u64);
    impl Rng {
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
        fn text(&mut self, max_len: usize) -> String {
            const ALPHABET: &[u8] = b"0123456789abcdefABCDEF/:; \r\nHTTP.-_";
            let len = self.range(max_len + 1);
            (0..len).map(|_| ALPHABET[self.range(ALPHABET.len())] as char).collect()
        }
    }

    #[test]
    fn fuzz_net_pure_core() {
        let mut rng = Rng(0x6e65_745f_6675_7a7a);
        for _ in 0..1000 {
            let s1 = rng.text(64);
            let s2 = rng.text(64);

            if let Ok((host, path, door)) = parse_http_url(&s1) {
                assert!(!host.is_empty());
                assert!(path.starts_with('/'));
                assert!(door.contains(':'));
                let req = build_http_request(host, path, (!s2.is_empty()).then_some(s2.as_str()));
                assert!(head_of(&req).is_some());
            }

            let _ = head_of(s1.as_bytes());
            let _ = field(&s1, "content-length");
            let _ = whole(s1.as_bytes());
            let _ = pieces(s1.as_bytes());
            let _ = parse_http_response(s1.as_bytes());

            // Valid chunked encoding round-trips cleanly
            let payload = s2.as_bytes();
            let mut encoded = format!("{:x}\r\n", payload.len()).into_bytes();
            encoded.extend_from_slice(payload);
            encoded.extend_from_slice(b"\r\n0\r\n\r\n");
            if !payload.is_empty() {
                assert_eq!(pieces(&encoded).unwrap(), payload);
            }
        }
    }
}
