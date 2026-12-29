use serde_json::Value;
use crate::{No, Project, say::Model};
pub const FIRST: &str = "x";
pub struct Reading;
pub fn understood(_: &Project, _: &str, _: Model) -> Result<Reading, No> { todo!() }
pub fn or_nothing(_: &Reading) -> Result<Vec<String>, No> { let _ = Value::Null; todo!() }
