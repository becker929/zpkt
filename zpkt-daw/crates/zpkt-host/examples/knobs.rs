//! What the knobs of a plug-in are: `knobs FILE.vst3 [NAME]`. A line for each: its number, name, what it shows, what it goes
//! from and to.

use zpkt_base::json::json;
use zpkt_base::project::{get, list, text};
use zpkt_base::scale::Scale;

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.first().is_some_and(|first| first == "--knobs") {
        let _ = zpkt_host::serve("--knobs", &zpkt_host::hosted::no_racks);
        return;
    }
    let kind = if args[0].ends_with(".vst3") { "vst3" } else { "vst2" };
    let device = json!({"kind": kind, "path": args[0], "name": args.get(1).map_or("", String::as_str)});
    let began = std::time::Instant::now();
    match zpkt_host::knobs::ask(&device, std::path::Path::new("/"), 44100, true) {
        Err(why) => println!("{}: {why}", args[0]),
        Ok(found) => {
            let knobs = list(&found, "knobs");
            let seconds = began.elapsed().as_secs_f64();
            println!("{} {}", args[0], found["agrees"]);
            println!("{}: {} knobs, {} less, {seconds:.2} s {}", args[0], knobs.len(), found["less"], found["seconds"]);
            for knob in knobs {
                let scale = Scale::from_json(get(knob, "scale"));
                let (name, group) = (text(knob, "name"), text(knob, "group"));
                println!("  {} {group}/{name}: {} ({})", knob["param"], text(knob, "shows"), scale.range());
            }
        }
    }
}
