//! A return that plays into a track, not into the main, arrives there late (`zpkt.daw.returns`). How late was measured
//! in Live once and stays in the project.

use zpkt_base::json::{PLAIN, Style, dumps};
use zpkt_base::project::{get, id, list, yes};
use zpkt_base::{Project, Value, sha};

/// Names the set as far as its delays go: every track's place and its devices as they were imported.
pub fn key(project: &Project) -> String {
    let rows = project.tracks().iter().map(|track| {
        let devices = list(track, "devices").iter().map(|device| {
            let named = if yes(device, "print") { get(device, "print") } else { get(device, "name") };
            Value::from(vec![get(device, "kind").clone(), named.clone()])
        });
        let its = ["id", "kind", "out", "group"].map(|name| get(track, name).clone());
        Value::from([its.to_vec(), vec![devices.collect()]].concat())
    });
    let mut name = sha(dumps(&rows.collect(), Style { sort_keys: true, ..PLAIN }).as_bytes());
    name.truncate(16);
    name
}

/// How many samples late the return is where it plays, if that was measured for the set as it is.
pub fn known(project: &Project, ret: &Value, rate: u32) -> Option<i64> {
    let late = project.data.get("late").filter(|late| zpkt_base::project::truthy(late))?;
    if late.get("key").is_some_and(|held| held.as_str() != Some(&key(project))) {
        return None;
    }
    let found = get(get(late, &id(ret).to_string()), &rate.to_string());
    found.as_i64().or_else(|| found.as_f64().map(|samples| samples as i64))
}
