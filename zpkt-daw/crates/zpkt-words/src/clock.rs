//! The time, as Python writes it into the logs.

use std::time::{SystemTime, UNIX_EPOCH};

/// Seconds since 1970.
pub fn now() -> f64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map_or(0.0, |t| t.as_secs_f64())
}

/// A time on this machine's clock.
fn local(at: f64) -> libc::tm {
    let t = at as libc::time_t;
    // SAFETY: `tm` is plain numbers and a pointer that nobody reads here, and both pointers are good for the call.
    unsafe {
        let mut at: libc::tm = std::mem::zeroed();
        libc::localtime_r(&t, &mut at);
        at
    }
}

/// `time.strftime("%d %b %Y")` of a time on this machine's clock: "29 Dec 2026".
pub fn day(at: f64) -> String {
    const MONTHS: [&str; 12] = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
    let at = local(at);
    format!("{:02} {} {}", at.tm_mday, MONTHS[at.tm_mon.clamp(0, 11) as usize], at.tm_year + 1900)
}

/// `time.strftime("%Y-%m-%dT%H:%M:%S%z")`: now, on this machine's clock.
pub fn stamp() -> String {
    let at = local(now());
    let (away, sign) = (at.tm_gmtoff.abs() / 60, if at.tm_gmtoff < 0 { '-' } else { '+' });
    format!(
        "{:04}-{:02}-{:02}T{:02}:{:02}:{:02}{sign}{:02}{:02}",
        at.tm_year + 1900,
        at.tm_mon + 1,
        at.tm_mday,
        at.tm_hour,
        at.tm_min,
        at.tm_sec,
        away / 60,
        away % 60
    )
}

/// A time as a transcript has it: seconds, thousandths of one, or a date in words ("2026-12-28T20:15:00.123Z"). 0: none.
pub fn of(value: &serde_json::Value) -> f64 {
    if let Some(n) = value.as_f64() {
        return if n > 1e11 { n / 1000.0 } else { n };
    }
    value.as_str().and_then(of_text).unwrap_or(0.0)
}

fn of_text(text: &str) -> Option<f64> {
    let hit = crate::rx!(
        r"\A(\d{4})-(\d\d)-(\d\d)(?:[T ](\d\d):(\d\d)(?::(\d\d)(?:[.,](\d+))?)?)?(?:(Z)|([+-])(\d\d):?(\d\d)(?::?(\d\d))?)?\z"
    )
    .find(text)?;
    let n = |group: usize| hit.get(group).and_then(|digits| digits.parse::<i64>().ok()).unwrap_or(0);
    let (year, month, day) = (n(1), n(2), n(3));
    let fits = (1..=12).contains(&month) && (1..=days_in(year, month)).contains(&day) && year > 0;
    if !fits || n(4) > 23 || n(5) > 59 || n(6) > 59 {
        return None;
    }
    let part: f64 =
        hit.get(7).and_then(|digits| format!("0.{}", crate::py::first(digits, 6)).parse().ok()).unwrap_or(0.0);
    let whole = days(year, month, day) * 86400 + n(4) * 3600 + n(5) * 60 + n(6);
    let whole = match (hit.get(8), hit.get(9)) {
        (Some(_), _) => whole,
        (None, Some(sign)) => {
            let away = n(10) * 3600 + n(11) * 60 + n(12);
            if sign == "-" { whole + away } else { whole - away }
        }
        (None, None) => here(whole),
    };
    Some(whole as f64 + part)
}

/// The time at which this machine's clock shows what 1970's would show after so many seconds.
fn here(shown: i64) -> i64 {
    // SAFETY: as in `stamp`. `mktime` only reads and tidies the numbers that it is given.
    unsafe {
        let (mut at, shown): (libc::tm, _) = (std::mem::zeroed(), shown as libc::time_t);
        libc::gmtime_r(&shown, &mut at);
        at.tm_isdst = -1;
        libc::mktime(&mut at) as i64
    }
}

fn days_in(year: i64, month: i64) -> i64 {
    let (next_year, next) = if month == 12 { (year + 1, 1) } else { (year, month + 1) };
    days(next_year, next, 1) - days(year, month, 1)
}

/// The days from 1970 to a day.
fn days(year: i64, month: i64, day: i64) -> i64 {
    let (year, month) = if month > 2 { (year, month - 3) } else { (year - 1, month + 9) };
    let (era, of_era) = (year.div_euclid(400), year.rem_euclid(400));
    let of_year = (153 * month + 2) / 5 + day - 1;
    era * 146_097 + of_era * 365 + of_era / 4 - of_era / 100 + of_year - 719_468
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    use super::*;

    #[test]
    fn a_time_is_read_as_python_reads_it() {
        assert_eq!(of(&json!("2026-12-28T20:15:00.5Z")), 1_798_488_900.5);
        assert_eq!(of(&json!("2026-12-28T12:15:00-0800")), 1_798_488_900.0);
        assert_eq!(of(&json!("2024-02-29T00:00:00+00:00")), 1_709_164_800.0);
        assert_eq!(of(&json!(1_798_488_900_500_i64)), 1_798_488_900.5);
        for wrong in [json!("yesterday"), json!("2026-02-29"), json!(null), json!("2026-12-28T25:00:00Z")] {
            assert_eq!(of(&wrong), 0.0, "{wrong}");
        }
        assert!((of(&json!(stamp())) - now()).abs() < 2.0);
    }
}
