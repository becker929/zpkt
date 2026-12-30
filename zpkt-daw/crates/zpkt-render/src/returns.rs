//! A return that plays into a track, not into the main, arrives there late (`zpkt.daw.returns`). How late was measured
//! in Live once and stays in the project.

use zpkt_base::project::{get, id};
use zpkt_base::{Project, Value};
use zpkt_project::names;

/// How many samples late the return is where it plays, if that was measured for the set as it is.
pub fn known(project: &Project, ret: &Value, rate: u32) -> Option<i64> {
    let late = project.data.get("late").filter(|late| zpkt_base::project::truthy(late))?;
    if late.get("key").is_some_and(|held| held.as_str() != Some(&names::delays_of(project))) {
        return None;
    }
    let found = get(get(late, &id(ret).to_string()), &rate.to_string());
    found.as_i64().or_else(|| found.as_f64().map(|samples| samples as i64))
}
