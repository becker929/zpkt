//! Asking a server on this machine, the edit model's: one question, one answer, and the line is closed.

use std::io::{Read, Write};
use std::net::{TcpStream, ToSocketAddrs};
use std::time::{Duration, Instant};

const MOST: u64 = 64 << 20;

/// Ask `url` (http only) and answer the body of a good answer. `body`: some JSON to send; without it, it only looks.
pub fn ask(url: &str, body: Option<&str>, timeout: Duration) -> Result<Vec<u8>, String> {
    let ends = Instant::now() + timeout;
    let left = || ends.checked_duration_since(Instant::now()).filter(|t| !t.is_zero()).ok_or("timed out");
    let rest = url.strip_prefix("http://").ok_or_else(|| format!("{url} does not begin with http://"))?;
    let (host, path) = rest.find('/').map_or((rest, "/"), |at| rest.split_at(at));
    let named = host.rsplit_once(':').is_some_and(|(_, port)| port.parse::<u16>().is_ok());
    let door = if named { host.to_owned() } else { format!("{host}:80") };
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
    let mut head = format!("{} {path} HTTP/1.0\r\nHost: {host}\r\n", if body.is_some() { "POST" } else { "GET" });
    if let Some(body) = body {
        head += &format!("Content-Type: application/json\r\nContent-Length: {}\r\n", body.len());
    }
    let trouble = |why: std::io::Error| match why.kind() {
        std::io::ErrorKind::WouldBlock | std::io::ErrorKind::TimedOut => "timed out".to_owned(),
        _ => why.to_string(),
    };
    line.set_write_timeout(Some(left()?)).map_err(trouble)?;
    line.write_all(format!("{head}\r\n{}", body.unwrap_or("")).as_bytes()).map_err(trouble)?;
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
    let end = head_of(&got).ok_or("Remote end closed connection without response")?;
    let head = String::from_utf8_lossy(&got[..end]).into_owned();
    let first = head.lines().next().unwrap_or("");
    let code = first.split_whitespace().nth(1).unwrap_or("");
    if !code.starts_with('2') {
        return Err(format!("HTTP Error {code}: {}", first.splitn(3, ' ').nth(2).unwrap_or("")));
    }
    let body = got.split_off(end + 4);
    Ok(if field(&head, "transfer-encoding").is_some_and(|how| how.contains("chunked")) { pieces(&body)? } else { body })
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
    field(&head, "content-length").and_then(|n| n.parse::<usize>().ok()).is_some_and(|n| got.len() >= end + 4 + n)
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
        out.extend_from_slice(body.get(end + 2..end + 2 + size).ok_or(wrong)?);
        body = body.get(end + 4 + size..).ok_or(wrong)?;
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
}
