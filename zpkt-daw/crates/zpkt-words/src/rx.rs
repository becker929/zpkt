//! Patterns as Python's `re` reads them, look-around and back-references too, and the few calls that zpkt makes of them.

use std::ops::Range;

use fancy_regex::{Captures, Regex, RegexBuilder};

/// A pattern that is made ready once.
#[macro_export]
macro_rules! rx {
    ($pattern:expr) => {{
        static READY: std::sync::LazyLock<$crate::rx::Rx> = std::sync::LazyLock::new(|| $crate::rx::Rx::new($pattern));
        &*READY
    }};
}

pub struct Rx(Regex);

/// One place where a pattern fits, with its groups.
pub struct Hit<'t> {
    text: &'t str,
    groups: Captures<'t, str>,
}

impl<'t> Hit<'t> {
    pub fn range(&self) -> Range<usize> {
        let whole = self.groups.get(0).expect("a hit has a place");
        whole.start()..whole.end()
    }

    pub fn start(&self) -> usize {
        self.range().start
    }

    pub fn end(&self) -> usize {
        self.range().end
    }

    pub fn all(&self) -> &'t str {
        &self.text[self.range()]
    }

    /// A group by its number; None where it took no part.
    pub fn get(&self, n: usize) -> Option<&'t str> {
        self.groups.get(n).map(|m| m.as_str())
    }

    pub fn span(&self, n: usize) -> Option<Range<usize>> {
        self.groups.get(n).map(|m| m.start()..m.end())
    }

    pub fn name(&self, name: &str) -> Option<&'t str> {
        self.groups.name(name).map(|m| m.as_str())
    }

    /// A group that is always there.
    pub fn at(&self, n: usize) -> &'t str {
        self.get(n).unwrap_or("")
    }
}

impl Rx {
    pub fn new(pattern: impl AsRef<str>) -> Rx {
        let pattern = pattern.as_ref();
        let made = RegexBuilder::new(pattern).backtrack_limit(50_000_000).build();
        Rx(made.unwrap_or_else(|why| panic!("{pattern}: {why}")))
    }

    /// `re.match`: from the text's start.
    pub fn at_start(pattern: impl AsRef<str>) -> Rx {
        Rx::new(format!(r"\A(?:{})", pattern.as_ref()))
    }

    /// `re.fullmatch`.
    pub fn whole(pattern: impl AsRef<str>) -> Rx {
        Rx::new(format!(r"\A(?:{})\z", pattern.as_ref()))
    }

    /// `pattern.match(text, begin)`: right there, with what stands in front of it in view.
    pub fn right_at(pattern: impl AsRef<str>) -> Rx {
        Rx::new(format!(r"\G(?:{})", pattern.as_ref()))
    }

    pub fn has(&self, text: &str) -> bool {
        self.find(text).is_some()
    }

    pub fn find<'t>(&self, text: &'t str) -> Option<Hit<'t>> {
        self.find_from(text, 0)
    }

    pub fn find_from<'t>(&self, text: &'t str, begin: usize) -> Option<Hit<'t>> {
        // The only error is a search that is given up after 50 million steps: then it fits nowhere.
        self.0.captures_from_pos(text, begin).ok().flatten().map(|groups| Hit { text, groups })
    }

    pub fn all<'t>(&self, text: &'t str) -> Vec<Hit<'t>> {
        self.0.captures_iter(text).map_while(Result::ok).map(|groups| Hit { text, groups }).collect()
    }

    pub fn last<'t>(&self, text: &'t str) -> Option<Hit<'t>> {
        self.all(text).pop()
    }

    /// `re.findall` of a pattern without groups.
    pub fn words<'t>(&self, text: &'t str) -> Vec<&'t str> {
        self.all(text).iter().map(Hit::all).collect()
    }

    /// `re.sub` with what `write` makes of each place, where that can go wrong.
    pub fn try_sub<E>(&self, text: &str, mut write: impl FnMut(&Hit) -> Result<String, E>) -> Result<String, E> {
        let (mut out, mut at) = (String::with_capacity(text.len()), 0);
        for hit in self.all(text) {
            out.push_str(&text[at..hit.start()]);
            out.push_str(&write(&hit)?);
            at = hit.end();
        }
        out.push_str(&text[at..]);
        Ok(out)
    }

    pub fn sub(&self, text: &str, mut write: impl FnMut(&Hit) -> String) -> String {
        let done: Result<String, std::convert::Infallible> = self.try_sub(text, |hit| Ok(write(hit)));
        done.unwrap_or_else(|never| match never {})
    }

    /// `re.sub(..., count=1)`.
    pub fn sub_first(&self, text: &str, write: impl FnOnce(&Hit) -> String) -> String {
        match self.find(text) {
            Some(hit) => format!("{}{}{}", &text[..hit.start()], write(&hit), &text[hit.end()..]),
            None => text.to_owned(),
        }
    }

    /// `re.split` of a pattern without groups.
    pub fn split<'t>(&self, text: &'t str) -> Vec<&'t str> {
        let (mut out, mut at) = (Vec::new(), 0);
        for hit in self.all(text) {
            out.push(&text[at..hit.start()]);
            at = hit.end();
        }
        out.push(&text[at..]);
        out
    }

    /// What stands in front of the first place, `split(text, maxsplit=1)[0]`.
    pub fn before<'t>(&self, text: &'t str) -> &'t str {
        self.find(text).map_or(text, |hit| &text[..hit.start()])
    }

    /// What stands behind the last place, `split(text)[-1]`.
    pub fn after<'t>(&self, text: &'t str) -> &'t str {
        self.last(text).map_or(text, |hit| &text[hit.end()..])
    }
}

/// `re.escape`, for a name inside a pattern.
pub fn escaped(name: &str) -> String {
    fancy_regex::escape(name).into_owned()
}
