//! `place FOLDER`: a JSON list of edits a line on standard input. It prints where the project with them sounds different
//! from the one before, as `zpkt.daw.first.place` says it.

use std::io::BufRead;

use zpkt_base::Project;
use zpkt_base::json::json;

fn main() {
    let folder = std::env::args().nth(1).expect("a folder");
    let mut before = Project::load(folder).expect("a project");
    let first = before.clone();
    for line in std::io::stdin().lock().lines() {
        let edits: Vec<String> = serde_json::from_str(&line.expect("a line")).expect("edits");
        let after = zpkt_project::edits::apply(&first, &edits).expect("edits that can be made");
        let found = zpkt_render::place::place(&before, &after).expect("a place");
        let said = found.map(|found| {
            let mut spans = found.spans.clone();
            spans.sort_by(|a, b| a.partial_cmp(b).expect("numbers"));
            json!([found.begin, found.end, found.everywhere, spans, zpkt_render::place::stretch(&found, None, None)])
        });
        println!("{}", json!(said));
        before = after;
    }
}
