//! A Live set's XML, read, changed and written back as Python's `xml.etree.ElementTree` does it, to the byte: a blob's
//! name is made from what `ET.tostring` writes.

use std::collections::{HashMap, HashSet};
use std::sync::Arc;

use zpkt_base::{Error, Result};

#[derive(Clone, Debug)]
struct Node {
    tag: Arc<str>,
    attrs: Vec<(Arc<str>, String)>,
    text: String,
    tail: String,
    children: Vec<usize>,
    parent: Option<usize>,
}

/// A document, or a part of one that was copied out. Its elements are numbered; 0 is the root.
#[derive(Clone, Debug)]
pub struct Tree {
    nodes: Vec<Node>,
}

/// One element of a tree.
#[derive(Clone, Copy)]
pub struct Elem<'a> {
    tree: &'a Tree,
    pub at: usize,
}

impl PartialEq for Elem<'_> {
    fn eq(&self, other: &Self) -> bool {
        self.at == other.at && std::ptr::eq(self.tree, other.tree)
    }
}

/// Strips an optional leading UTF-8 byte order mark.
fn strip_bom(xml: &str) -> &str {
    xml.strip_prefix('\u{feff}').unwrap_or(xml)
}

impl Tree {
    pub fn parse(xml: &[u8]) -> Result<Tree> {
        let xml = std::str::from_utf8(xml).map_err(|why| Error(format!("not XML: {why}")))?;
        // expat takes a byte order mark in front.
        let xml = strip_bom(xml);
        let document = roxmltree::Document::parse(xml).map_err(|why| Error(format!("not XML: {why}")))?;
        let mut names = Names::default();
        let mut tree = Tree { nodes: Vec::new() };
        // Not by recursion: a set nests its racks as deep as somebody likes.
        let mut open: Vec<(roxmltree::Node, usize)> = Vec::new();
        tree.add(document.root_element(), None, &mut names);
        open.push((document.root_element(), 0));
        while let Some((from, at)) = open.pop() {
            let mut last = None;
            for child in from.children() {
                if child.is_element() {
                    let new = tree.add(child, Some(at), &mut names);
                    tree.nodes[at].children.push(new);
                    open.push((child, new));
                    last = Some(new);
                } else if child.is_text() {
                    let text = child.text().unwrap_or_default();
                    match last {
                        Some(last) => tree.nodes[last].tail.push_str(text),
                        None => tree.nodes[at].text.push_str(text),
                    }
                }
            }
        }
        Ok(tree)
    }

    fn add(&mut self, from: roxmltree::Node, parent: Option<usize>, names: &mut Names) -> usize {
        let tag = names.one(from.tag_name().name());
        let attrs = from.attributes().map(|one| (names.one(one.name()), one.value().to_owned())).collect();
        self.nodes.push(Node { tag, attrs, text: String::new(), tail: String::new(), children: Vec::new(), parent });
        self.nodes.len() - 1
    }

    pub fn root(&self) -> Elem<'_> {
        self.elem(0)
    }

    pub fn elem(&self, at: usize) -> Elem<'_> {
        Elem { tree: self, at }
    }

    /// `elem.set(name, value)`.
    pub fn set(&mut self, at: usize, name: &str, value: &str) {
        let Some(node) = self.nodes.get_mut(at) else { return };
        let attrs = &mut node.attrs;
        match attrs.iter_mut().find(|(key, _)| &**key == name) {
            Some((_, held)) => value.clone_into(held),
            None => attrs.push((name.into(), value.to_owned())),
        }
    }

    /// Take an element out of the one that holds it, with the text behind it.
    pub fn remove(&mut self, at: usize) {
        let Some(node) = self.nodes.get_mut(at) else { return };
        if let Some(parent) = node.parent.take() {
            self.nodes[parent].children.retain(|child| *child != at);
        }
    }
}

/// One text for each name: a set has some hundred names, and millions of elements.
#[derive(Default)]
struct Names(HashMap<String, Arc<str>>);

impl Names {
    fn one(&mut self, name: &str) -> Arc<str> {
        if let Some(held) = self.0.get(name) {
            return held.clone();
        }
        let made: Arc<str> = name.into();
        self.0.insert(name.to_owned(), made.clone());
        made
    }
}

impl<'a> Elem<'a> {
    fn node(self) -> &'a Node {
        &self.tree.nodes[self.at]
    }

    fn to(self, at: usize) -> Elem<'a> {
        Elem { tree: self.tree, at }
    }

    pub fn tag(self) -> &'a str {
        &self.node().tag
    }

    pub fn text(self) -> &'a str {
        &self.node().text
    }

    pub fn parent(self) -> Option<Elem<'a>> {
        self.node().parent.map(|at| self.to(at))
    }

    /// `elem.attrib.get(name)`.
    pub fn get(self, name: &str) -> Option<&'a str> {
        self.node().attrs.iter().find(|(key, _)| &**key == name).map(|(_, value)| value.as_str())
    }

    /// `elem.attrib[name]`.
    pub fn need(self, name: &str) -> Result<&'a str> {
        self.get(name).ok_or_else(|| Error(format!("a {} of the set has no {name}", self.tag())))
    }

    pub fn children(self) -> impl DoubleEndedIterator<Item = Elem<'a>> + ExactSizeIterator {
        self.node().children.iter().map(move |at| self.to(*at))
    }

    /// The element and everything in it, in the order of the text.
    pub fn iter(self) -> impl Iterator<Item = Elem<'a>> {
        let mut open = vec![self.at];
        std::iter::from_fn(move || {
            let at = open.pop()?;
            open.extend(self.tree.nodes[at].children.iter().rev());
            Some(self.to(at))
        })
    }

    pub fn iter_tag(self, tag: &str) -> impl Iterator<Item = Elem<'a>> {
        self.iter().filter(move |elem| elem.tag() == tag)
    }

    /// `elem.find(path)`, for a path of names and `*`.
    pub fn find(self, path: &str) -> Option<Elem<'a>> {
        let (first, rest) = path.split_once('/').map_or((path, None), |(first, rest)| (first, Some(rest)));
        let mut here = self.children().filter(|child| first == "*" || child.tag() == first);
        match rest {
            None => here.next(),
            Some(rest) => here.find_map(|child| child.find(rest)),
        }
    }

    /// `elem.findall(path)`, for a path of names and `*`.
    pub fn findall(self, path: &str) -> Vec<Elem<'a>> {
        let mut found = vec![self];
        for name in path.split('/') {
            found = found.iter().flat_map(|elem| elem.children()).filter(|e| name == "*" || e.tag() == name).collect();
        }
        found
    }

    /// `elem.findall(path)` for a path that a person wrote, with everything ElementTree knows of a path without
    /// brackets: `.`, `..`, `//` and a `/` at the end. None: it takes no such path.
    pub fn findall_any(self, path: &str) -> Option<Vec<Elem<'a>>> {
        let steps = parse_xpath_steps(path)?;
        let mut found = vec![self];
        for (name, deep) in steps {
            let is = |elem: &Elem| name == "*" || elem.tag() == name;
            found = match name.as_str() {
                "." => found,
                ".." => {
                    let mut seen = HashSet::new();
                    let up = found.iter().filter(|elem| elem.at != self.at).filter_map(|elem| elem.parent());
                    up.filter(|elem| seen.insert(elem.at)).collect()
                }
                _ if deep => found.iter().flat_map(|elem| elem.iter().skip(1)).filter(is).collect(),
                _ => found.iter().flat_map(|elem| elem.children()).filter(is).collect(),
            };
        }
        Some(found)
    }

    /// `copy.deepcopy(elem)`: a tree of its own, with this element as its root.
    pub fn copied(self) -> Tree {
        let mut nodes: Vec<Node> = Vec::new();
        let mut open = vec![(self.at, None)];
        while let Some((at, parent)) = open.pop() {
            let new = nodes.len();
            let old = &self.tree.nodes[at];
            nodes.push(Node { children: Vec::new(), parent, ..old.clone() });
            if let Some(parent) = parent {
                nodes[parent].children.push(new);
            }
            open.extend(old.children.iter().rev().map(|child| (*child, Some(new))));
        }
        Tree { nodes }
    }

    /// `ET.tostring(elem)`: in ASCII, and with the text behind the element.
    pub fn to_bytes(self) -> Vec<u8> {
        self.bytes_without(&[])
    }

    /// The same without some of the elements in it.
    pub fn bytes_without(self, gone: &[usize]) -> Vec<u8> {
        enum Step {
            Open(usize),
            Close(usize),
        }
        let mut out = Vec::new();
        let mut steps = vec![Step::Open(self.at)];
        while let Some(step) = steps.pop() {
            match step {
                Step::Open(at) => {
                    let node = &self.tree.nodes[at];
                    out.push(b'<');
                    ascii(&mut out, &node.tag, false, false);
                    for (key, value) in &node.attrs {
                        out.push(b' ');
                        ascii(&mut out, key, false, false);
                        out.extend(b"=\"");
                        ascii(&mut out, value, true, true);
                        out.push(b'"');
                    }
                    let inside = node.children.iter().rev().filter(|child| !gone.contains(child));
                    let before = steps.len();
                    steps.push(Step::Close(at));
                    steps.extend(inside.map(|child| Step::Open(*child)));
                    if node.text.is_empty() && steps.len() == before + 1 {
                        steps.pop();
                        out.extend(b" />");
                        ascii(&mut out, &node.tail, true, false);
                        continue;
                    }
                    out.push(b'>');
                    ascii(&mut out, &node.text, true, false);
                }
                Step::Close(at) => {
                    let node = &self.tree.nodes[at];
                    out.extend(b"</");
                    ascii(&mut out, &node.tag, false, false);
                    out.push(b'>');
                    ascii(&mut out, &node.tail, true, false);
                }
            }
        }
        out
    }
}

/// Parses a simplified ElementTree XPath expression into `(segment, is_descendant)` steps.
fn parse_xpath_steps(path: &str) -> Option<Vec<(String, bool)>> {
    if path.is_empty() || path.starts_with('/') {
        return None;
    }
    let path = if path.ends_with('/') { format!("{path}*") } else { path.to_owned() };
    let mut steps = Vec::new();
    let mut deep = false;
    for name in path.split('/') {
        if name.is_empty() {
            if deep {
                return None; // three slashes in a row
            }
            deep = true;
            continue;
        }
        if deep && (name == "." || name == "..") {
            return None;
        }
        steps.push((name.to_owned(), deep));
        deep = false;
    }
    if deep {
        return None;
    }
    Some(steps)
}

fn ascii(out: &mut Vec<u8>, text: &str, escape: bool, attribute: bool) {
    let plain = |byte: &u8| byte.is_ascii() && !matches!(byte, b'&' | b'<' | b'>' | b'"' | b'\r' | b'\n' | b'\t');
    if text.as_bytes().iter().all(plain) {
        return out.extend(text.as_bytes());
    }
    for ch in text.chars() {
        match ch {
            '&' if escape => out.extend(b"&amp;"),
            '<' if escape => out.extend(b"&lt;"),
            '>' if escape => out.extend(b"&gt;"),
            '"' if attribute => out.extend(b"&quot;"),
            '\r' if attribute => out.extend(b"&#13;"),
            '\n' if attribute => out.extend(b"&#10;"),
            '\t' if attribute => out.extend(b"&#09;"),
            ch if ch.is_ascii() => out.push(ch as u8),
            ch => out.extend(format!("&#{};", u32::from(ch)).as_bytes()),
        }
    }
}

// ---- what the importer asks of an element ----------------------------------------------------------------------------

/// The value at a path from here (`importer._v`).
pub fn value<'a>(elem: Option<Elem<'a>>, path: &str, default: &'a str) -> &'a str {
    elem.and_then(|elem| elem.find(path)).and_then(|found| found.get("Value")).unwrap_or(default)
}

/// The same as a number; the default where it does not read as one (`importer._f`).
pub fn number(elem: Option<Elem>, path: &str, default: f64) -> f64 {
    elem.and_then(|elem| elem.find(path)?.get("Value")).and_then(crate::py::float).unwrap_or(default)
}

/// The value of a setting: its `Manual`'s, or its own (`native._value`).
pub fn setting<'a>(elem: Elem<'a>, path: &str, default: &'a str) -> &'a str {
    let Some(found) = elem.find(path) else { return default };
    found.find("Manual").unwrap_or(found).get("Value").unwrap_or(default)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parse_bom_xpath_mutations_and_serialization() {
        let raw = "\u{feff}<Root><Track Id=\"1\"><Gain><Manual Value=\"0.75\" /></Gain></Track><Track Id=\"2\"><Gain Value=\"0.5\" /></Track></Root>";
        let mut tree = Tree::parse(raw.as_bytes()).unwrap();
        assert_eq!(strip_bom("\u{feff}<a></a>"), "<a></a>");
        assert_eq!(value(Some(tree.root()), "Track/Gain/Manual", "0"), "0.75");
        assert_eq!(number(Some(tree.root()), "Track/Gain/Manual", 0.0), 0.75);
        assert_eq!(setting(tree.root(), "Track/Gain", "0"), "0.75");

        // XPath parsing & invalid paths
        assert!(parse_xpath_steps("").is_none());
        assert!(parse_xpath_steps("/Track").is_none());
        assert!(parse_xpath_steps("a///b").is_none());
        assert!(parse_xpath_steps("a//..").is_none());
        assert_eq!(tree.root().findall_any(".//Gain").unwrap().len(), 2);
        assert_eq!(tree.root().findall_any("Track/Gain/..").unwrap().len(), 2);
        assert_eq!(tree.root().findall_any("Track/").unwrap().len(), 2);

        // Out-of-bounds set/remove must be safe no-ops
        tree.set(999, "K", "V");
        tree.remove(999);

        // Copied subtree & bytes_without
        let second_track = tree.root().findall("Track")[1].at;
        let without = String::from_utf8(tree.root().bytes_without(&[second_track])).unwrap();
        assert!(without.contains("Id=\"1\""));
        assert!(!without.contains("Id=\"2\""));
        let copied = tree.elem(second_track).copied();
        assert_eq!(copied.root().get("Id"), Some("2"));
    }

    struct Rng(u64);
    impl Rng {
        fn next_u64(&mut self) -> u64 {
            let mut x = self.0;
            x ^= x << 13;
            x ^= x >> 7;
            x ^= x << 17;
            self.0 = x;
            x
        }
        fn range(&mut self, max: usize) -> usize {
            if max == 0 { 0 } else { (self.next_u64() as usize) % max }
        }
        fn text(&mut self, max_len: usize) -> String {
            const CHARS: &[char] = &['a', 'b', '1', '&', '<', '>', '"', '\r', '\n', '\t', ' ', '/', '.', '*', 'é', '♪'];
            let len = self.range(max_len + 1);
            (0..len).map(|_| CHARS[self.range(CHARS.len())]).collect()
        }
    }

    #[test]
    fn fuzz_xml_pure_core() {
        let mut rng = Rng(0x786d_6c5f_6675_7a7a);
        let base = Tree::parse(b"<R><A><B Value=\"1\" /></A><C /></R>").unwrap();
        for _ in 0..1000 {
            let s1 = rng.text(32);
            let s2 = rng.text(32);

            // Attribute & text escaping always produces valid ASCII XML that round-trips
            let mut tree = base.clone();
            tree.set(0, "Attr", &s1);
            let bytes = tree.root().to_bytes();
            assert!(bytes.is_ascii());
            let reparsed = Tree::parse(&bytes).unwrap();
            assert_eq!(reparsed.root().get("Attr"), Some(s1.as_str()));

            // Arbitrary raw bytes and XPath strings never panic
            let _ = Tree::parse(s1.as_bytes());
            let _ = parse_xpath_steps(&s2);
            let _ = base.root().findall_any(&s2);
            let _ = base.root().find(&s2);
            let _ = base.root().findall(&s2);
            let _ = value(Some(base.root()), &s2, "def");
            let _ = number(Some(base.root()), &s2, 0.0);
            let _ = setting(base.root(), &s2, "def");
        }
    }
}
