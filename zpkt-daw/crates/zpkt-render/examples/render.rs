//! `render FOLDER START END TRACK...`: a project without plug-ins, made by Rust, to hold against what Python makes. It
//! prints every job by its fingerprint, and the files. `EDITS` in the environment is a JSON list of edits to make first.

use std::sync::Arc;

use zpkt_base::json::json;
use zpkt_base::{Project, Value, rig::Rig};
use zpkt_render::{Options, Render};

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args[0].starts_with("--") {
        zpkt_host::serve(&args[0], &zpkt_render::rack::open).expect("a line");
    }
    let mut project = Project::load(&args[0]).expect("a project");
    let edits = std::env::var("EDITS").ok().and_then(|text| serde_json::from_str::<Vec<String>>(&text).ok());
    if let Some(edits) = &edits {
        project = match zpkt_project::edits::apply(&project, edits) {
            Ok(edited) => edited,
            Err(why) => return println!("{}", json!({"refused": why.0})),
        };
    }
    let data = edits.map(|_| project.data.clone());
    let rig = Rig::now().expect("a rig");
    let beat = |text: &str| text.parse::<f64>().expect("a beat");
    let whole = std::env::var("RANGE").is_err();
    let options = Options { whole, log: Arc::new(|line| eprintln!("{line}")), ..Options::default() };
    let mut render = Render::new(project, &rig, beat(&args[1]), (args[2] != "end").then(|| beat(&args[2])), options)
        .expect("a render");
    let names: Vec<&str> = args[3..].iter().map(String::as_str).collect();
    let made = render.run(&names, false, &[]);
    let jobs: Value = render
        .jobs()
        .values()
        .map(|job| {
            let said = json!({"kind": job.kind.said(), "deps": job.deps, "track": job.track_name, "more": job.more});
            (job.fp.clone(), said)
        })
        .collect();
    let (files, why) = match made {
        Ok(made) => (made.files, String::new()),
        Err(why) => (Vec::new(), why.to_string()),
    };
    let files: Value = files.into_iter().map(|(name, file)| (name, json!(file.to_string_lossy()))).collect();
    println!("{}", json!({"jobs": jobs, "files": files, "error": why, "data": data}));
}
