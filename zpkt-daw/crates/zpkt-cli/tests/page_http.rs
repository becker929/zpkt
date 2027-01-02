//! Pure-Rust end-to-end HTTP integration tests for `zpkt pages` (`/daw/chat`) — zero pytest.
//!
//! Spawns the real compiled `zpkt` binary on an ephemeral loopback port and exercises:
//! auth cookie + Origin enforcement, `/songs.json`, `/open`, `/whole`, `/save`, `/versions`,
//! deterministic `"cut bars 9 to 12"` A/B + pick + byte-exact undo.

use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::path::PathBuf;
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

use serde_json::{Value, json};
use zpkt_base::audio;
use zpkt_base::rig::Rig;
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
    panic!("zpkt pages did not listen on 127.0.0.1:{port} within 15s");
}

fn poll_job(port: u16, cookie: &str, job: i64) -> Vec<Value> {
    let mut from = 0usize;
    let mut all = Vec::new();
    let deadline = Instant::now() + Duration::from_secs(25);
    while Instant::now() < deadline {
        let rep = http(port, "GET", &format!("/daw/chat/news?job={job}&from={from}"), Some(cookie), None);
        assert_eq!(rep.status, 200, "news failed: {}", rep.body);
        let j = rep.json();
        if let Some(arr) = j["news"].as_array() {
            all.extend(arr.iter().cloned());
        }
        from = j["at"].as_u64().unwrap_or(from as u64) as usize;
        if j["done"].as_bool() == Some(true) {
            return all;
        }
    }
    panic!("job {job} did not finish within 25s");
}

fn build_test_rig(tag: &str) -> (Scratch, PathBuf, PathBuf, PathBuf, PathBuf) {
    let scratch = Scratch::new(tag).expect("scratch");
    let data = scratch.0.join("data");
    let projects = scratch.0.join("projects");
    let key = scratch.0.join("key.txt");
    let rig_path = scratch.0.join("rig.toml");
    std::fs::create_dir_all(&data).unwrap();
    std::fs::create_dir_all(&projects).unwrap();
    std::fs::write(&key, "sk-or-test-key-unused\n").unwrap();
    std::fs::write(
        &rig_path,
        format!(
            "data_dir = \"{}\"\nprojects_dir = \"{}\"\ndaw_chat = true\ndaw_chat_key = \"{}\"\ndaw_chat_claude = \"claude-sonnet-4-6\"\n",
            data.display(),
            projects.display(),
            key.display()
        ),
    )
    .unwrap();
    let home = scratch.0.to_string_lossy().into_owned();
    let rig_str = rig_path.to_string_lossy().into_owned();
    let rig = Rig::load(&|name| match name {
        "ZPKT_RIG_CONFIG" => Some(rig_str.clone()),
        "HOME" => Some(home.clone()),
        _ => None,
    })
    .unwrap();

    // Create and register a real 16-bar 120 BPM audio project with a non-silent WAV clip
    let song_dir = projects.join("demo");
    let mut proj = zpkt_project::song::new(&rig, "demo", 120.0, Some(16), Some(song_dir.clone())).unwrap();
    let wav_path = scratch.0.join("loop.wav");
    let frames = 44100 * 8; // 4 bars @ 120 BPM
    let side: Vec<f32> =
        (0..frames).map(|i| 0.3 * (2.0 * std::f32::consts::PI * 220.0 * i as f32 / 44100.0).sin()).collect();
    audio::write_wav(&wav_path, &[&side, &side], 44100).unwrap();

    let clips: Vec<Value> = [0.0, 16.0, 32.0, 48.0]
        .into_iter()
        .map(|start| {
            json!({
                "kind": "audio", "name": "Bass", "file": wav_path.to_string_lossy(),
                "start": start, "end": start + 16.0, "warped": false, "mode": 0,
                "from_s": 0.0, "to_s": 8.0, "gain": 1.0, "pitch": 0.0,
                "fade_in": 0.0, "fade_out": 0.0, "edge_in": true, "edge_out": true,
                "fades": true, "loop": false, "rel": 0.0, "bpm": null, "at_s": 0.0,
                "free": false, "stretchable": false, "plain": true,
            })
        })
        .collect();
    proj.data["tracks"] = json!([
        {
            "id": 1, "name": "Bass", "kind": "audio", "group": -1, "out": "main",
            "volume": 1.0, "pan": 0.0, "on": true, "sends": [], "clips": clips,
            "devices": [], "flags": [], "print": "Bass", "xml": proj.put(b"<Track/>").unwrap(),
        },
        {
            "id": 1000, "name": "Main", "kind": "main", "group": -1, "out": "main",
            "volume": 1.0, "pan": 0.0, "on": true, "sends": [], "clips": [],
            "devices": [], "flags": [], "print": "Main", "xml": proj.put(b"<Main/>").unwrap(),
        }
    ]);
    proj.save().unwrap();
    (scratch, rig_path, data, projects, song_dir.join("project.json"))
}

#[test]
fn chat_http_page_auth_versions_delete_time_and_undo() {
    let (_scratch, rig_path, data_dir, projects_dir, proj_path) = build_test_rig("chat_page_http");
    let probe = TcpListener::bind("127.0.0.1:0").expect("pick free port");
    let port = probe.local_addr().unwrap().port();
    drop(probe);

    let child = Command::new(env!("CARGO_BIN_EXE_zpkt"))
        .args(["pages", &port.to_string()])
        .env("ZPKT_RIG_CONFIG", &rig_path)
        .env("ZPKT_DATA_DIR", &data_dir)
        .env("ZPKT_PROJECTS_DIR", &projects_dir)
        .env("ZPKT_DAW_KEEP", "off")
        .env("ZPKT_DAW_RUST", "on")
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()
        .expect("spawn zpkt pages");
    let _guard = ChildGuard(child);

    // 1. GET /daw/chat serves HTML and issues page cookie
    let page = wait_ready(port);
    assert_eq!(page.status, 200);
    assert!(page.body.contains("id=\"tab-whole\""));
    let cookie = page.cookie().expect("Set-Cookie header");

    // 2. Unauthenticated POST to /open is rejected (401)
    let unauth = http(port, "POST", "/daw/chat/open", None, Some(&json!({"song": "demo"})));
    assert_eq!(unauth.status, 401);

    // 3. Authenticated /songs.json, /open, /whole
    let songs = http(port, "GET", "/daw/chat/songs.json", Some(&cookie), None);
    assert_eq!(songs.status, 200);
    assert_eq!(songs.json()["songs"], json!(["demo"]));

    let opened = http(port, "POST", "/daw/chat/open", Some(&cookie), Some(&json!({"song": "demo"})));
    assert_eq!(opened.status, 200);
    assert_eq!(opened.json()["song"]["bars"], 16);

    // 4. Save a version and verify /versions lists it
    let saved = http(port, "POST", "/daw/chat/save", Some(&cookie), Some(&json!({"song": "demo", "name": "v1"})));
    assert_eq!(saved.status, 200);
    let versions = http(port, "GET", "/daw/chat/versions?song=demo", Some(&cookie), None).json();
    assert_eq!(versions["versions"].as_array().unwrap().len(), 1);

    // 5. Deterministic "cut bars 9 to 12" offers 2 A/B options without hitting any model
    let original_bytes = std::fs::read(&proj_path).unwrap();
    let sent = http(
        port,
        "POST",
        "/daw/chat/send",
        Some(&cookie),
        Some(&json!({"song": "demo", "to": "deepseek", "text": "cut bars 9 to 12", "key": "tap-1", "here": {}})),
    );
    assert_eq!(sent.status, 200, "send failed: {}", sent.body);
    let sent_j = sent.json();
    let (job, turn_id) = (sent_j["job"].as_i64().unwrap(), sent_j["id"].as_i64().unwrap());
    let news = poll_job(port, &cookie, job);
    let last_take = news.iter().rev().find_map(|n| n.get("take")).expect("take in news");
    let keys = last_take["keys"].as_array().unwrap();
    assert_eq!(keys.len(), 3, "Now + A + B");
    assert!(!last_take.to_string().contains("/loop.wav"), "no raw paths in take");
    let first_key = keys[1]["key"].as_str().expect("first option key");

    // 6. Pick first option (delete_time) -> song shortens from 16 bars to 12 bars
    let kept = http(
        port,
        "POST",
        "/daw/chat/keep",
        Some(&cookie),
        Some(&json!({"song": "demo", "id": turn_id, "name": first_key, "heard": "", "key": "tap-2"})),
    );
    assert_eq!(kept.status, 200, "keep failed: {}", kept.body);
    let keep_news = poll_job(port, &cookie, kept.json()["job"].as_i64().unwrap());
    let whole_after = http(port, "GET", "/daw/chat/whole?song=demo&had=", Some(&cookie), None).json();
    assert_eq!(whole_after["bars"], 12, "keep_news={keep_news:?}, whole={whole_after}");

    // 7. Undo via "now" -> byte-exact restore back to 16 bars
    let undone = http(
        port,
        "POST",
        "/daw/chat/keep",
        Some(&cookie),
        Some(&json!({"song": "demo", "id": turn_id, "name": "now", "heard": "", "key": "tap-3"})),
    );
    assert_eq!(undone.status, 200);
    let _ = poll_job(port, &cookie, undone.json()["job"].as_i64().unwrap());
    assert_eq!(std::fs::read(&proj_path).unwrap(), original_bytes);

    // 8. Clicking Stop on a deterministic "zpkt" turn is a benign 200 (never 400 Bad Request)
    let stop_zpkt = http(
        port,
        "POST",
        "/daw/chat/stop",
        Some(&cookie),
        Some(&json!({"song": "demo", "id": turn_id, "to": "zpkt"})),
    );
    assert_eq!(stop_zpkt.status, 200, "stop zpkt should not 400: {}", stop_zpkt.body);

    // 9. HTML contains Options menu + Ontology/Alias elements; /open includes Smart & Slow + options
    assert!(page.body.contains("id=\"opts-btn\""));
    assert!(page.body.contains("id=\"options\""));
    assert!(page.body.contains("id=\"opt-smart-slow\""));
    assert!(page.body.contains("id=\"opt-ask-all\""));
    assert!(page.body.contains("id=\"aform\""));
    assert!(page.body.contains("id=\"alist\""));
    let opened_j = opened.json();
    assert_eq!(opened_j["options"]["cascade_smart_slow"], false);
    assert_eq!(opened_j["options"]["ask_all_tiers"], false);
    assert!(opened_j["models"].as_array().unwrap().iter().any(|m| m["key"] == "lightning" && m["name"] == "Lightning"));
    assert!(opened_j["models"].as_array().unwrap().iter().any(|m| m["key"] == "superfast" && m["name"] == "Superfast"));
    assert!(opened_j["models"].as_array().unwrap().iter().any(|m| m["key"] == "power" && m["name"] == "Power"));
    assert!(opened_j["models"].as_array().unwrap().iter().any(|m| m["key"] == "depth" && m["name"] == "Depth"));

    // 10. GET/POST /daw/chat/options persists live (patching one key preserves the other) and reflects in /open
    let opt0 = http(port, "GET", "/daw/chat/options", Some(&cookie), None);
    assert_eq!(opt0.status, 200);
    assert_eq!(opt0.json()["cascade_smart_slow"], false);
    assert_eq!(opt0.json()["ask_all_tiers"], false);
    let opt1 = http(port, "POST", "/daw/chat/options", Some(&cookie), Some(&json!({"cascade_smart_slow": true})));
    assert_eq!(opt1.status, 200, "POST /options failed: {}", opt1.body);
    assert_eq!(opt1.json()["cascade_smart_slow"], true);
    assert_eq!(opt1.json()["ask_all_tiers"], false);
    let opt2 = http(port, "POST", "/daw/chat/options", Some(&cookie), Some(&json!({"ask_all_tiers": true})));
    assert_eq!(opt2.status, 200, "POST /options ask_all_tiers failed: {}", opt2.body);
    assert_eq!(opt2.json()["cascade_smart_slow"], true, "patching ask_all_tiers must preserve cascade_smart_slow");
    assert_eq!(opt2.json()["ask_all_tiers"], true);
    let opt_read = http(port, "GET", "/daw/chat/options", Some(&cookie), None).json();
    assert_eq!(opt_read["cascade_smart_slow"], true);
    assert_eq!(opt_read["ask_all_tiers"], true);
    let opened2 = http(port, "POST", "/daw/chat/open", Some(&cookie), Some(&json!({"song": "demo"}))).json();
    assert_eq!(opened2["options"]["cascade_smart_slow"], true);
    assert_eq!(opened2["options"]["ask_all_tiers"], true);
    // Reset ask_all_tiers before deterministic alias/solo checks below, then test fan-out at step 13
    let opt3 = http(port, "POST", "/daw/chat/options", Some(&cookie), Some(&json!({"ask_all_tiers": false})));
    assert_eq!(opt3.status, 200);
    assert_eq!(opt3.json()["cascade_smart_slow"], true);
    assert_eq!(opt3.json()["ask_all_tiers"], false);

    // 11. GET/POST /daw/chat/aliases (global + song override + delete) + ontology table
    let al0 = http(port, "GET", "/daw/chat/aliases?song=demo", Some(&cookie), None);
    assert_eq!(al0.status, 200, "GET /aliases failed: {}", al0.body);
    assert_eq!(al0.json()["ontology"].as_array().unwrap().len(), 9);
    let al_g = http(
        port,
        "POST",
        "/daw/chat/aliases",
        Some(&cookie),
        Some(&json!({"song": "demo", "scope": "global", "alias": "checkpoint", "target": "snapshot"})),
    );
    assert_eq!(al_g.status, 200, "POST global alias failed: {}", al_g.body);
    assert_eq!(al_g.json()["global"]["checkpoint"], "snapshot");
    let al_g2 = http(
        port,
        "POST",
        "/daw/chat/aliases",
        Some(&cookie),
        Some(&json!({"song": "demo", "scope": "global", "alias": "boom", "target": "Global Kick"})),
    );
    assert_eq!(al_g2.status, 200);
    let al_s = http(
        port,
        "POST",
        "/daw/chat/aliases",
        Some(&cookie),
        Some(&json!({"song": "demo", "scope": "song", "alias": "boom", "target": "Bass"})),
    );
    assert_eq!(al_s.status, 200, "POST song alias failed: {}", al_s.body);
    assert_eq!(al_s.json()["effective"]["boom"], "Bass");

    // 12. Deterministic chat alias command + automatic alias expansion in `solo` (zero LLM calls!)
    let cmd_add = http(
        port,
        "POST",
        "/daw/chat/send",
        Some(&cookie),
        Some(
            &json!({"song": "demo", "to": "deepseek", "text": "alias 'lowend' = 'Bass'", "key": "tap-alias-1", "here": {}}),
        ),
    );
    assert_eq!(cmd_add.status, 200, "alias chat command failed: {}", cmd_add.body);
    let add_news = poll_job(port, &cookie, cmd_add.json()["job"].as_i64().unwrap());
    let add_take = add_news.iter().rev().find_map(|n| n.get("take")).expect("take for alias command");
    assert!(add_take["said"].as_str().unwrap_or("").contains("Saved song alias"), "{add_take}");

    let cmd_list = http(
        port,
        "POST",
        "/daw/chat/send",
        Some(&cookie),
        Some(&json!({"song": "demo", "to": "deepseek", "text": "show aliases", "key": "tap-alias-2", "here": {}})),
    );
    assert_eq!(cmd_list.status, 200);
    let list_news = poll_job(port, &cookie, cmd_list.json()["job"].as_i64().unwrap());
    let list_take = list_news.iter().rev().find_map(|n| n.get("take")).expect("take for show aliases");
    let list_said = list_take["said"].as_str().unwrap_or("");
    assert!(list_said.contains("lowend → Bass") && list_said.contains("ZPKT ontology"), "{list_take}");

    // Automatic alias expansion: "solo lowend" expands to "solo Bass" deterministically via zpkt
    let cmd_solo = http(
        port,
        "POST",
        "/daw/chat/send",
        Some(&cookie),
        Some(&json!({"song": "demo", "to": "deepseek", "text": "solo lowend", "key": "tap-alias-3", "here": {}})),
    );
    assert_eq!(cmd_solo.status, 200);
    let solo_news = poll_job(port, &cookie, cmd_solo.json()["job"].as_i64().unwrap());
    let solo_take = solo_news.iter().rev().find_map(|n| n.get("take")).expect("take for solo lowend");
    assert_eq!(solo_take["solo"], true, "expected alias expansion to solo Bass: {solo_take}");
    assert_eq!(solo_take["message"], "solo lowend");

    // Delete via HTTP API and verify gone
    let al_del = http(
        port,
        "POST",
        "/daw/chat/aliases",
        Some(&cookie),
        Some(&json!({"song": "demo", "scope": "song", "alias": "lowend", "remove": true})),
    );
    assert_eq!(al_del.status, 200);
    assert!(al_del.json()["song"].get("lowend").is_none());

    // 13. ask_all_tiers = true: deterministic local commands stay single-job, while model prompts fan out simultaneously
    let opt_all = http(port, "POST", "/daw/chat/options", Some(&cookie), Some(&json!({"ask_all_tiers": true})));
    assert_eq!(opt_all.status, 200);
    let local_all = http(
        port,
        "POST",
        "/daw/chat/send",
        Some(&cookie),
        Some(&json!({"song": "demo", "to": "deepseek", "text": "show aliases", "key": "tap-all-local", "here": {}})),
    );
    assert_eq!(local_all.status, 200);
    assert_eq!(
        local_all.json()["jobs"].as_array().unwrap().len(),
        1,
        "deterministic local command must not fan out: {}",
        local_all.body
    );
    let _ = poll_job(port, &cookie, local_all.json()["job"].as_i64().unwrap());

    // A real model prompt fans out to all enabled tiers (Superfast + Power + Depth in test rig, where Lightning isn't configured)
    let fanout = http(
        port,
        "POST",
        "/daw/chat/send",
        Some(&cookie),
        Some(
            &json!({"song": "demo", "to": "superfast", "text": "make the bass punchier", "key": "tap-all-fan", "here": {}}),
        ),
    );
    assert_eq!(fanout.status, 200, "fanout send failed: {}", fanout.body);
    let fan_j = fanout.json();
    let fan_jobs = fan_j["jobs"].as_array().expect("jobs array");
    let fan_tos: Vec<&str> = fan_jobs.iter().filter_map(|j| j["to"].as_str()).collect();
    assert_eq!(fan_tos, vec!["superfast", "power", "depth"], "expected parallel fanout to all enabled tiers: {fan_j}");
    // Idempotent retry with same tap key returns the exact same job ids without duplicating
    let retry = http(
        port,
        "POST",
        "/daw/chat/send",
        Some(&cookie),
        Some(
            &json!({"song": "demo", "to": "superfast", "text": "make the bass punchier", "key": "tap-all-fan", "here": {}}),
        ),
    );
    assert_eq!(retry.status, 200);
    assert_eq!(retry.json(), fan_j);
    // Stop all fanned-out jobs cleanly so test teardown is fast
    let fan_turn = fan_j["id"].as_i64().unwrap();
    for to in ["superfast", "power", "depth"] {
        let _ = http(
            port,
            "POST",
            "/daw/chat/stop",
            Some(&cookie),
            Some(&json!({"song": "demo", "id": fan_turn, "to": to})),
        );
    }
}
