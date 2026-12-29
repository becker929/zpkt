//! A knob's value in words: "1.20 kHz", "-6.0 dB", "40 %", "Off". What a plug-in shows and what a person writes are read
//! in the same way.

/// A number with its unit. Hz and ms stand for kHz and s too, so a knob that changes from one to the other has one scale.
#[derive(Clone, Debug, PartialEq)]
pub struct Shown {
    /// Minus infinity where it is written so.
    pub number: f64,
    pub unit: String,
    /// The last digit that is written stands for so much: a value can be off by half of it.
    pub step: f64,
}

/// The unit of a balance.
pub const SIDES: &str = "L/R";

/// The unit as it is known here, and what a number in it is multiplied by.
fn unit_of(said: &str) -> (String, f64) {
    let plain = said.trim();
    match plain.to_lowercase().as_str() {
        "khz" | "k" | "k hz" => ("Hz".into(), 1000.0),
        "hz" => ("Hz".into(), 1.0),
        "s" | "sec" | "secs" | "second" | "seconds" => ("ms".into(), 1000.0),
        "ms" | "msec" | "millisec" => ("ms".into(), 1.0),
        "us" | "µs" | "μs" => ("ms".into(), 0.001),
        "db" => ("dB".into(), 1.0),
        "%" | "percent" | "pct" => ("%".into(), 1.0),
        "st" | "semi" | "semis" | "semitones" | "semitone" => ("st".into(), 1.0),
        "deg" | "°" | "degrees" => ("°".into(), 1.0),
        // To the left is below nothing.
        "l" | "left" | "% l" | "%l" | "% left" => (SIDES.into(), -1.0),
        "r" | "right" | "% r" | "%r" | "% right" => (SIDES.into(), 1.0),
        "." => (String::new(), 1.0),
        _ => (plain.to_owned(), 1.0),
    }
}

/// A unit's name alone, as `read` names it.
pub fn unit(said: &str) -> String {
    unit_of(said).0
}

/// Normalize whitespace, Unicode minus/en-dash, and spaces between a leading sign and digits.
fn normalize_input(text: &str) -> String {
    let plain = text.trim().replace(['\u{2212}', '\u{2013}'], "-");
    match plain.strip_prefix(['-', '+']) {
        Some(rest) => format!("{}{}", &plain[..1], rest.trim_start()),
        None => plain,
    }
}

/// Match an infinity token (`infinity`, `inf`, `∞`, `oo`) at `&text[sign..]` without UTF-8 byte-offset drift.
fn parse_infinity(text: &str, sign: usize) -> Option<(f64, usize, f64)> {
    let tail = &text[sign..];
    let matched_len = if tail.starts_with('∞') {
        Some('∞'.len_utf8())
    } else {
        ["infinity", "inf", "oo"]
            .into_iter()
            .find(|word| tail.get(..word.len()).is_some_and(|head| head.eq_ignore_ascii_case(word)))
            .map(str::len)
    }?;
    let far = if text.starts_with('-') { f64::NEG_INFINITY } else { f64::INFINITY };
    Some((far, sign + matched_len, 0.0))
}

/// Parse an ASCII decimal number at `&text[sign..]`, returning `(value, end_byte_offset, step)`.
fn parse_decimal(text: &str, sign: usize) -> Option<(f64, usize, f64)> {
    let digits = text[sign..].bytes().take_while(u8::is_ascii_digit).count();
    let mut end = sign + digits;
    let mut step = 1.0;
    let mut behind = 0;
    if text[end..].starts_with('.') {
        behind = text[end + 1..].bytes().take_while(u8::is_ascii_digit).count();
        if behind > 0 {
            end += 1 + behind;
            step = 10f64.powi(-(behind.min(308) as i32));
        }
    }
    if digits + behind == 0 {
        return None;
    }
    let value: f64 = text[..end].parse().ok()?;
    value.is_finite().then_some((value, end, step))
}

/// The number at the start of a text: how long it is, and what its last digit stands for.
fn number_at(text: &str) -> Option<(f64, usize, f64)> {
    let sign = usize::from(text.starts_with(['-', '+']));
    parse_infinity(text, sign).or_else(|| parse_decimal(text, sign))
}

/// "1/8", "4 x 2" and "12 LP" are names rather than numeric values. "4:1" is a ratio, and its number is the first.
fn is_name_suffix(rest: &str) -> bool {
    rest.starts_with('/') || (rest.chars().any(|ch| ch.is_ascii_digit()) && rest != ":1" && rest != ": 1")
}

/// Resolve the canonical unit and scale factor from the suffix `rest` and fallback `label`.
fn resolve_unit(rest: &str, label: &str) -> (String, f64) {
    let label = label.trim();
    match rest {
        "" => unit_of(label),
        // "1.2k" of a knob in Hz, and "1.2 k" of one that has no name for its unit.
        "k" | "K" => (if label.is_empty() { "Hz".into() } else { unit_of(label).0 }, 1000.0),
        ": 1" => (":1".into(), 1.0),
        rest => unit_of(rest),
    }
}

/// A number and its unit, or nothing where the text is a word, a note or a fraction ("Off", "C#3", "1/8"). `label` is
/// the unit where the text has none.
pub fn read(text: &str, label: &str) -> Option<Shown> {
    let plain = normalize_input(text);
    let (number, end, step) = number_at(&plain)?;
    let rest = plain[end..].trim();
    if is_name_suffix(rest) {
        return None;
    }
    let (unit, by) = resolve_unit(rest, label);
    let scaled = number * by;
    let scaled = if scaled == 0.0 { 0.0 } else { scaled };
    Some(Shown { number: scaled, unit, step: step * by.abs() })
}

/// A side of a balance with its letter in front ("L50", "R 12%", "left 20"), as some plug-ins write it. `read` takes such a
/// text for a name, so this is only for a knob that is known to be a balance.
pub fn side(text: &str) -> Option<Shown> {
    let plain = text.trim().to_lowercase();
    let front =
        ["left", "right", "l", "r", "<", ">"].into_iter().find_map(|side| Some((side, plain.strip_prefix(side)?)));
    let (sign, rest) = match front {
        Some(("left" | "l" | "<", rest)) => (-1.0, rest),
        Some((_, rest)) => (1.0, rest),
        None => {
            // "-20 L" is 20 to the left too: the side says which way.
            let own = read(&plain, "").filter(|own| own.unit == SIDES)?;
            let left = plain.ends_with(['l', 't']) && !plain.ends_with("right");
            return Some(Shown { number: if left { -own.number.abs() } else { own.number.abs() }, ..own });
        }
    };
    let own = read(rest, "").filter(|own| (own.unit.is_empty() || own.unit == "%") && own.number >= 0.0)?;
    Some(Shown { number: sign * own.number, unit: SIDES.into(), step: own.step })
}

/// The two halves of a text that says one value in two units: "75% (-5.0 dB)" is "75%" and "-5.0 dB". Nothing where it is
/// one number or has a word in it that is no unit.
pub fn halves(text: &str) -> Option<(String, String)> {
    const KNOWN: [&str; 7] = ["Hz", "ms", "dB", "%", "st", "°", SIDES];
    let plain = text.trim().replace(['\u{2212}', '\u{2013}'], "-");
    let between = |ch: char| ch.is_whitespace() || "()[]|,;/=~".contains(ch);
    let mut found: Vec<(String, String)> = Vec::new();
    let mut rest = plain.trim_start_matches(between);
    while !rest.is_empty() {
        let (_, end, _) = number_at(rest)?;
        let behind = &rest[end..];
        if behind.starts_with('/') && behind[1..].starts_with(|ch: char| ch.is_ascii_digit()) {
            return None; // "1/8"
        }
        let its = behind.trim_start();
        let long = its.find(|ch: char| !(ch.is_alphabetic() || ch == '%' || ch == '°')).unwrap_or(its.len());
        let unit = unit_of(&its[..long]).0;
        // A bare number is a value of its own only in front of one with a unit.
        if !(KNOWN.contains(&unit.as_str()) || long == 0 && found.is_empty()) {
            return None;
        }
        found.push((format!("{} {}", &rest[..end], &its[..long]).trim_end().to_owned(), unit));
        rest = its[long..].trim_start_matches(between);
    }
    match <[(String, String); 2]>::try_from(found) {
        Ok([one, other]) if one.1 != other.1 => Some((one.0, other.0)),
        _ => None,
    }
}

/// Scale `Hz -> kHz` and `ms -> s` when the magnitude is at least 1000.
fn scale_display_unit(number: f64, unit: &str, step: f64) -> (f64, &str, f64) {
    match unit {
        "Hz" if number.abs() >= 1000.0 => (number / 1000.0, "kHz", step.max(1.0) / 1000.0),
        "ms" if number.abs() >= 1000.0 => (number / 1000.0, "s", step.max(1.0) / 1000.0),
        _ => (number, unit, step),
    }
}

/// Decimal places (0..=3): three significant digits are enough, and never more precision than `step`.
fn decimal_places(number: f64, step: f64) -> usize {
    let abs = number.abs();
    let whole = if abs.is_finite() && abs >= 1.0 {
        (abs.log10().floor() as i32).saturating_add(1)
    } else {
        1
    };
    let shown = if step.is_finite() && step > 0.0 {
        (-step.log10() - 1e-9).ceil().clamp(0.0, 3.0) as i32
    } else {
        3
    };
    3_i32.saturating_sub(whole).clamp(0, 3).min(shown) as usize
}

/// Turn `"-0"` or `"-0.00"` into `"0"` or `"0.00"`.
fn strip_negative_zero(text: &mut String) {
    if text.starts_with('-') && text[1..].chars().all(|ch| ch == '0' || ch == '.') {
        text.remove(0);
    }
}

/// Attach a unit suffix to a formatted number string.
fn format_unit(text: String, unit: &str) -> String {
    match unit {
        "" => text,
        ":1" => format!("{text}:1"),
        unit => format!("{text} {unit}"),
    }
}

/// A number in a unit as a person reads it, to about this step.
pub fn said(number: f64, unit: &str, step: f64) -> String {
    if number == f64::NEG_INFINITY {
        return format!("-inf {unit}").trim_end().to_owned();
    }
    if number == f64::INFINITY {
        return format!("inf {unit}").trim_end().to_owned();
    }
    if number.is_nan() {
        return format!("NaN {unit}").trim_end().to_owned();
    }
    if unit == SIDES {
        let side = if number < 0.0 { "L" } else { "R" };
        let half_step = if step.is_finite() { step.max(1e-9) / 2.0 } else { 1e-9 / 2.0 };
        return if number.abs() < half_step {
            "center".into()
        } else {
            said(number.abs(), "", step) + side
        };
    }
    let (number, unit, step) = scale_display_unit(number, unit, step);
    let places = decimal_places(number, step);
    let mut text = format!("{number:.places$}");
    strip_negative_zero(&mut text);
    format_unit(text, unit)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::fuzz::Rng;

    fn number(text: &str, label: &str) -> Option<(f64, String)> {
        read(text, label).map(|shown| (shown.number, shown.unit))
    }

    #[test]
    fn what_a_plug_in_shows_is_a_number_with_its_unit_or_a_name() {
        let cases = [
            ("1.20 kHz", "", 1200.0, "Hz"),
            ("1.2k", "Hz", 1200.0, "Hz"),
            ("440", "Hz", 440.0, "Hz"),
            ("- 6.0 dB", "", -6.0, "dB"),
            ("\u{2212}6", "dB", -6.0, "dB"),
            ("40%", "", 40.0, "%"),
            ("1.50 s", "ms", 1500.0, "ms"),
            ("4.0:1", "", 4.0, ":1"),
            (".5", "", 0.5, ""),
            ("3.", "", 3.0, ""),
            ("12 L", "", -12.0, SIDES),
        ];
        for (text, label, right, unit) in cases {
            assert_eq!(number(text, label), Some((right, unit.into())), "{text}");
        }
        assert_eq!(number("-inf dB", "").unwrap().0, f64::NEG_INFINITY);
        for text in ["Off", "C#3", "1/8", "", "-", "LP 24", "MG Low 12", "2 x 4"] {
            assert_eq!(number(text, ""), None, "{text}");
        }
        assert_eq!(read("1.25", "").unwrap().step, 0.01);
    }

    #[test]
    fn a_side_is_read_with_its_letter_in_front_or_behind() {
        for text in ["L20", "l 20", "Left 20%", "20L", "20 left", "20% L", "-20 L", "< 20"] {
            assert_eq!(side(text).map(|side| side.number), Some(-20.0), "{text}");
        }
        for text in ["R20", "right 20", "20 R", "20% right", "-20R"] {
            assert_eq!(side(text).map(|side| side.number), Some(20.0), "{text}");
        }
        for text in ["20", "LP 24", "Off", "L", "R2 D2", "20 dB", "L-3"] {
            assert_eq!(side(text), None, "{text}");
        }
    }

    #[test]
    fn one_value_in_two_units_has_two_halves() {
        for text in ["75% (-5.0 dB)", "75 %(-5.0dB)", "75% / -5.0 dB", "75% -5.0 dB", "75% [\u{2212}5.0 dB]"] {
            let (one, other) = halves(text).unwrap_or_else(|| panic!("{text}"));
            assert_eq!((number(&one, ""), number(&other, "")), (Some((75.0, "%".into())), Some((-5.0, "dB".into()))));
        }
        assert_eq!(halves("0% (-inf dB)"), Some(("0 %".into(), "-inf dB".into())));
        assert_eq!(halves("0.50 (-6.0 dB)"), Some(("0.50".into(), "-6.0 dB".into())));
        for text in
            ["75%", "1/8", "1/8 (12 ms)", "12 LP 24", "2 x 4", "4:1", "Off", "", "-", "3 dB 4 dB", "C#3 (12 st)"]
        {
            assert_eq!(halves(text), None, "{text}");
        }
    }

    #[test]
    fn a_value_is_said_as_the_plug_in_would() {
        let cases = [
            (1200.0, "Hz", 0.01, "1.20 kHz"),
            (440.4, "Hz", 1.0, "440 Hz"),
            (-0.001, "dB", 0.1, "0.0 dB"),
            (40.26, "%", 0.1, "40.3 %"),
            (4.0, ":1", 0.1, "4.0:1"),
            (0.4123, "", 0.0, "0.41"),
            (12345.0, "Hz", 1.0, "12.3 kHz"),
        ];
        for (value, unit, step, right) in cases {
            assert_eq!(said(value, unit, step), right);
        }
        assert_eq!(said(f64::NEG_INFINITY, "dB", 0.1), "-inf dB");
        assert_eq!(said(f64::INFINITY, "Hz", 1.0), "inf Hz");
        assert_eq!(said(f64::NAN, "dB", 0.1), "NaN dB");
        assert_eq!([-30.0, 0.0, 30.0].map(|side| said(side, SIDES, 1.0)), ["30L", "center", "30R"]);
    }

    #[test]
    fn fuzz_shown_helpers_and_public_api() {
        let mut rng = Rng::new(0x53_48_4F_57);
        let units = ["", "Hz", "kHz", "ms", "s", "dB", "%", ":1", SIDES, "st", "°", "custom"];

        for _ in 0..8_000 {
            let text = rng.string(10);
            let label = rng.string(4);

            // normalize_input: never panics, no unicode minus/en-dash remains
            let norm = normalize_input(&text);
            assert!(!norm.contains('\u{2212}') && !norm.contains('\u{2013}'));

            // parse_infinity & parse_decimal & number_at: returned byte offset is always a valid char boundary
            let sign = usize::from(norm.starts_with(['-', '+']));
            for parsed in [parse_infinity(&norm, sign), parse_decimal(&norm, sign), number_at(&norm)] {
                if let Some((val, end, step)) = parsed {
                    assert!(end <= norm.len() && norm.is_char_boundary(end));
                    assert!(!val.is_nan());
                    assert!(step.is_finite() && step >= 0.0);
                }
            }

            // is_name_suffix & resolve_unit & unit: never panic
            let _ = is_name_suffix(&text);
            let (_, by) = resolve_unit(&text, &label);
            assert!(by.is_finite() && by != 0.0);
            let _ = unit(&text);

            // read: never panics; step is finite non-negative; number is never NaN
            if let Some(shown) = read(&text, &label) {
                assert!(!shown.number.is_nan());
                assert!(shown.step.is_finite() && shown.step >= 0.0);
                if shown.number == 0.0 {
                    assert!(!shown.number.is_sign_negative());
                }
            }

            // decimal_places, scale_display_unit, strip_negative_zero, format_unit, said
            let num = rng.f64();
            let step = rng.f64();
            let u = *rng.choose(&units);
            let (scaled, su, sstep) = scale_display_unit(num, u, step);
            let places = decimal_places(scaled, sstep);
            assert!(places <= 3);
            let _ = format_unit("1.0".to_owned(), su);

            let mut nz = rng.string(5);
            strip_negative_zero(&mut nz);
            assert_ne!(nz, "-0");
            assert_ne!(nz, "-0.0");

            let out = said(num, u, step);
            assert!(!out.is_empty());
        }
    }
}
