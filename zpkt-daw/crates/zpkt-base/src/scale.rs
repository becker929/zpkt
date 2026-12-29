//! A knob's scale: which place of its way, from 0 to 1, is which value that the plug-in shows. It is found by turning the
//! knob and reading what it shows (`Scale::of`), and is then good without the plug-in.

use crate::json::{Map, Value, json};
use crate::project::{get, list, number as number_of, text};
use crate::shown::{self, SIDES, Shown};
use crate::{Error, Result};

/// So many places of its way are looked at, and so many of one with more names than that.
pub const LOOKS: usize = 129;

#[derive(Clone, Debug, PartialEq)]
enum Law {
    /// The value at 0 and at 1, and a straight line between them.
    Line(f64, f64),
    /// The same in even steps of how many times as much: most frequencies.
    Times(f64, f64),
    /// Places and values, both in order. Between two of them it is a line.
    Points(Vec<(f64, f64)>),
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct Scale {
    pub unit: String,
    /// What the last digit that the plug-in shows stands for.
    step: f64,
    law: Option<Law>,
    /// Places that have a name and no number ("Off", "LP 24").
    names: Vec<(f64, String)>,
    /// The same way in the other unit, where the plug-in shows two: "75% (-5.0 dB)".
    other: Option<Box<Scale>>,
}

/// Six digits: what is written down is short, and nearer than any ear.
fn short(value: f64) -> f64 {
    format!("{value:.6e}").parse().unwrap_or(value)
}

fn is_middle(text: &str) -> bool {
    ["c", "center", "centre", "middle", "0"].contains(&text.trim().to_lowercase().as_str())
}

impl Scale {
    /// By what the knob shows at places in order, from 0 to 1. `label`: the unit where the texts have none. `plain`: the
    /// plug-in's own numbers for the same places, which have more digits. They count where they are what it shows.
    pub fn of(looks: &[(f64, String)], label: &str, plain: Option<&[f64]>) -> Scale {
        let halves: Vec<_> = looks.iter().map(|(_, text)| shown::halves(text)).collect();
        if halves.iter().flatten().count() * 2 <= looks.len() {
            return Scale::of_one(looks, label, plain);
        }
        let half = |which: fn(&(String, String)) -> &String| {
            let text =
                |((at, text), halves): (&(f64, String), &Option<_>)| (*at, halves.as_ref().map_or(text, which).clone());
            Scale::of_one(&looks.iter().zip(&halves).map(text).collect::<Vec<_>>(), "", plain)
        };
        let (one, other) = (half(|halves| &halves.0), half(|halves| &halves.1));
        match (one.has_numbers(), other.has_numbers()) {
            (true, true) => Scale { other: Some(Box::new(other)), ..one },
            (true, false) => one,
            (false, true) => other,
            (false, false) => Scale::of_one(looks, label, plain),
        }
    }

    fn of_one(looks: &[(f64, String)], label: &str, plain: Option<&[f64]>) -> Scale {
        let sided = |looks: &[(f64, String)]| looks.iter().filter(|(_, text)| shown::side(text).is_some()).count();
        // A balance, its letters in front or behind: each look is said again in one way.
        if sided(looks) * 2 > looks.len() {
            let again = |(at, text): &(f64, String)| {
                let side = shown::side(text).map(|side| shown::said(side.number, SIDES, side.step));
                (*at, side.unwrap_or_else(|| text.clone()))
            };
            return Scale::of_plain(&looks.iter().map(again).collect::<Vec<_>>(), label, None);
        }
        let own = Scale::of_plain(looks, label, plain);
        if own.has_numbers() { own } else { two_ways(looks).unwrap_or(own) }
    }

    fn of_plain(looks: &[(f64, String)], label: &str, plain: Option<&[f64]>) -> Scale {
        let mut read: Vec<Option<Shown>> = looks.iter().map(|(_, text)| shown::read(text, label)).collect();
        if read.iter().flatten().any(|shown| shown.unit == SIDES) {
            for (_, shown) in looks.iter().zip(&mut read).filter(|((_, text), _)| is_middle(text)) {
                *shown = Some(Shown { number: 0.0, unit: SIDES.into(), step: 1.0 });
            }
        }
        let unit = read.iter().flatten().map(|shown| shown.unit.clone()).next().unwrap_or_default();
        let is_number =
            |shown: &Option<Shown>| shown.as_ref().is_some_and(|shown| shown.unit == unit && shown.number.is_finite());
        let count = read.iter().filter(|shown| is_number(shown)).count();
        let mut out = Scale::default();
        // The numbers, where most of the way has some. The last digit may stand for less where the numbers are small.
        let step =
            read.iter().flatten().map(|shown| shown.step).filter(|step| *step > 0.0).fold(f64::INFINITY, f64::min);
        if count * 2 > looks.len() || (count >= 2 && count + 2 >= looks.len()) {
            let rows: Vec<(f64, f64, f64)> = looks
                .iter()
                .zip(&read)
                .filter(|(_, shown)| is_number(shown))
                .filter_map(|((at, _), shown)| shown.as_ref().map(|shown| (*at, shown.number, shown.step)))
                .collect();
            let exact = plain.filter(|plain| {
                let of = |k: usize| read[k].as_ref().filter(|shown| shown.unit == unit && shown.number.is_finite());
                plain.len() == looks.len()
                    && (0..plain.len())
                        .filter_map(|k| of(k).map(|shown| (plain[k] - shown.number).abs() <= shown.step * 0.51 + 1e-9))
                        .all(|near| near)
            });
            let rows: Vec<(f64, f64, f64)> = match exact {
                Some(plain) => rows
                    .into_iter()
                    .map(|(at, shown, step)| {
                        let k = looks.iter().position(|look| look.0 == at);
                        (at, k.map_or(shown, |k| plain[k]), step.min(1e-6 * shown.abs().max(1e-3)))
                    })
                    .collect(),
                None => rows,
            };
            out.law = law(&rows);
            if out.law.is_some() {
                (out.unit, out.step) = (unit.clone(), if step.is_finite() { step } else { 0.0 });
            }
        }
        // What is left has names. A stretch with one name has its place in the middle, but for the ends of the way.
        let named = |k: usize| out.law.is_none() || !is_number(&read[k]);
        let mut from = 0;
        while from < looks.len() {
            let mut end = from + 1;
            while end < looks.len() && looks[end].1 == looks[from].1 && named(end) == named(from) {
                end += 1;
            }
            if named(from) && !looks[from].1.trim().is_empty() {
                let at = if from == 0 {
                    looks[0].0
                } else if end == looks.len() {
                    looks[end - 1].0
                } else {
                    f64::midpoint(looks[from].0, looks[end - 1].0)
                };
                out.names.push((short(at), looks[from].1.trim().to_owned()));
            }
            from = end;
        }
        // One name for the whole way says nothing.
        if out.law.is_none() && out.names.len() < 2 {
            out.names.clear();
        }
        out
    }

    /// Has it neither numbers nor names?
    pub fn is_empty(&self) -> bool {
        self.law.is_none() && self.names.is_empty()
    }

    pub fn has_numbers(&self) -> bool {
        self.law.is_some()
    }

    pub fn names(&self) -> impl Iterator<Item = &str> {
        self.names.iter().map(|(_, name)| name.as_str())
    }

    fn number(&self, at: f64) -> Option<f64> {
        let at = at.clamp(0.0, 1.0);
        Some(match self.law.as_ref()? {
            Law::Line(low, high) => low + (high - low) * at,
            Law::Times(low, high) => low * (high / low).powf(at),
            Law::Points(points) => {
                let next = points.partition_point(|point| point.0 < at).clamp(1, points.len() - 1);
                let ((x0, y0), (x1, y1)) = (points[next - 1], points[next]);
                y0 + (y1 - y0) * ((at - x0) / (x1 - x0)).clamp(0.0, 1.0)
            }
        })
    }

    /// The place of a number, and None where the knob does not go that far.
    fn place(&self, number: f64) -> Option<f64> {
        let (one, other) = (self.number(0.0)?, self.number(1.0)?);
        let (low, high) = (one.min(other), one.max(other));
        let slack = self.step / 2.0 + 1e-9 * high.abs();
        if !(low - slack..=high + slack).contains(&number) {
            return None;
        }
        let number = number.clamp(low, high);
        Some(match self.law.as_ref()? {
            Law::Line(low, high) => (number - low) / (high - low),
            Law::Times(low, high) => (number / low).ln() / (high / low).ln(),
            Law::Points(points) => {
                let up = one < other;
                let next = points.partition_point(|point| if up { point.1 < number } else { point.1 > number });
                let next = next.clamp(1, points.len() - 1);
                let ((x0, y0), (x1, y1)) = (points[next - 1], points[next]);
                x0 + (x1 - x0) * ((number - y0) / (y1 - y0)).clamp(0.0, 1.0)
            }
        })
        .filter(|at: &f64| at.is_finite())
        .map(|at| at.clamp(0.0, 1.0))
    }

    /// The name that this place has, if it has one.
    fn name_at(&self, at: f64) -> Option<&str> {
        let nearest = self.names.iter().min_by(|a, b| (a.0 - at).abs().total_cmp(&(b.0 - at).abs()))?;
        // Beside numbers a name is for its own place only.
        (self.law.is_none() || (nearest.0 - at).abs() < 0.5 / LOOKS as f64).then_some(nearest.1.as_str())
    }

    /// What the plug-in shows about here. Without a scale it is the place itself, in percent of the way.
    pub fn shown(&self, at: f64) -> String {
        let own = self.shown_once(at);
        match self.other.as_ref().map(|other| other.shown_once(at)) {
            Some(other) if other != own => format!("{own} ({other})"),
            _ => own,
        }
    }

    fn shown_once(&self, at: f64) -> String {
        if let Some(name) = self.name_at(at) {
            return name.to_owned();
        }
        match self.number(at) {
            Some(number) => shown::said(number, &self.unit, self.step),
            None => format!("{} of its way", shown::said(at * 100.0, "%", 0.1)),
        }
    }

    /// What it goes from and to, in words.
    pub fn range(&self) -> String {
        if self.law.is_some() {
            let own = format!("{} to {}", self.shown_once(0.0), self.shown_once(1.0));
            return self.other.as_ref().map_or(own.clone(), |other| format!("{own}, or {}", other.range()));
        }
        let names: Vec<&str> = self.names().collect();
        match names.len() {
            0 => "0 % to 100 % of its way".into(),
            1..=8 => names.join(", "),
            many => format!("{}, ... ({many} in all)", names[..6].join(", ")),
        }
    }

    /// The place that somebody means with "40 %", "1.2 kHz" or "LP 24". A percentage of a knob that shows something else
    /// is one of its way.
    pub fn find(&self, said: &str) -> Result<f64> {
        if let Some(other) = self.in_other(said) {
            return other.find(said);
        }
        let half = self.other.as_ref().and_then(|_| shown::halves(said));
        let said = half.as_ref().map_or(said, |(own, _)| own);
        if let Some(at) = self.named(said)? {
            return Ok(at);
        }
        if self.unit == SIDES && is_middle(said) {
            return self.place(0.0).ok_or_else(|| self.not_one(said));
        }
        let shown = self.read(said).ok_or_else(|| self.not_one(said))?;
        if shown.unit == "%" && self.unit != "%" || self.law.is_none() && shown.unit.is_empty() {
            let at = if shown.unit == "%" { shown.number / 100.0 } else { shown.number };
            let way = "without a scale it is set by its way: 0 % to 100 %, or 0 to 1";
            return if (0.0..=1.0).contains(&at) { Ok(at) } else { Err(Error(format!("{said} is too far: {way}"))) };
        }
        if self.law.is_none() || !(shown.unit.is_empty() || shown.unit == self.unit) {
            return Err(self.not_one(said));
        }
        if shown.number == f64::NEG_INFINITY {
            return Ok(if self.number(0.0) <= self.number(1.0) { 0.0 } else { 1.0 });
        }
        self.place(shown.number).ok_or_else(|| Error(format!("{said} is too far: it goes from {}", self.range())))
    }

    /// What a person says of this knob.
    fn read(&self, said: &str) -> Option<Shown> {
        let side = if self.unit == SIDES { shown::side(said) } else { None };
        side.or_else(|| shown::read(said, ""))
    }

    /// The scale in the other unit, if this is said in it.
    fn in_other(&self, said: &str) -> Option<&Scale> {
        let unit = self.read(said)?.unit;
        self.other.as_deref().filter(|other| unit == other.unit && unit != self.unit)
    }

    /// The place after a turn from here: "+3 dB", "-10 %". It stops at the end of its way.
    pub fn turned(&self, from: f64, by: &str, sign: f64) -> Result<f64> {
        if let Some(other) = self.in_other(by) {
            return other.turned(from, by, sign);
        }
        let shown = self.read(by).filter(|shown| shown.number.is_finite()).ok_or_else(|| self.not_one(by))?;
        // "10 to the left" goes to the left, whatever sign is in front of it.
        let sign = if shown.unit == SIDES { 1.0 } else { sign };
        let by_way = shown.unit == "%" && self.unit != "%" || self.law.is_none();
        if by_way {
            if !matches!(shown.unit.as_str(), "" | "%") {
                return Err(self.not_one(by));
            }
            let much = if shown.unit == "%" { shown.number / 100.0 } else { shown.number };
            return Ok((from + sign * much).clamp(0.0, 1.0));
        }
        if !(shown.unit.is_empty() || shown.unit == self.unit) {
            return Err(self.not_one(by));
        }
        let (Some(now), Some(one), Some(other)) = (self.number(from), self.number(0.0), self.number(1.0)) else {
            return Err(self.not_one(by));
        };
        let to = (now + sign * shown.number).clamp(one.min(other), one.max(other));
        self.place(to).ok_or_else(|| self.not_one(by))
    }

    fn not_one(&self, said: &str) -> Error {
        let how = if self.law.is_some() { "it goes from" } else { "it has" };
        Error(format!("{said:?} is none of its values: {how} {}", self.range()))
    }

    /// A name, written whole, or enough of it that only one is meant.
    fn named(&self, said: &str) -> Result<Option<f64>> {
        let plain = |text: &str| text.split_whitespace().collect::<Vec<_>>().join(" ").to_lowercase();
        let wanted = plain(said);
        let find = |fits: &dyn Fn(&str) -> bool| -> Vec<&(f64, String)> {
            self.names.iter().filter(|(_, name)| fits(&plain(name))).collect()
        };
        if let Some(one) = find(&|name| name == wanted).first() {
            return Ok(Some(one.0));
        }
        if shown::read(said, "").is_some() || wanted.is_empty() {
            return Ok(None);
        }
        match find(&|name| name.contains(&wanted))[..] {
            [] => Ok(None),
            [one] => Ok(Some(one.0)),
            ref many => {
                let many: Vec<&str> = many.iter().take(8).map(|(_, name)| name.as_str()).collect();
                Err(Error(format!("{said:?} may be {}", many.join(" or "))))
            }
        }
    }

    pub fn to_json(&self) -> Value {
        let mut out = Map::new();
        if let Some(law) = &self.law {
            out.insert("unit".into(), self.unit.clone().into());
            out.insert("step".into(), self.step.into());
            let (name, held) = match law {
                Law::Line(low, high) => ("line", json!([low, high])),
                Law::Times(low, high) => ("times", json!([low, high])),
                Law::Points(points) => ("points", json!(points)),
            };
            out.insert(name.into(), held);
        }
        if !self.names.is_empty() {
            out.insert("names".into(), json!(self.names));
        }
        if let Some(other) = &self.other {
            out.insert("other".into(), other.to_json());
        }
        out.into()
    }

    pub fn from_json(held: &Value) -> Scale {
        let two = |row: &Value| Some((row.get(0)?.as_f64()?, row.get(1)?.as_f64()?));
        let law = two(get(held, "line")).map(|(low, high)| Law::Line(low, high));
        let law = law.or_else(|| two(get(held, "times")).map(|(low, high)| Law::Times(low, high)));
        let points: Vec<(f64, f64)> = list(held, "points").iter().filter_map(two).collect();
        let name = |row: &Value| Some((row.get(0)?.as_f64()?, row.get(1)?.as_str()?.to_owned()));
        Scale {
            unit: text(held, "unit").to_owned(),
            step: number_of(held, "step"),
            law: law.or_else(|| (points.len() > 1).then_some(Law::Points(points))),
            names: list(held, "names").iter().filter_map(name).collect(),
            other: held.get("other").map(|other| Box::new(Scale::from_json(other))),
        }
    }
}

/// The scale of a balance that says how far it is and not to which side: "50" at both ends and "0" in the middle.
fn two_ways(looks: &[(f64, String)]) -> Option<Scale> {
    let read: Vec<Shown> = looks
        .iter()
        .map(|(_, text)| if is_middle(text) { shown::read("0", "") } else { shown::read(text, "") })
        .collect::<Option<_>>()?;
    let (first, last) = (read.first()?, read.last()?);
    let plain = |shown: &Shown| matches!(shown.unit.as_str(), "" | "%") && shown.number >= 0.0;
    let least = read.iter().map(|shown| shown.number).fold(f64::INFINITY, f64::min);
    if first.number != last.number || least != 0.0 || first.number == 0.0 || !read.iter().all(plain) {
        return None;
    }
    let sign = |at: f64| if at < 0.5 { -1.0 } else { 1.0 };
    let said =
        looks.iter().zip(&read).map(|((at, _), shown)| (*at, shown::said(sign(*at) * shown.number, SIDES, shown.step)));
    Some(Scale::of_plain(&said.collect::<Vec<_>>(), "", None)).filter(Scale::has_numbers)
}

/// The law of these places, their values and what the last digit of each stands for. None: they go up and down, or
/// nowhere.
fn law(rows: &[(f64, f64, f64)]) -> Option<Law> {
    // As they are written down: two that are the same then would be no way from one to the other.
    let rows: Vec<(f64, f64, f64)> = rows.iter().map(|(at, value, step)| (short(*at), short(*value), *step)).collect();
    let (first, last) = (rows.first()?, rows.last()?);
    let (low, high) = (first.1, last.1);
    if low == high || (last.0 - first.0) < 0.5 {
        return None;
    }
    let up = high > low;
    if rows.windows(2).any(|two| if up { two[1].1 < two[0].1 } else { two[1].1 > two[0].1 }) {
        return None;
    }
    let whole = first.0 == 0.0 && last.0 == 1.0;
    let fits = |of: &dyn Fn(f64) -> f64| {
        rows.iter().all(|(at, value, step)| (of(*at) - value).abs() <= step + 1e-9 * value.abs().max(1.0))
    };
    if whole && fits(&|at| low + (high - low) * at) {
        return Some(Law::Line(short(low), short(high)));
    }
    if whole && low > 0.0 && high > 0.0 && fits(&|at| low * (high / low).powf(at)) {
        return Some(Law::Times(short(low), short(high)));
    }
    // A stretch that shows one number has its place in the middle, but for the ends.
    let mut points = Vec::new();
    let mut from = 0;
    while from < rows.len() {
        let mut end = from + 1;
        while end < rows.len() && rows[end].1 == rows[from].1 {
            end += 1;
        }
        let at = if from == 0 {
            rows[0].0
        } else if end == rows.len() {
            rows[end - 1].0
        } else {
            f64::midpoint(rows[from].0, rows[end - 1].0)
        };
        points.push((short(at), short(rows[from].1)));
        from = end;
    }
    Some(Law::Points(points))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn looks(show: impl Fn(f64) -> String) -> Vec<(f64, String)> {
        (0..LOOKS).map(|k| k as f64 / (LOOKS - 1) as f64).map(|at| (at, show(at))).collect()
    }

    fn near(scale: &Scale, said: &str, right: f64) {
        let found = scale.find(said).unwrap();
        assert!((found - right).abs() < 0.004, "{said}: {found}, not {right}");
    }

    #[test]
    fn a_line_and_a_frequency_are_known_by_two_numbers() {
        let drive = Scale::of(&looks(|at| format!("{:.0} %", at * 100.0)), "", None);
        assert_eq!(drive.law, Some(Law::Line(0.0, 100.0)));
        assert_eq!(drive.find("40%").unwrap(), 0.4);
        assert_eq!(drive.find("40").unwrap(), 0.4);
        assert_eq!(drive.shown(0.4), "40 %");
        assert!((drive.turned(0.4, "10 %", 1.0).unwrap() - 0.5).abs() < 1e-12);
        assert_eq!(drive.turned(0.95, "10", 1.0).unwrap(), 1.0);
        assert!(drive.find("120 %").unwrap_err().0.contains("0 % to 100 %"));
        assert!(drive.find("3 dB").is_err());
        let hz = |at: f64| 20.0 * 1000f64.powf(at);
        let cutoff =
            looks(|at| if hz(at) < 1000.0 { format!("{:.2} Hz", hz(at)) } else { format!("{:.2} kHz", hz(at) / 1e3) });
        let cutoff = Scale::of(&cutoff, "", None);
        for said in ["632.5 Hz", "0.6325k", "50%"] {
            near(&cutoff, said, 0.5);
        }
        assert_eq!(cutoff.shown(0.5), "632 Hz");
        assert_eq!(cutoff.shown(1.0), "20.0 kHz");
        let plain: Vec<f64> = looks(|_| String::new()).iter().map(|(at, _)| hz(*at)).collect();
        let exact = Scale::of(&looks(|at| format!("{:.0}", hz(at))), "Hz", Some(&plain));
        assert_eq!(exact.law, Some(Law::Times(20.0, 20000.0)));
    }

    #[test]
    fn any_other_curve_is_read_off_its_points() {
        let gain = Scale::of(
            &looks(|at| if at == 0.0 { "-inf dB".into() } else { format!("{:.1} dB", 40.0 * at.log10()) }),
            "",
            None,
        );
        assert!(matches!(gain.law, Some(Law::Points(_))));
        near(&gain, "-6 dB", 10f64.powf(-6.0 / 40.0));
        assert_eq!(gain.shown(0.0), "-inf dB");
        assert_eq!(gain.find("-inf dB").unwrap(), 0.0);
        let moved = gain.turned(gain.find("-6 dB").unwrap(), "3 dB", -1.0).unwrap();
        assert_eq!(gain.shown(moved), "-9.0 dB");
        let down = Scale::of(&looks(|at| format!("{:.2} s", (1.0 - at).powi(2) * 4.0)), "", None);
        near(&down, "1 s", 0.5);
        assert_eq!(Scale::from_json(&down.to_json()), down);
        let side = Scale::of(
            &looks(|at| match (at * 100.0 - 50.0).round() as i64 {
                0 => "C".into(),
                left if left < 0 => format!("{}L", -left),
                right => format!("{right}R"),
            }),
            "",
            None,
        );
        near(&side, "30L", 0.2);
        near(&side, "left 30", 0.2);
        // However a plug-in writes it, it is asked for and shown in the same words.
        let forms: [fn(i64) -> String; 5] = [
            |to| if to < 0 { format!("L{}", -to) } else { format!("R{to}") },
            |to| if to < 0 { format!("{}% L", -to) } else { format!("{to}% R") },
            |to| if to < 0 { format!("Left {}", -to) } else { format!("Right {to}") },
            |to| format!("{}", to.abs()),
            |to| format!("{}%", to.abs()),
        ];
        for form in forms {
            for middle in ["0", "C"] {
                let show = |at: f64| match (at * 100.0 - 50.0).round() as i64 {
                    0 => middle.into(),
                    to => form(to),
                };
                let pan = Scale::of(&looks(show), "", None);
                assert_eq!((pan.range(), pan.shown(0.5)), ("50L to 50R".into(), "center".into()), "{}", form(-3));
                for said in ["20 left", "L20", "20L", "20% left"] {
                    near(&pan, said, 0.3);
                }
                near(&pan, "20 right", 0.7);
                near(&pan, "center", 0.5);
                for (by, sign) in [("10 left", 1.0), ("10L", -1.0), ("10", -1.0)] {
                    assert!((pan.turned(0.5, by, sign).unwrap() - 0.4).abs() < 0.004, "{by}");
                }
                assert_eq!(Scale::from_json(&pan.to_json()), pan);
            }
        }
        near(&side, "center", 0.5);
        assert_eq!(side.shown(0.8), "30R");
    }

    #[test]
    fn a_level_in_percent_and_db_is_asked_for_in_either() {
        let show = |at: f64| match at {
            0.0 => "0% (-inf dB)".into(),
            at => format!("{:.0}% ({:.1} dB)", at * 100.0, 40.0 * at.log10()),
        };
        let level = Scale::of(&looks(show), "", None);
        near(&level, "75%", 0.75);
        near(&level, "75% (-5.0 dB)", 0.75);
        near(&level, "-5 dB", 0.75);
        assert_eq!((level.find("-inf dB").unwrap(), level.find("0").unwrap()), (0.0, 0.0));
        let down = level.turned(0.75, "3 dB", -1.0).unwrap();
        assert_eq!((level.shown(0.75), level.shown(down)), ("75 % (-5.0 dB)".into(), "63 % (-8.0 dB)".into()));
        assert!((level.turned(0.75, "10 %", -1.0).unwrap() - 0.65).abs() < 0.004);
        assert_eq!(level.range(), "0 % to 100 %, or -inf dB to 0.0 dB");
        assert!(level.find("6 dB").unwrap_err().0.contains("-inf dB to 0.0 dB"));
        assert_eq!(Scale::from_json(&level.to_json()), level);
    }

    #[test]
    fn a_place_is_a_number_also_where_the_first_values_are_all_but_one() {
        // COLDFIRE's rates begin at 0.01 Hz, and rise by less than is written down.
        let hz = |at: f64| 0.01 + 19.99 * at.powi(12);
        let plain: Vec<f64> = looks(|_| String::new()).iter().map(|(at, _)| hz(*at)).collect();
        let rate = Scale::of(&looks(|at| format!("{:.3} Hz", hz(at))), "", Some(&plain));
        for said in ["0.010 Hz", "0.01 Hz", "0.02 Hz", "1 Hz", "20 Hz"] {
            let at = rate.find(said).unwrap();
            let wanted = shown::read(said, "").unwrap().number;
            assert!((hz(at) - wanted).abs() <= 0.02 * wanted, "{said}: {at}");
        }
        for by in ["0.001 Hz", "5 Hz"] {
            assert!(rate.turned(0.0, by, 1.0).unwrap().is_finite() && rate.turned(1.0, by, -1.0).unwrap().is_finite());
        }
    }

    #[test]
    fn names_are_found_by_a_part_that_only_one_has() {
        let kinds = ["Off", "LP 12", "LP 24", "HP 12"];
        let filter = Scale::of(&looks(|at| kinds[(at * 3.0).round() as usize].into()), "", None);
        assert_eq!(filter.find("off").unwrap(), 0.0);
        near(&filter, "lp 24", 2.0 / 3.0);
        assert_eq!(filter.find("hp").unwrap(), 1.0);
        assert!(filter.find("lp").unwrap_err().0.contains("LP 12 or LP 24"));
        assert_eq!(filter.shown(0.35), "LP 12");
        assert_eq!(Scale::from_json(&filter.to_json()), filter);
        assert!(filter.find("bp").unwrap_err().0.contains("Off, LP 12"));
        // A knob that shows nothing is set by its way.
        let silent = Scale::of(&looks(|_| String::new()), "", None);
        assert!(silent.is_empty());
        assert_eq!((silent.find("0.3").unwrap(), silent.find("30 %").unwrap()), (0.3, 0.3));
        assert_eq!(silent.shown(0.3), "30.0 % of its way");
        // "Off" at one end of numbers.
        let hold =
            Scale::of(&looks(|at| if at < 0.01 { "Off".into() } else { format!("{:.0} ms", at * 500.0) }), "", None);
        assert_eq!(hold.find("off").unwrap(), 0.0);
        near(&hold, "250 ms", 0.5);
        assert_eq!(hold.shown(0.0), "Off");
    }
}
