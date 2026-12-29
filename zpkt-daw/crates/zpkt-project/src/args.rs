//! What `zpkt daw` was told (`zpkt.daw.cli.parse_args`), read as Python's argparse reads it: the same short forms, the
//! same sentences for what is wrong, the same help. `commands.json` holds every command with its options.

use std::collections::{BTreeMap, HashSet};
use std::sync::LazyLock;

use regex::Regex;
use serde::Deserialize;
use serde_json::Value;
use zpkt_base::project::quoted;

use crate::py;

const PROGRAM: &str = "zpkt daw";

#[derive(Debug, Deserialize)]
struct Commands {
    help: String,
    commands: Vec<Command>,
}

#[derive(Debug, Deserialize)]
struct Command {
    name: String,
    help: String,
    options: Vec<Opt>,
    /// Options of which only one may be given.
    #[serde(default)]
    either: Vec<Vec<String>>,
}

#[derive(Debug, Deserialize)]
struct Opt {
    name: String,
    does: Does,
    #[serde(default)]
    flags: Vec<String>,
    /// "?": one or none, "*": any number, "+": one or more. Without it: one.
    #[serde(default)]
    takes: String,
    #[serde(default, rename = "type")]
    kind: String,
    #[serde(default)]
    default: Value,
    #[serde(default)]
    choices: Vec<String>,
}

#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
enum Does {
    Store,
    Yes,
    Append,
    Help,
}

static COMMANDS: LazyLock<Commands> =
    LazyLock::new(|| serde_json::from_str(include_str!("commands.json")).expect("a test holds it against Python's"));

/// Why there is nothing to do, or no more.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum Stop {
    /// Somebody asked for help: it goes to the output, and all is well.
    Help(String),
    /// What was said is wrong: it goes to the error output, and the code is 2.
    Wrong(String),
}

impl Stop {
    /// Say it, and answer the code to end with.
    pub fn told(&self) -> i32 {
        match self {
            Stop::Help(text) => print!("{text}"),
            Stop::Wrong(text) => eprint!("{text}"),
        }
        i32::from(matches!(self, Stop::Wrong(_))) * 2
    }
}

#[derive(Clone, Debug, PartialEq)]
pub enum Given {
    Nothing,
    Yes(bool),
    Whole(i64),
    Number(f64),
    Text(String),
    Texts(Vec<String>),
}

/// One command with what it was given, or what holds without.
#[derive(Clone, Debug, PartialEq)]
pub struct Args {
    pub command: String,
    pub given: BTreeMap<String, Given>,
}

impl Args {
    pub fn text(&self, name: &str) -> Option<&str> {
        if let Some(Given::Text(text)) = self.given.get(name) { Some(text) } else { None }
    }

    pub fn texts(&self, name: &str) -> &[String] {
        if let Some(Given::Texts(texts)) = self.given.get(name) { texts } else { &[] }
    }

    pub fn yes(&self, name: &str) -> bool {
        self.given.get(name) == Some(&Given::Yes(true))
    }

    pub fn whole(&self, name: &str) -> Option<i64> {
        if let Some(Given::Whole(number)) = self.given.get(name) { Some(*number) } else { None }
    }

    pub fn number(&self, name: &str) -> Option<f64> {
        if let Some(Given::Number(number)) = self.given.get(name) { Some(*number) } else { None }
    }
}

/// Is this a command of `zpkt daw` as this program knows it?
pub fn knows(command: &str) -> bool {
    COMMANDS.commands.iter().any(|one| one.name == command)
}

/// What the command line after `zpkt daw` says.
pub fn parse(argv: &[String]) -> std::result::Result<Args, Stop> {
    let top = &*COMMANDS;
    let wrong = |why: String| Stop::Wrong(format!("{}{PROGRAM}: error: {why}\n", usage(&top.help)));
    let mut extra = Vec::new();
    let mut words = argv.iter();
    // Before the command there is only -h. An option that nobody knows is told of once the command was read.
    let command = loop {
        match words.next().map(String::as_str) {
            Some("--") => break words.next().map(String::as_str),
            Some("-h" | "--help" | "--h" | "--he" | "--hel") => return Err(Stop::Help(top.help.clone())),
            Some(word) if word.starts_with("-h") && !word.starts_with("--") => {
                return Err(short_help(word).map_or_else(|| Stop::Help(top.help.clone()), wrong));
            }
            Some(word) if is_option(word) => {
                if let Some(value) = word.strip_prefix("--h").and_then(|rest| Some(rest.split_once('=')?.1)) {
                    return Err(wrong(format!("argument -h/--help: ignored explicit argument {}", quoted(value))));
                }
                extra.push(word.to_owned());
            }
            word => break word,
        }
    };
    let Some(command) = command else {
        return Err(wrong("the following arguments are required: command".into()));
    };
    let Some(known) = top.commands.iter().find(|one| one.name == command) else {
        let names: Vec<String> = top.commands.iter().map(|one| quoted(&one.name)).collect();
        let names = names.join(", ");
        return Err(wrong(format!("argument command: invalid choice: {} (choose from {names})", quoted(command))));
    };
    let rest: Vec<&str> = words.map(String::as_str).collect();
    let (args, unknown) = Parser::new(known, &rest).run()?;
    extra.extend(unknown);
    if extra.is_empty() { Ok(args) } else { Err(wrong(format!("unrecognized arguments: {}", extra.join(" ")))) }
}

/// What is wrong with "-hsomething": -h takes nothing. None where it is help all the same.
fn short_help(word: &str) -> Option<String> {
    let after = &word[2..];
    let bad = after.starts_with('=') || after.starts_with('-');
    bad.then(|| format!("argument -h/--help: ignored explicit argument {}", quoted(after.trim_start_matches('='))))
}

/// The first lines of a help text.
fn usage(help: &str) -> &str {
    help.find("\n\n").map_or(help, |end| &help[..=end])
}

/// Does it look like an option, where none of that name is known?
fn is_option(word: &str) -> bool {
    static NEGATIVE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^-\d+$|^-\d*\.\d+$").expect("it is one"));
    word.len() > 1 && word.starts_with('-') && !NEGATIVE.is_match(word) && !word.contains(' ')
}

/// An option that a word may mean, by its place in the command's list, with what stands behind "=" in the same word.
#[derive(Clone, Debug)]
struct Meant<'a> {
    option: Option<usize>,
    flag: String,
    equals: bool,
    value: Option<&'a str>,
}

struct Parser<'a> {
    command: &'a Command,
    words: &'a [&'a str],
    /// A letter a word: O for an option, A for anything else, - for "--".
    pattern: String,
    options: BTreeMap<usize, Vec<Meant<'a>>>,
    given: BTreeMap<String, Given>,
    seen: HashSet<usize>,
    /// The ones left to fill of those that have no flag.
    places: Vec<usize>,
    extra: Vec<String>,
}

type Parsed<T> = std::result::Result<T, Stop>;

impl<'a> Parser<'a> {
    fn new(command: &'a Command, words: &'a [&'a str]) -> Parser<'a> {
        let given = command.options.iter().filter(|option| option.does != Does::Help);
        let given = given.map(|option| (option.name.clone(), option.without())).collect();
        let places = (0..command.options.len()).filter(|at| command.options[*at].flags.is_empty()).collect();
        let mut parser = Parser {
            command,
            words,
            pattern: String::new(),
            options: BTreeMap::new(),
            given,
            seen: HashSet::new(),
            places,
            extra: Vec::new(),
        };
        let mut plain = false; // everything after "--" is
        for (at, word) in words.iter().enumerate() {
            let meant = if plain { None } else { parser.meant(word) };
            parser.pattern.push(match &meant {
                _ if !plain && *word == "--" => '-',
                None => 'A',
                Some(_) => 'O',
            });
            plain |= *word == "--";
            if let Some(meant) = meant.filter(|_| *word != "--") {
                parser.options.insert(at, meant);
            }
        }
        parser
    }

    fn wrong<T>(&self, why: &str) -> Parsed<T> {
        let Command { name, help, .. } = self.command;
        Err(Stop::Wrong(format!("{}{PROGRAM} {name}: error: {why}\n", usage(help))))
    }

    fn bad<T>(&self, option: usize, why: &str) -> Parsed<T> {
        self.wrong(&format!("argument {}: {why}", self.command.options[option].said()))
    }

    /// Which options a word may mean; None where it is no option.
    fn meant(&self, word: &'a str) -> Option<Vec<Meant<'a>>> {
        if !word.starts_with('-') {
            return None;
        }
        let flags = || {
            let options = self.command.options.iter().enumerate();
            options.flat_map(|(at, option)| option.flags.iter().map(move |flag| (at, flag.as_str())))
        };
        let one =
            |(at, flag): (usize, &str), equals, value| Meant { option: Some(at), flag: flag.into(), equals, value };
        if let Some(found) = flags().find(|(_, flag)| *flag == word) {
            return Some(vec![one(found, false, None)]);
        }
        if word.len() == 1 {
            return None;
        }
        let (name, value) = word.split_once('=').map_or((word, None), |(name, value)| (name, Some(value)));
        let equals = value.is_some();
        if let Some(found) = flags().find(|(_, flag)| equals && *flag == name) {
            return Some(vec![one(found, true, value)]);
        }
        let begins = |(at, flag): (usize, &str)| flag.starts_with(name).then(|| one((at, flag), equals, value));
        let found: Vec<Meant> = if word.starts_with("--") {
            flags().filter_map(begins).collect()
        } else {
            // "-xvalue" is "-x value" where there is an option of one letter.
            let short = word.char_indices().nth(2).map_or(word.len(), |(at, _)| at);
            let joined = |(at, flag): (usize, &str)| {
                let its = flag == &word[..short];
                if its { Some(one((at, flag), false, Some(&word[short..]))) } else { begins((at, flag)) }
            };
            flags().filter_map(joined).collect()
        };
        if !found.is_empty() {
            return Some(found);
        }
        is_option(word).then(|| vec![Meant { option: None, flag: word.into(), equals: false, value: None }])
    }

    fn run(mut self) -> Parsed<(Args, Vec<String>)> {
        let last = self.options.keys().next_back().copied();
        let mut at = 0;
        while last.is_some_and(|last| at <= last) {
            let next = self.options.range(at..).next().map_or(self.words.len(), |(next, _)| *next);
            if at != next {
                let after = self.fill(at)?;
                if after > at {
                    at = after;
                    continue;
                }
                self.extra.extend(self.words[at..next].iter().map(|word| (*word).to_owned()));
                at = next;
            }
            at = self.option(at)?;
        }
        let end = self.fill(at)?;
        self.extra.extend(self.words[end..].iter().map(|word| (*word).to_owned()));
        let options = self.command.options.iter().enumerate();
        let missing = options.filter(|(at, option)| option.needed() && !self.seen.contains(at));
        let missing: Vec<String> = missing.map(|(_, option)| option.said()).collect();
        if !missing.is_empty() {
            return self.wrong(&format!("the following arguments are required: {}", missing.join(", ")));
        }
        Ok((Args { command: self.command.name.clone(), given: self.given }, self.extra))
    }

    /// Take the option at this word. Answers the word after it and what it takes.
    fn option(&mut self, at: usize) -> Parsed<usize> {
        let found = self.options[&at].clone();
        if found.len() > 1 {
            let names: Vec<&str> = found.iter().map(|one| one.flag.as_str()).collect();
            return self.wrong(&format!("ambiguous option: {} could match {}", self.words[at], names.join(", ")));
        }
        let mut meant = found[0].clone();
        let mut flags = Vec::new();
        loop {
            let Some(option) = meant.option else {
                self.extra.push(self.words[at].to_owned());
                return Ok(at + 1);
            };
            let known = &self.command.options[option];
            let Some(value) = meant.value else {
                let long = self.long(option, at + 1)?;
                for one in flags {
                    self.take(one, &[])?;
                }
                self.take(option, &self.words[at + 1..at + 1 + long])?;
                return Ok(at + 1 + long);
            };
            if !known.is_switch() {
                for one in flags {
                    self.take(one, &[])?;
                }
                self.take(option, &[value])?;
                return Ok(at + 1);
            }
            let double = meant.flag[1..].starts_with('-');
            if double || value.is_empty() || meant.equals || value.starts_with('-') {
                return self.bad(option, &format!("ignored explicit argument {}", quoted(value)));
            }
            // More switches of one letter in the same word.
            flags.push(option);
            let letter = value.chars().next().map_or(0, char::len_utf8);
            let flag = format!("-{}", &value[..letter]);
            let next = self.command.options.iter().position(|option| option.flags.contains(&flag));
            let Some(next) = next else {
                self.extra.push(format!("-{value}"));
                for one in flags {
                    self.take(one, &[])?;
                }
                return Ok(at + 1);
            };
            let rest = &value[letter..];
            meant = Meant {
                option: Some(next),
                flag,
                equals: rest.starts_with('='),
                value: (!rest.is_empty()).then(|| rest.strip_prefix('=').unwrap_or(rest)),
            };
        }
    }

    /// How many of the words from `from` on the option takes.
    fn long(&self, option: usize, from: usize) -> Parsed<usize> {
        let known = &self.command.options[option];
        let there = self.pattern[from.min(self.pattern.len())..].bytes().take_while(|kind| *kind == b'A').count();
        if known.is_switch() {
            return Ok(0);
        }
        match (known.takes.as_str(), there) {
            ("", 0) => self.bad(option, "expected one argument"),
            ("+", 0) => self.bad(option, "expected at least one argument"),
            ("" | "?", some) => Ok(some.min(1)),
            (_, some) => Ok(some),
        }
    }

    /// Give the words from `from` on to the ones that have no flag, as many as fit. Answers the word after them.
    fn fill(&mut self, from: usize) -> Parsed<usize> {
        let words = &self.pattern[from..];
        let mut long: Vec<usize> = Vec::new();
        for count in (1..=self.places.len()).rev() {
            let pattern: String = self.places[..count].iter().map(|at| self.command.options[*at].pattern()).collect();
            let pattern = Regex::new(&format!("^{pattern}")).expect("it is made of our own");
            if let Some(found) = pattern.captures(words) {
                long = found.iter().skip(1).map(|part| part.map_or(0, |part| part.len())).collect();
                if words[found[0].len()..].starts_with('O') {
                    while long.last() == Some(&0) {
                        long.pop();
                    }
                }
                break;
            }
        }
        let mut at = from;
        let left = self.places.split_off(long.len());
        for (option, long) in std::mem::replace(&mut self.places, left).into_iter().zip(long) {
            let mut words = self.words[at..at + long].to_vec();
            if self.pattern[at..at + long].contains('-') {
                let mark = words.iter().position(|word| *word == "--").expect("the pattern has it");
                words.remove(mark);
            }
            at += long;
            self.take(option, &words)?;
        }
        Ok(at)
    }

    fn take(&mut self, option: usize, words: &[&str]) -> Parsed<()> {
        let known = &self.command.options[option];
        let value = self.value(option, words)?;
        if !(known.flags.is_empty() && words.is_empty()) {
            for group in self.command.either.iter().filter(|group| group.contains(&known.name)) {
                for name in group.iter().filter(|name| **name != known.name) {
                    let options = self.command.options.iter();
                    let other = options.enumerate().find(|(_, option)| option.name == *name);
                    if let Some((_, other)) = other.filter(|(at, _)| self.seen.contains(at)) {
                        return self.bad(option, &format!("not allowed with argument {}", other.said()));
                    }
                }
            }
        }
        self.seen.insert(option);
        match (known.does, value) {
            (Does::Help, _) => return Err(Stop::Help(self.command.help.clone())),
            (Does::Yes, _) => drop(self.given.insert(known.name.clone(), Given::Yes(true))),
            (Does::Append, Given::Text(one)) => {
                let held = self.given.get_mut(&known.name);
                if let Some(Given::Texts(held)) = held {
                    held.push(one);
                } else {
                    self.given.insert(known.name.clone(), Given::Texts(vec![one]));
                }
            }
            (_, value) => drop(self.given.insert(known.name.clone(), value)),
        }
        Ok(())
    }

    fn value(&self, option: usize, words: &[&str]) -> Parsed<Given> {
        let known = &self.command.options[option];
        let one = |word: &str| -> Parsed<Given> {
            let made = match known.kind.as_str() {
                "int" => py::int(word).ok().map(Given::Whole),
                "float" => py::float(word).map(Given::Number),
                _ => Some(Given::Text(word.to_owned())),
            };
            let Some(made) = made else {
                return self.bad(option, &format!("invalid {} value: {}", known.kind, quoted(word)));
            };
            if !known.choices.is_empty() && !known.choices.iter().any(|choice| choice == word) {
                let choices: Vec<String> = known.choices.iter().map(|choice| quoted(choice)).collect();
                let choices = choices.join(", ");
                return self.bad(option, &format!("invalid choice: {} (choose from {choices})", quoted(word)));
            }
            Ok(made)
        };
        match (known.takes.as_str(), words) {
            ("" | "?", [word]) => one(word),
            ("*" | "+", words) => Ok(Given::Texts(words.iter().map(|word| (*word).to_owned()).collect())),
            _ => Ok(known.without()),
        }
    }
}

impl Opt {
    /// How a message names it.
    fn said(&self) -> String {
        if self.flags.is_empty() { self.name.clone() } else { self.flags.join("/") }
    }

    fn is_switch(&self) -> bool {
        matches!(self.does, Does::Yes | Does::Help)
    }

    fn needed(&self) -> bool {
        self.flags.is_empty() && matches!(self.takes.as_str(), "" | "+")
    }

    /// The words it takes, where it has no flag.
    fn pattern(&self) -> &'static str {
        match self.takes.as_str() {
            "" => "(-*A-*)",
            "?" => "(-*A?-*)",
            "+" => "(-*A[A-]*)",
            _ => "(-*[A-]*)",
        }
    }

    /// What holds when it is not given.
    fn without(&self) -> Given {
        match (&self.default, self.does) {
            (_, Does::Yes) => Given::Yes(false),
            (Value::String(text), _) => Given::Text(text.clone()),
            (Value::Number(number), _) if self.kind == "int" => Given::Whole(number.as_i64().unwrap_or_default()),
            (Value::Number(number), _) => Given::Number(number.as_f64().unwrap_or_default()),
            (Value::Array(_), _) => Given::Texts(Vec::new()),
            _ => Given::Nothing,
        }
    }
}
