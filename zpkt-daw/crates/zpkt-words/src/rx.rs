//! Patterns as Python's `re` reads them, look-around and back-references too, and the few calls that zpkt makes of them.

use std::borrow::Cow;
use std::ops::Range;
use std::sync::LazyLock;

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
    groups: Vec<Option<Range<usize>>>,
    names: Vec<(String, usize)>,
}

/// A text, or a pattern, as Python tells letters from the rest: "½" is part of a word there and an accent that stands alone
/// is not, and Rust has both the other way. One of the right kind and of the same length takes the place of each.
fn as_python_sees(text: &str) -> Cow<'_, str> {
    static ODD: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"[\w--[\p{L}\p{N}_]]|([[\p{L}\p{N}]--\w])").expect("a pattern that can be read"));
    if text.is_ascii() {
        return Cow::Borrowed(text);
    }
    ODD.replace_all(text, |odd: &Captures<str>| {
        let long = odd.get(0).map_or(0, |all| all.as_str().len());
        if odd.get(1).is_some() { ["ª", "ꀀ", "𐀀"][long - 2] } else { ["¶", "※", "🥁"][long - 2] }
    })
}

impl<'t> Hit<'t> {
    pub fn range(&self) -> Range<usize> {
        let whole = self.groups[0].clone();
        whole.expect("a hit has a place")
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
        self.span(n).map(|place| &self.text[place])
    }

    pub fn span(&self, n: usize) -> Option<Range<usize>> {
        self.groups.get(n).cloned().flatten()
    }

    pub fn name(&self, name: &str) -> Option<&'t str> {
        self.names.iter().find(|(own, _)| own == name).and_then(|(_, n)| self.get(*n))
    }

    /// A group that is always there.
    pub fn at(&self, n: usize) -> &'t str {
        self.get(n).unwrap_or("")
    }
}

impl Rx {
    pub fn new(pattern: impl AsRef<str>) -> Rx {
        let pattern = pattern.as_ref();
        let made = RegexBuilder::new(&as_python_sees(pattern)).backtrack_limit(50_000_000).build();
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
        let seen = as_python_sees(text);
        self.0.captures_from_pos(&*seen, begin).ok().flatten().map(|groups| self.hit(text, &groups))
    }

    fn hit<'t>(&self, text: &'t str, groups: &Captures<str>) -> Hit<'t> {
        let names = self.0.capture_names().enumerate().filter_map(|(n, name)| Some((name?.to_owned(), n)));
        let groups = groups.iter().map(|group| group.map(|group| group.start()..group.end())).collect();
        Hit { text, groups, names: names.collect() }
    }

    pub fn all<'t>(&self, text: &'t str) -> Vec<Hit<'t>> {
        self.0
            .captures_iter(&*as_python_sees(text))
            .map_while(Result::ok)
            .map(|groups| self.hit(text, &groups))
            .collect()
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_word_ends_where_it_does_in_python() {
        let word = Rx::new(r"\b3\b");
        assert!(word.has("down 3 dB") && !word.has("down 3½") && !word.has("3²") && word.has("3\u{301} dB"));
        assert_eq!(Rx::new(r"\w+").words("a½ e\u{301}x ⅔c"), ["a½", "e", "x", "⅔c"]);
        assert_eq!(
            Rx::new(format!("(?i)(?P<own>{})", escaped("Pad ½"))).find("the pad ½").unwrap().name("own"),
            Some("pad ½")
        );
    }
}
