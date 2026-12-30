//! What zpkt daw knows of a song: a Live set read into a project, edits, stand-ins for Live's devices, the plan of who
//! renders what, the records a render leaves, and the commands that answer from them.
//!
//! Each module is the Python one of its name (`src/zpkt/daw`). The files stay as Python writes them, to the letter.

pub mod args;
pub mod commands;
pub mod drumrack;
pub mod edits;
pub mod importer;
pub mod knobs;
pub mod lenient;
pub mod logbook;
pub mod names;
pub mod native;
pub mod near;
pub mod notes;
pub mod parts;
pub mod places;
pub mod py;
pub mod renders;
pub mod runs;
pub mod song;
pub mod substitute;
pub mod tidy;
pub mod time;
pub mod trust;
pub mod turns;
pub mod versions;
pub mod xml;

/// Edits as zpkt-words asks for them: a project's folder and data in, new data or a sentence out.
pub mod door {
    use std::path::Path;

    use zpkt_base::{Project, Result, Value};

    use crate::{edits, substitute};

    fn project(folder: &Path, data: &Value) -> Project {
        Project { dir: folder.to_owned(), data: data.clone() }
    }

    /// `edits.apply`.
    pub fn apply(folder: &Path, data: &Value, lines: &[String]) -> Result<Value> {
        Ok(edits::apply(&project(folder, data), lines)?.data)
    }

    /// `substitute.applied`; `log` hears which stand-ins could not be put in.
    pub fn applied(folder: &Path, data: &Value, log: &mut dyn FnMut(&str)) -> Result<Value> {
        let project = project(folder, data);
        Ok(substitute::applied(&project, log)?.unwrap_or(project).data)
    }

    /// `substitute.edited`.
    pub fn edited(folder: &Path, data: &Value, lines: &[String], log: &mut dyn FnMut(&str)) -> Result<Value> {
        Ok(substitute::edited(&project(folder, data), lines, log)?.data)
    }
}
