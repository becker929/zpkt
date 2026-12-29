//! How much memory of this machine nobody uses, as Activity Monitor counts it. What is held of a song goes by it: a
//! machine that starts to swap loses more time than any open plug-in saves.

use std::process::Command;
use std::sync::Mutex;
use std::time::{Duration, Instant};

/// Asked again this soon, it is the same answer.
pub const FRESH: Duration = Duration::from_millis(500);

static LAST: Mutex<Option<(Instant, u64)>> = Mutex::new(None);

pub fn total() -> u64 {
    // SAFETY: it only answers numbers.
    let [page, pages] = [libc::_SC_PAGESIZE, libc::_SC_PHYS_PAGES].map(|what| unsafe { libc::sysconf(what) });
    page.max(0) as u64 * pages.max(0) as u64
}

/// Bytes that a program may take without another one's being swapped or compressed. All of it where nobody says. An
/// answer is taken again while it is as young as `fresh`.
pub fn unused(fresh: Duration) -> u64 {
    let mut last = LAST.lock().unwrap_or_else(std::sync::PoisonError::into_inner);
    if let Some((at, found)) = *last
        && at.elapsed() <= fresh
    {
        return found;
    }
    let found = look();
    *last = Some((Instant::now(), found));
    found
}

fn look() -> u64 {
    if let Some(found) = std::fs::read_to_string("/proc/meminfo").ok().and_then(|said| available(&said)) {
        return found;
    }
    let said = Command::new("/usr/bin/vm_stat").output().ok().filter(|ran| ran.status.success());
    let used = said.and_then(|ran| in_use(&String::from_utf8_lossy(&ran.stdout)));
    total().saturating_sub(used.unwrap_or(0))
}

/// What Linux's `/proc/meminfo` says that a new program could have.
fn available(said: &str) -> Option<u64> {
    let row = said.lines().find_map(|line| line.strip_prefix("MemAvailable:"))?;
    row.trim().strip_suffix("kB")?.trim().parse::<u64>().ok().map(|kilo| 1024 * kilo)
}

/// What macOS's `vm_stat` says is in use: what programs hold and could not read again from a file, what the system has,
/// and what is compressed. The files that it remembers are not.
pub fn in_use(said: &str) -> Option<u64> {
    let page: u64 = said.split_once("page size of ")?.1.split(' ').next()?.parse().ok()?;
    let count = |name: &str| -> Option<u64> {
        let row =
            said.lines().find_map(|line| line.split_once(':').filter(|row| row.0.trim_matches([' ', '"']) == name))?;
        row.1.trim().trim_end_matches('.').parse().ok()
    };
    let held = count("Anonymous pages")?.saturating_sub(count("Pages purgeable")?);
    Some(page * (held + count("Pages wired down")? + count("Pages occupied by compressor")?))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn what_macos_counts_as_used() {
        let said = "Mach Virtual Memory Statistics: (page size of 16384 bytes)\n\
                    Pages free:                               10000.\n\
                    Pages wired down:                           300.\n\
                    Pages purgeable:                             20.\n\
                    \"Translation faults\":                 99999999.\n\
                    Anonymous pages:                           1020.\n\
                    Pages occupied by compressor:                 7.\n";
        assert_eq!(in_use(said), Some(16384 * (1000 + 300 + 7)));
        assert_eq!(in_use("nothing"), None);
    }

    #[test]
    fn some_is_unused_and_not_more_than_there_is() {
        assert!((1..=total()).contains(&unused(FRESH)));
    }
}
