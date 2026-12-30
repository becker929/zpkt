//! For `tests/daw/test_chat_in_rust.py`: what Python asks of the chat's parts here, a line of JSON for each call, and a line
//! back.

use std::cell::RefCell;
use std::collections::{BTreeSet, HashMap, HashSet};
use std::io::{BufRead, Write};

use serde_json::{Value, json};
use zpkt_base::project::text;
use zpkt_base::rig::Rig;
use zpkt_chat::beats::Beats;
use zpkt_chat::chat::{Chat, How, Turn};
use zpkt_chat::ears::Gone;
use zpkt_chat::kinds::{Kind, Needed};
use zpkt_chat::sound::{cut, loud_bars};
use zpkt_chat::{
    Wrong, beats, checks, ears, heard, hears, kinds, knobs, offline, order, play, solo, standing, timeline, tracks,
    words,
};
use zpkt_project::runs;
use zpkt_words::orders::{Edit, pair_of};
use zpkt_words::say_several::Song;
use zpkt_words::{Project, Row};

fn rows(value: &Value) -> Vec<Row> {
    value.as_array().into_iter().flatten().filter_map(Value::as_object).cloned().collect()
}

fn texts(value: &Value) -> Vec<String> {
    value.as_array().into_iter().flatten().filter_map(Value::as_str).map(str::to_owned).collect()
}

fn no(why: &Wrong) -> Value {
    json!({"no": why.why, "never": why.never})
}

/// Edits as the conversation has them, with the switch on and off.
fn told(edits: &[Edit]) -> Value {
    let all = |tells: &[String]| edits.iter().map(|edit| kinds::told(edit, tells)).collect::<Vec<_>>();
    json!([all(&[]), all(&["knobs".to_owned()])])
}

/// What an edit of the model's becomes, and what is said of it.
fn edited(project: &Project, state: &Row, raw: &Edit, asked: &Value) -> Result<Value, Wrong> {
    let (song, said) = (checks::song_of(state), asked["text"].as_str().unwrap_or(""));
    let into: HashMap<String, String> =
        words::tracks(state).iter().map(|t| (text(t, "name").into(), text(t, "into").into())).collect();
    let kind = kinds::of(raw);
    let made = kind.map_or_else(|| words::edits_of(raw, state), |kind| kind.edits(raw, project, state))?;
    let sound = asked["sound"].as_str().and_then(|file| cut(file, 0.0, None, 120.0));
    let fits = |edit: Edit| match kind {
        Some(kind) => kind.fits(edit, &mut |_| sound.clone()),
        None => edit,
    };
    let made: Vec<Edit> = made.into_iter().map(fits).collect();
    let (after, lines) = words::tried(project, &made)?;
    let after = words::state(&after);
    let both: Vec<(Edit, Edit)> = made.iter().map(|edit| (raw.clone(), edit.clone())).collect();
    Ok(json!({
        "made": made, "lines": lines, "words": words::in_words(&made, state, &after, false),
        "short": words::in_words(&made, state, &after, true), "told": told(&made),
        "doubt": made.iter().map(|edit| kind.map_or(String::new(), |kind| kind.doubt(said, raw, edit, project))).collect::<Vec<_>>(),
        "round": words::for_a_round(&made, &after, words::place_of(&made, &after, ears::pair(&asked["last"])), 8),
        "alone": checks::left_alone(state, said, &made),
        "plain": made.iter().map(words::in_plain).collect::<Vec<_>>(),
        "place": words::place_of(&made, &after, ears::pair(&asked["last"])),
        "hush": ears::unheard(&made, state, &after), "said": checks::as_said(&song, said, &made),
        "doubts": checks::doubts(&song, said, &both, &rows(&asked["before"]), &into, asked["one_of"] == true),
    }))
}

fn answer(asked: &Value) -> Result<Value, Wrong> {
    let project = || Project { dir: text(&asked["project"], "dir").into(), data: asked["project"]["data"].clone() };
    let said = asked["text"].as_str().unwrap_or("");
    let (before, edits) = (rows(&asked["before"]), rows(&asked["edits"]));
    let state = || {
        let mut state = words::state(&project());
        for name in ["sections", "lately", "put", "moved"] {
            state.extend(asked.get(name).map(|value| (name.to_owned(), value.clone())));
        }
        state
    };
    Ok(match asked["call"].as_str().unwrap_or("") {
        "song" => json!([state(), words::told(&state())]),
        "read" => {
            let (edits, words, broken) = words::read(said);
            json!([edits, words, broken])
        }
        "short" => json!(ears::short(said)),
        "text" => {
            let state = state();
            let song = checks::song_of(&state);
            let roles: BTreeSet<&str> = words::tracks(&state).iter().map(|t| text(t, "role")).collect();
            json!([
                checks::vague(&song, said),
                checks::left_out(&song, said, &roles),
                words::question(said, &before, &state, &texts(&asked["tells"]), ""),
                words::parts_of(said),
                words::sentences(said),
                offline::why_not(&song, said),
                words::parts_named(said, song.bars),
                words::places_of(said, &state),
                checks::sized(&song, said),
                [checks::without_names(&song, said, true), checks::without_names(&song, said, false)],
                hears::yes(said),
            ])
        }
        "kinds" => {
            let (project, state) = (project(), state());
            let own = |kind: &&dyn Kind| {
                let forms =
                    if kind.leaves().is_empty() { kind.forms(said, &project, &state, &before) } else { String::new() };
                json!([kind.name(), kind.wanted(said, &state, &before), kind.ways(said, &state), forms, kind.leaves()])
            };
            let about = knobs::about(said, &state, texts(&asked["tells"]));
            json!([kinds::every().iter().map(own).collect::<Vec<_>>(), about])
        }
        "gone" => {
            let gone = |name: &str| texts(&asked[name]).iter().filter_map(|line| ears::gone(line)).collect::<Vec<_>>();
            let edited: HashSet<String> = texts(&asked["edited"]).into_iter().collect();
            let hush: Vec<(String, String)> = serde_json::from_value(asked["hush"].clone()).unwrap_or_default();
            json!([
                gone("lines").iter().map(Gone::row).collect::<Vec<_>>(),
                ears::missing(&gone("lines"), &gone("last"), &edited),
                ears::hushed(&hush, edited.len())
            ])
        }
        // what a message is, where no model is asked for it
        "alone" => {
            let state = state();
            let names: Vec<String> = words::tracks(&state).iter().map(|t| text(t, "name").to_owned()).collect();
            let given = order::given(&before, &names);
            let bars = ears::pair(&asked["bars"]).unwrap_or((1, 4));
            let what = heard::wanted(said, &before);
            let meant = order::in_names(said, &given, asked["alone"].as_str().unwrap_or(""), &names);
            json!([
                play::wanted(said, &state, &play::Now::default()),
                what.map(|what| format!("{what:?}").to_lowercase()).unwrap_or_default(),
                what.map(|what| heard::answer(what, &state, bars, &texts(&asked["shut"]))),
                heard::put_right(said, &state),
                [solo::wanted(said, &state), solo::in_order(said)],
                solo::bars_of(said, &state, 8),
                solo::tracks_of(said, &state, bars, &given),
                given,
                meant.unwrap_or_else(|why| format!("NO {}", why.why)),
                tracks::now_called(said, &state),
                checks::options(said, false),
                checks::of_all(said),
                checks::all_on(said, &project(), &edits),
                checks::all_off(said, &state, &state, &edits),
                words::busiest(&state),
                heard::also_asked(said, &state, bars),
                checks::kinds_muted(said, &state),
                checks::all_of_a_kind(said, &state, &state, &edits),
            ])
        }
        "readings" => json!(words::readings(&texts(&asked["texts"]))),
        "clips" => {
            let (project, state) = (project(), state());
            let needs = Needed::by(said, &state, &before, &[]);
            json!([
                needs.forms(said, &project, &state, &before),
                words::clips_of(said, &project, &state),
                words::tracks(&state).iter().map(|t| words::clips_told(&project, text(t, "name"))).collect::<Vec<_>>(),
                checks::undone(&checks::song_of(&state), said, &edits),
                beats::last_moved(&before),
                tracks::with_names_of_now(&before, &state),
                texts(&asked["texts"])
                    .into_iter()
                    .map(|one| Beats.readings(said, words::readings(&[one]), &project, &state))
                    .collect::<Vec<_>>(),
                beats::put_there(&before, &texts(&asked["lately"])),
                edits.iter().map(|edit| Beats.checked(edit, edit)).collect::<Vec<_>>(),
            ])
        }
        // the rules that stand after these messages, before the one that is asked now
        "standing" => {
            let rules = standing::after(&before, said, &state());
            json!([
                rules.iter().map(|rule| &rule.says).collect::<Vec<_>>(),
                standing::told(&rules, &rows(&asked["seen"]))
            ])
        }
        "bars" => {
            let own = state();
            let made: Vec<Vec<Edit>> = asked["made"].as_array().into_iter().flatten().map(rows).collect();
            let here = words::listened(&asked["here"], 24);
            json!([
                here,
                here.map(|here| made.iter().map(|edits| words::heard_in(edits, &[&own], here)).collect::<Vec<_>>()),
                words::for_all(&made, &[&own], here)
            ])
        }
        // a message as the page sends it, with what the person listens to
        "say" => {
            let (rig, news) = (Rig::now()?, RefCell::<Vec<String>>::default());
            let own = rig.clone();
            let load = move || Ok(runs::find(&own, "Secret name")?);
            let chat = Chat::new(rig, Box::new(load))?;
            let tell = |what: &str, _: &Turn| news.borrow_mut().push(what.to_owned());
            let turn = match asked["keep"].as_str() {
                Some(name) => chat.keep(asked["id"].as_i64().unwrap_or(0), name, &tell)?,
                None => {
                    let versions = asked["versions"].as_u64().map(|n| n as usize);
                    let how = How { versions, here: asked["here"].clone(), named: asked["named"] == true };
                    chat.say(said, &tell, &how)?
                }
            };
            let news: Vec<String> = news.into_inner();
            json!([turn.row(), news])
        }
        "asks" => json!(kinds::asks(&project(), &edits)),
        "timeline" => json!(timeline::view(&project())),
        "outline" => timeline::outline(said.as_ref(), 50)?,
        "said" => json!([hears::said_before(&texts(&asked["prompts"])), hears::left_here(&edits)]),
        "loud" => json!(loud_bars(said.as_ref(), asked["tempo"].as_f64().unwrap_or(120.0))),
        "edits" => {
            let (project, state) = (project(), state());
            let each = edits.iter().map(|raw| edited(&project, &state, raw, asked).unwrap_or_else(|why| no(&why)));
            json!(each.collect::<Vec<_>>())
        }
        "doubts" => {
            let row = &asked["song"];
            let sections = row["sections"].as_object().cloned().unwrap_or_default();
            let song = Song {
                tracks: texts(&row["tracks"]),
                returns: texts(&row["returns"]),
                bars: row["bars"].as_i64().unwrap_or(1),
                sections: sections.into_iter().filter_map(|(name, bars)| Some((name, pair_of(&bars)?))).collect(),
                ..Song::default()
            };
            let twice: Vec<(Edit, Edit)> = edits.iter().map(|edit| (edit.clone(), edit.clone())).collect();
            json!(checks::doubts(&song, said, &twice, &before, &HashMap::new(), false))
        }
        other => return Err(Wrong::new(format!("there is no call {other}"))),
    })
}

fn main() {
    for line in std::io::stdin().lock().lines() {
        let asked: Value = serde_json::from_str(&line.expect("who asks is there")).expect("a line of JSON");
        let mut out = std::io::stdout().lock();
        let told = json!({"done": answer(&asked).unwrap_or_else(|why| no(&why))});
        writeln!(out, "{told}").and_then(|()| out.flush()).expect("who asks is there");
    }
}
