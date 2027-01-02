//! Build-It queue for capability gaps surfaced by Depth (TMS).
//!
//! When Depth (TMS) answers with no edits because the requested action is not yet
//! possible in zpkt, it automatically records the gap in `<data_dir>/daw/chat/build-queue.jsonl`
//! with status `pending_approval` so the user can approve or dismiss it with one tap.

use std::fs::{self, OpenOptions};
use std::io::Write;
use std::time::{SystemTime, UNIX_EPOCH};

use serde_json::{Value, json};
use zpkt_base::rig::Rig;
use zpkt_words::rx;

use crate::Wrong;

const QUEUE_FILE: &str = "build-queue.jsonl";

fn queue_path(rig: &Rig) -> std::path::PathBuf {
    rig.home().join("chat").join(QUEUE_FILE)
}

fn append_json(path: &std::path::Path, item: &Value) -> Result<(), Wrong> {
    if let Some(parent) = path.parent() {
        fs::create_dir_all(parent).map_err(|why| Wrong::new(why.to_string()))?;
    }
    let mut file =
        OpenOptions::new().create(true).append(true).open(path).map_err(|why| Wrong::new(why.to_string()))?;
    writeln!(file, "{item}").map_err(|why| Wrong::new(why.to_string()))?;
    Ok(())
}

fn now_secs() -> f64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map_or(0.0, |d| d.as_secs_f64())
}

/// Returns true when a model's 0-edit reply indicates a capability gap rather than a normal question or confirmation.
pub fn is_capability_gap(said: &str) -> bool {
    let text = said.trim();
    if text.is_empty() {
        return false;
    }
    rx!(r"(?i)\b(?:can'?t|cannot|no edit for|not supported|doesn'?t support|unable to|not possible|impossible|doesn'?t have|no way to|cannot yet|can'?t yet|unsupported)\b")
        .has(text)
}

/// Reads all items in the Build-It queue (latest state per item id).
pub fn list(rig: &Rig) -> Vec<Value> {
    let path = queue_path(rig);
    let Ok(raw) = std::fs::read_to_string(&path) else {
        return Vec::new();
    };
    let mut items: Vec<Value> = Vec::new();
    for line in raw.lines().filter(|l| !l.trim().is_empty()) {
        let Ok(row) = serde_json::from_str::<Value>(line) else { continue };
        let Some(id) = row.get("id").and_then(Value::as_str) else { continue };
        if let Some(existing) = items.iter_mut().find(|x| x.get("id").and_then(Value::as_str) == Some(id)) {
            *existing = row;
        } else {
            items.push(row);
        }
    }
    items
}

/// Appends a new capability gap to the Build-It queue (deduped by song + turn_id).
pub fn enqueue(rig: &Rig, song: &str, turn_id: i64, message: &str, reason: &str) -> Result<Value, Wrong> {
    let existing = list(rig);
    if let Some(found) = existing.into_iter().find(|item| {
        item.get("song").and_then(Value::as_str) == Some(song)
            && item.get("turn_id").and_then(Value::as_i64) == Some(turn_id)
    }) {
        return Ok(found);
    }
    let ts = now_secs();
    let id = format!("bq-{turn_id}-{}", (ts * 1000.0) as u64);
    let item = json!({
        "id": id,
        "ts": ts,
        "song": song,
        "turn_id": turn_id,
        "message": message.trim(),
        "tier": "depth",
        "reason": reason.trim(),
        "status": "pending_approval",
    });
    let path = queue_path(rig);
    append_json(&path, &item)?;
    Ok(item)
}

/// Updates an item's status (`"approved"` or `"dismissed"`) and returns the updated item.
pub fn set_status(rig: &Rig, id: &str, action: &str) -> Result<Value, Wrong> {
    let status = match action {
        "approve" | "approved" => "approved",
        "dismiss" | "dismissed" => "dismissed",
        other => return Err(Wrong::new(format!("unknown build-queue action {other:?}"))),
    };
    let mut items = list(rig);
    let Some(mut item) = items.iter().find(|x| x.get("id").and_then(Value::as_str) == Some(id)).cloned() else {
        return Err(Wrong::new(format!("no build-queue item {id:?}")));
    };
    item["status"] = json!(status);
    item["updated_ts"] = json!(now_secs());
    let path = queue_path(rig);
    append_json(&path, &item)?;
    // Refresh in-memory list for callers if needed
    for slot in &mut items {
        if slot.get("id").and_then(Value::as_str) == Some(id) {
            *slot = item.clone();
        }
    }
    Ok(item)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn capability_gap_detection_and_approval_roundtrip() {
        assert!(is_capability_gap("I can't add tracks; there is no edit for that."));
        assert!(is_capability_gap("This is not supported yet."));
        assert!(!is_capability_gap("Which bars do you mean?"));
        assert!(!is_capability_gap(""));

        let dir = std::env::temp_dir().join(format!("zpkt-bq-test-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        let mut rig = Rig::now().unwrap();
        rig.data_dir = dir.clone();

        let item = enqueue(&rig, "Wooden RV heroine", 7, "Add sidechain ducking", "I can't add sidechain routing yet.")
            .unwrap();
        assert_eq!(item["status"], "pending_approval");
        let id = item["id"].as_str().unwrap().to_owned();

        // Duplicate enqueue for same song + turn_id returns the same item
        let dup = enqueue(&rig, "Wooden RV heroine", 7, "Add sidechain ducking", "I can't add sidechain routing yet.")
            .unwrap();
        assert_eq!(dup["id"], item["id"]);

        let approved = set_status(&rig, &id, "approve").unwrap();
        assert_eq!(approved["status"], "approved");

        let all = list(&rig);
        assert_eq!(all.len(), 1);
        assert_eq!(all[0]["status"], "approved");
        let _ = std::fs::remove_dir_all(&dir);
    }
}
