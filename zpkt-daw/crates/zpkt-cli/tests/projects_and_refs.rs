//! Pure-Rust end-to-end tests for creating projects from `/daw/chat/new` and reference comparison (zero pytest).

use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::path::Path;
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

use serde_json::{Value, json};
use zpkt_base::audio;
use zpkt_render::pool::Scratch;

struct ChildGuard(Child);

impl Drop for ChildGuard {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}

struct HttpReply {
    status: u16,
    headers: Vec<(String, String)>,
    body: String,
}

impl HttpReply {
    fn json(&self) -> Value {
        serde_json::from_str(&self.body).unwrap_or_else(|e| panic!("bad JSON ({}): {e}\n{}", self.status, self.body))
    }

    fn cookie(&self) -> Option<String> {
        self.headers.iter().find_map(|(k, v)| {
            k.eq_ignore_ascii_case("set-cookie").then(|| v.split(';').next().unwrap_or("").trim().to_owned())
        })
    }
}

fn http(port: u16, method: &str, path: &str, cookie: Option<&str>, body: Option<&Value>) -> HttpReply {
    let mut stream = TcpStream::connect(("127.0.0.1", port)).expect("connect loopback");
    stream.set_read_timeout(Some(Duration::from_secs(25))).unwrap();
    let payload = body.map(|v| serde_json::to_string(v).unwrap()).unwrap_or_default();
    let mut req = format!("{method} {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n");
    if let Some(c) = cookie {
        req.push_str(&format!("Cookie: {c}\r\n"));
    }
    if body.is_some() {
        req.push_str(&format!(
            "Origin: http://127.0.0.1:{port}\r\nContent-Type: application/json\r\nContent-Length: {}\r\n",
            payload.len()
        ));
    }
    req.push_str("\r\n");
    stream.write_all(req.as_bytes()).unwrap();
    if !payload.is_empty() {
        stream.write_all(payload.as_bytes()).unwrap();
    }
    let mut raw = Vec::new();
    stream.read_to_end(&mut raw).unwrap();
    let text = String::from_utf8_lossy(&raw);
    let (head, body_str) = text.split_once("\r\n\r\n").unwrap_or((&text, ""));
    let mut lines = head.lines();
    let status = lines.next().and_then(|l| l.split_whitespace().nth(1)).and_then(|s| s.parse().ok()).unwrap_or(0);
    let headers =
        lines.filter_map(|l| l.split_once(':').map(|(k, v)| (k.trim().to_owned(), v.trim().to_owned()))).collect();
    HttpReply { status, headers, body: body_str.to_owned() }
}

fn wait_ready(port: u16) -> HttpReply {
    let deadline = Instant::now() + Duration::from_secs(15);
    while Instant::now() < deadline {
        if TcpStream::connect(("127.0.0.1", port)).is_ok() {
            return http(port, "GET", "/daw/chat", None, None);
        }
        std::thread::sleep(Duration::from_millis(50));
    }
    panic!("zpkt pages did not start on :{port}");
}

fn poll_job(port: u16, cookie: &str, job: i64) -> Vec<Value> {
    let mut from = 0usize;
    let mut all = Vec::new();
    let deadline = Instant::now() + Duration::from_secs(25);
    while Instant::now() < deadline {
        let rep = http(port, "GET", &format!("/daw/chat/news?job={job}&from={from}"), Some(cookie), None);
        assert_eq!(rep.status, 200);
        let j = rep.json();
        if let Some(arr) = j["news"].as_array() {
            all.extend(arr.iter().cloned());
        }
        from = j["at"].as_u64().unwrap_or(from as u64) as usize;
        if j["done"].as_bool() == Some(true) {
            return all;
        }
    }
    panic!("job {job} timed out");
}

fn write_tone(path: &Path, freq: f32, seconds: f32) {
    let frames = (seconds * 44100.0) as usize;
    let side: Vec<f32> =
        (0..frames).map(|i| 0.35 * (2.0 * std::f32::consts::PI * freq * i as f32 / 44100.0).sin()).collect();
    audio::write_wav(path, &[&side, &side], 44100).unwrap();
}

#[test]
fn create_project_from_chat_and_compare_against_reference() {
    let scratch = Scratch::new("projects_and_refs").unwrap();
    let data = scratch.0.join("data");
    let sets = scratch.0.join("sets");
    let key = scratch.0.join("key.txt");
    let rig_path = scratch.0.join("rig.toml");
    std::fs::create_dir_all(&data).unwrap();
    std::fs::create_dir_all(&sets).unwrap();
    std::fs::write(&key, "sk-or-test-key-unused\n").unwrap();
    std::fs::write(
        &rig_path,
        format!(
            "data_dir = \"{}\"\nsets_dir = \"{}\"\ndaw_chat = true\ndaw_chat_key = \"{}\"\n",
            data.display(),
            sets.display(),
            key.display()
        ),
    )
    .unwrap();

    // Bright reference WAV (8 kHz air tone) vs bassy mix WAV (80 Hz tone)
    let ref_wav = scratch.0.join("bright_ref.wav");
    let mix_wav = scratch.0.join("bassy_mix.wav");
    write_tone(&ref_wav, 8000.0, 2.0);
    write_tone(&mix_wav, 80.0, 2.0);

    let probe = TcpListener::bind("127.0.0.1:0").unwrap();
    let port = probe.local_addr().unwrap().port();
    drop(probe);

    let child = Command::new(env!("CARGO_BIN_EXE_zpkt"))
        .args(["pages", &port.to_string()])
        .env("ZPKT_RIG_CONFIG", &rig_path)
        .env("ZPKT_DATA_DIR", &data)
        .env("ZPKT_SETS_DIR", &sets)
        .env("ZPKT_DAW_KEEP", "off")
        .env("ZPKT_DAW_RUST", "on")
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .unwrap();
    let _guard = ChildGuard(child);

    let page = wait_ready(port);
    let cookie = page.cookie().expect("cookie");

    // 1. Create a new project from scratch with the "electronic" starter template
    let created = http(
        port,
        "POST",
        "/daw/chat/new",
        Some(&cookie),
        Some(&json!({"name": "Fresh Track", "tempo": 130.0, "bars": 8, "starter": "electronic"})),
    );
    assert_eq!(created.status, 200, "create failed: {}", created.body);
    assert_eq!(created.json()["song"]["name"], "Fresh Track");
    assert_eq!(created.json()["song"]["bars"], 8);

    // Verify all 5 starter tracks + Main exist in /whole
    let whole = http(port, "GET", "/daw/chat/whole?song=Fresh%20Track&had=", Some(&cookie), None).json();
    let track_names: Vec<&str> =
        whole["tracks"].as_array().unwrap().iter().filter_map(|t| t["name"].as_str()).collect();
    assert!(track_names.contains(&"Kick") && track_names.contains(&"Bass") && track_names.contains(&"Lead"));

    // Place a bassy audio clip onto Kick so the song renders real non-silent low-end audio
    let proj_path = sets.join("daw").join("Fresh Track").join("project.json");
    let mut proj: Value = serde_json::from_str(&std::fs::read_to_string(&proj_path).unwrap()).unwrap();
    for trk in proj["tracks"].as_array_mut().unwrap() {
        if trk["name"] == "Kick" {
            trk["clips"] = json!([{
                "kind": "audio", "name": "BassLoop", "file": mix_wav.to_string_lossy(),
                "start": 0.0, "end": 4.0, "warped": false, "mode": 0,
                "from_s": 0.0, "to_s": 2.0, "gain": 1.0, "pitch": 0.0,
                "fade_in": 0.0, "fade_out": 0.0, "edge_in": false, "edge_out": false,
                "fades": false, "loop": false, "rel": 0.0, "bpm": null, "at_s": 0.0,
                "free": false, "stretchable": false, "plain": true,
            }]);
        }
    }
    std::fs::write(&proj_path, serde_json::to_string_pretty(&proj).unwrap()).unwrap();

    // 2. Reference is initially unattached
    let empty_ref = http(port, "GET", "/daw/chat/reference?song=Fresh%20Track", Some(&cookie), None).json();
    assert_eq!(empty_ref["attached"], false);

    // 3. Attach the bright reference file
    let attached = http(
        port,
        "POST",
        "/daw/chat/reference",
        Some(&cookie),
        Some(&json!({"song": "Fresh Track", "path": ref_wav.to_string_lossy()})),
    );
    assert_eq!(attached.status, 200, "attach failed: {}", attached.body);
    assert_eq!(attached.json()["attached"], true);
    assert_eq!(attached.json()["name"], "bright_ref.wav");

    // 4. Ask chat deterministically to compare against reference (zero model cost)
    let sent = http(
        port,
        "POST",
        "/daw/chat/send",
        Some(&cookie),
        Some(&json!({
            "song": "Fresh Track", "to": "deepseek",
            "text": "How does this compare to the reference?", "key": "ref-1", "here": {}
        })),
    );
    assert_eq!(sent.status, 200, "send failed: {}", sent.body);
    let news = poll_job(port, &cookie, sent.json()["job"].as_i64().unwrap());
    let last_take = news.iter().rev().find_map(|n| n.get("take")).expect("take");
    let said = last_take["said"].as_str().unwrap_or("");
    assert!(said.contains("bright_ref.wav"), "expected reference comparison summary, got: {said}");

    // 5. Clear reference
    let cleared =
        http(port, "POST", "/daw/chat/reference", Some(&cookie), Some(&json!({"song": "Fresh Track", "clear": true})));
    assert_eq!(cleared.status, 200);
    assert_eq!(cleared.json()["attached"], false);
}
