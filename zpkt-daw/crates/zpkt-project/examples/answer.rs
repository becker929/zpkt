//! For tests/daw/test_rust_project.py: one question of JSON a line, one answer of JSON a line. Each question names a
//! function and what it is given; the answer is `{"ok": ...}` or `{"no": "why not"}`.

use std::io::{BufRead, Write};
use std::path::Path;

use serde_json::{Value, json};
use zpkt_base::project::{list, text};
use zpkt_base::{Project, Result};
use zpkt_project::importer;

fn project(asked: &Value) -> Result<Project> {
    if asked["data"].is_object() {
        return Ok(Project { dir: text(asked, "dir").into(), data: asked["data"].clone() });
    }
    Project::load(text(asked, "dir"))
}

fn answer(asked: &Value) -> Result<Value> {
    let _lines: Vec<String> = list(asked, "lines").iter().map(|l| l.as_str().unwrap_or("").to_owned()).collect();
    Ok(match text(asked, "do") {
        "import" => {
            let name = asked["name"].as_str();
            importer::from_als(Path::new(text(asked, "als")), text(asked, "to"), name)?.data
        }
        "save" => project(asked)?.save()?.to_string_lossy().into(),
        "stable" => importer::stable(text(asked, "xml").as_bytes()).into(),
        other => return Err(format!("nothing is called {other}").into()),
    })
}

fn main() {
    let mut out = std::io::stdout();
    for line in std::io::stdin().lock().lines().map_while(std::result::Result::ok) {
        let asked: Value = serde_json::from_str(&line).expect("a question is JSON");
        let said = match answer(&asked) {
            Ok(made) => json!({ "ok": made }),
            Err(why) => json!({ "no": why.to_string() }),
        };
        let _ = writeln!(out, "{said}").and_then(|()| out.flush());
    }
}
