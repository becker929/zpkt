//! What zpkt daw knows of a song: a Live set read into a project, edits, stand-ins for Live's devices, the plan of who
//! renders what, the records a render leaves, and the commands that answer from them.
//!
//! Each module is the Python one of its name (`src/zpkt/daw`). The files stay as Python writes them, to the letter.

pub mod args;
pub mod commands;
pub mod drumrack;
pub mod edits;
pub mod importer;
pub mod lenient;
pub mod logbook;
pub mod native;
pub mod notes;
pub mod parts;
pub mod places;
pub mod py;
pub mod runs;
pub mod substitute;
pub mod tidy;
pub mod trust;
pub mod xml;
