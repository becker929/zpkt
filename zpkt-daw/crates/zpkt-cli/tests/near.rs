//! What zpkt plays in place of Live's own (`zpkt_project::near`), by `zpkt daw render` itself, on made-up songs.

use std::path::Path;
use std::sync::{Arc, Mutex};

use serde_json::{Value, json};
use zpkt_base::rig::Rig;
use zpkt_base::{Project, audio};
use zpkt_project::args;
use zpkt_render::command::{self, Talk};
use zpkt_render::pool::Scratch;

const RATE: f64 = 44100.0;

struct Song {
    folder: Scratch,
    rig: Rig,
}

impl Song {
    fn new(name: &str, tracks: impl FnOnce(&Project, &Path) -> Vec<Value>) -> Song {
        zpkt_host::use_program(env!("CARGO_BIN_EXE_zpkt").into(), Vec::new());
        let folder = Scratch::new(name).unwrap();
        let home = folder.0.to_string_lossy().into_owned();
        let rig = Rig::load(&|name| match name {
            "ZPKT_RIG_CONFIG" => Some(format!("{home}/none")),
            "ZPKT_DATA_DIR" | "HOME" => Some(home.clone()),
            _ => None,
        });
        let mut project = Project::new(folder.0.join("song"), "song", 120.0).unwrap();
        let mut rows = tracks(&project, &folder.0);
        rows.push(track(&project, 1000, "Main", "main", json!([]), json!([])));
        project.data["tracks"] = rows.into();
        project.save().unwrap();
        Song { folder, rig: rig.unwrap() }
    }

    /// Render the Main. Answers the left side, or why not, and what was said.
    fn render(&self, more: &[&str]) -> (Result<Vec<f32>, String>, String) {
        let song = self.folder.0.join("song").to_string_lossy().into_owned();
        let words = ["render", &song].into_iter().chain(more.iter().copied());
        let args = args::parse(&words.map(str::to_owned).collect::<Vec<_>>()).unwrap_or_else(|_| panic!("the words"));
        let said = Arc::new(Mutex::new(Vec::<String>::new()));
        let say: zpkt_render::render::Say = {
            let said = said.clone();
            Arc::new(move |line: &str| said.lock().unwrap().push(line.to_owned()))
        };
        let made = command::render(&self.rig, &args, &Talk { out: say.clone(), err: say, events: false }, None);
        let said = said.lock().unwrap().clone();
        let file = said.iter().filter(|line| line.starts_with("Main")).find_map(|line| line.rsplit_once(": "));
        let sound = match made {
            Ok(_) => Ok(audio::read(Path::new(file.expect("a file").1), 0, usize::MAX).unwrap().0.swap_remove(0)),
            Err(why) => Err(why.0),
        };
        (sound, said.join("\n"))
    }
}

fn track(project: &Project, id: i64, name: &str, kind: &str, clips: Value, devices: Value) -> Value {
    json!({
        "id": id, "name": name, "kind": kind, "group": -1, "out": "main", "volume": 1.0, "pan": 0.0, "on": true,
        "sends": [], "clips": clips, "devices": devices, "flags": [], "print": name,
        "xml": project.put(b"<Track/>").unwrap(),
    })
}

/// A file with a click every half second, from 0.25 s on, each as loud as its number.
fn clicks(folder: &Path, count: usize) -> String {
    let mut side = vec![0f32; (count as f64 * 0.5 * RATE) as usize];
    for click in 0..count {
        let at = ((0.25 + 0.5 * click as f64) * RATE) as usize;
        for n in 0..300 {
            side[at + n] = 0.5 * (1.0 - n as f32 / 300.0) * (n as f32 * 0.5).sin();
        }
    }
    let file = folder.join("clicks.wav");
    audio::write_wav(&file, &[&side, &side], RATE as u32).unwrap();
    file.to_string_lossy().into_owned()
}

/// Where the clicks are: seconds.
fn heard(sound: &[f32]) -> Vec<f64> {
    let mut out: Vec<f64> = Vec::new();
    for (at, sample) in sound.iter().enumerate() {
        let at = at as f64 / RATE;
        if sample.abs() > 0.15 && out.last().is_none_or(|last| at - last > 0.1) {
            out.push(at);
        }
    }
    out
}

/// A track with one clip of 16 beats, the clicks as fast as they are for 4 s, then half as fast.
fn slower(project: &Project, folder: &Path, mode: i64, pitch: f64) -> Value {
    marked(project, folder, (mode, pitch), &[(0.0, 0.0), (4.0, 8.0), (6.0, 16.0)])
}

/// The same with these markers: (second, beat).
fn marked(project: &Project, folder: &Path, (mode, pitch): (i64, f64), marks: &[(f64, f64)]) -> Value {
    let file = clicks(folder, 12);
    let marks: String =
        marks.iter().map(|(second, beat)| format!("<WarpMarker SecTime='{second}' BeatTime='{beat}'/>")).collect();
    let xml = format!(
        "<AudioTrack><DeviceChain><MainSequencer><Sample><ArrangerAutomation><Events><AudioClip Time='0'>\
         <Name Value='clicks'/><SampleRef><FileRef><Path Value='{file}'/></FileRef></SampleRef>\
         <WarpMarkers>{marks}</WarpMarkers></AudioClip></Events></ArrangerAutomation></Sample></MainSequencer>\
         </DeviceChain></AudioTrack>"
    );
    let clip = json!({
        "kind": "audio", "name": "clicks", "file": file, "start": 0.0, "end": 16.0, "warped": true, "mode": mode,
        "from_s": 0.0, "to_s": 16.0, "gain": 1.0, "pitch": pitch, "fade_in": 0.0, "fade_out": 0.0, "edge_in": true,
        "edge_out": true, "fades": true, "loop": false, "rel": 0.0, "bpm": null, "at_s": 0.0, "free": false,
        "stretchable": false, "plain": false,
    });
    let mut out = track(project, 1, "Voice", "audio", json!([clip]), json!([]));
    out["xml"] = project.put(xml.as_bytes()).unwrap().into();
    out
}

#[test]
fn a_clip_with_more_than_one_speed_keeps_its_time() {
    let want = [0.25, 0.75, 1.25, 1.75, 2.25, 2.75, 3.25, 3.75, 4.5, 5.5, 6.5, 7.5];
    let check = |mode: i64, pitch: f64| {
        let song = Song::new("bent", |project, folder| vec![slower(project, folder, mode, pitch)]);
        let (sound, said) = song.render(&[]);
        let found = heard(&sound.unwrap());
        assert_eq!(found.len(), want.len(), "mode {mode}, {pitch}: {found:?}");
        for (found, want) in found.iter().zip(want) {
            assert!((found - want).abs() < 0.015, "mode {mode}, {pitch}: {found} and not {want}");
        }
        assert!(said.contains("Voice: a stretched clip"), "{said}");
    };
    std::thread::scope(|scope| {
        for (mode, pitch) in [(0, 0.0), (3, 0.0), (4, 0.0), (6, -3.0), (0, 5.0)] {
            scope.spawn(move || check(mode, pitch));
        }
    });
}

#[test]
fn a_clip_that_begins_before_its_file_waits_for_it() {
    // The file begins at beat 2.2. Then its speed changes at every marker, up to three times as fast.
    let marks = [(0.0, 2.2), (0.6, 3.0), (1.1, 5.0), (2.4, 6.6), (3.0, 7.8), (4.2, 9.0), (6.0, 15.0)];
    let at = |second: f64| {
        let next = marks.iter().position(|mark| mark.0 > second).unwrap();
        let ((s0, b0), (s1, b1)) = (marks[next - 1], marks[next]);
        (b0 + (second - s0) * (b1 - b0) / (s1 - s0)) / 2.0
    };
    let check = move |mode: i64, pitch: f64| {
        let song = Song::new("waits", |project, folder| vec![marked(project, folder, (mode, pitch), &marks)]);
        let found = heard(&song.render(&[]).0.unwrap());
        assert_eq!(found.len(), 12, "mode {mode}, {pitch}: {found:?}");
        for (click, found) in found.iter().enumerate() {
            let want = at(0.25 + 0.5 * click as f64);
            assert!((found - want).abs() < 0.02, "mode {mode}, {pitch}: {found} and not {want}");
        }
    };
    std::thread::scope(|scope| {
        for (mode, pitch) in [(0, 0.0), (3, 0.0), (4, 0.0), (6, -3.0)] {
            scope.spawn(move || check(mode, pitch));
        }
    });
}

#[test]
fn a_cut_clip_goes_on_as_it_would_have() {
    let song = Song::new("cut", |project, folder| {
        let mut voice = slower(project, folder, 4, 0.0);
        let clip = &mut voice["clips"][0];
        (clip["start"], clip["from_s"]) = (json!(6.0), json!(6.0));
        vec![voice]
    });
    let found = heard(&song.render(&[]).0.unwrap());
    let want = [3.25, 3.75, 4.5, 5.5, 6.5, 7.5];
    assert_eq!(found.len(), want.len(), "{found:?}");
    assert!(found.iter().zip(want).all(|(found, want)| (found - want).abs() < 0.015), "{found:?}");
}

#[test]
fn a_clip_that_an_edit_moves_is_heard_there() {
    let song = Song::new("moved", |project, folder| vec![slower(project, folder, 4, 0.0)]);
    let found = heard(&song.render(&["--variant", "Voice: cut 0 4"]).0.unwrap());
    assert!((found[0] - 2.25).abs() < 0.015 && found.len() == 8, "{found:?}");
}

#[test]
fn without_stand_ins_it_still_says_what_is_missing() {
    let song = Song::new("without", |project, folder| vec![slower(project, folder, 4, 0.0)]);
    let why = song.render(&["--no-substitutes"]).0.unwrap_err();
    assert!(why.contains("Voice: a stretched audio clip"), "{why}");
}

/// A device as the importer describes it.
fn device(project: &Project, index: i64, tag: &str, settings: &[(&str, &str)]) -> Value {
    let inside: String =
        settings.iter().map(|(name, value)| format!("<{name}><Manual Value='{value}'/></{name}>")).collect();
    json!({
        "kind": "live", "tag": tag, "name": tag, "on": true, "index": index, "role": "effect", "print": tag,
        "automated": false, "xml": project.put(format!("<{tag}>{inside}</{tag}>").as_bytes()).unwrap(),
    })
}

/// A file with a tone, and a clip of 8 beats that plays it as it is.
fn tone(folder: &Path, freq: f64, level: f64) -> Value {
    let side: Vec<f32> = (0..4 * RATE as usize)
        .map(|n| (level * (2.0 * std::f64::consts::PI * freq * n as f64 / RATE).sin()) as f32)
        .collect();
    let file = folder.join(format!("tone {freq}.wav"));
    audio::write_wav(&file, &[&side, &side], RATE as u32).unwrap();
    json!({
        "kind": "audio", "name": "tone", "file": file.to_string_lossy(), "start": 0.0, "end": 8.0, "warped": false,
        "mode": 0, "from_s": 0.0, "to_s": 4.0, "gain": 1.0, "pitch": 0.0, "fade_in": 0.0, "fade_out": 0.0,
        "edge_in": true, "edge_out": true, "fades": true, "loop": false, "rel": 0.0, "bpm": null, "at_s": 0.0,
        "free": false, "stretchable": false, "plain": true,
    })
}

/// How loud it is between two seconds.
fn level(sound: &[f32], from: f64, to: f64) -> f64 {
    let part = &sound[(from * RATE) as usize..(to * RATE) as usize];
    (part.iter().map(|sample| f64::from(*sample).powi(2)).sum::<f64>() / part.len() as f64).sqrt()
}

#[test]
fn a_saturator_plays_and_its_drive_moves() {
    let song = |moving: bool| {
        Song::new("saturator", |project, folder| {
            let set =
                [("PreDrive", "12"), ("PostDrive", "-6"), ("Type", "0"), ("PostClip", "1"), ("Oversampling", "true")];
            let mut one = device(project, 0, "Saturator", &set);
            if moving {
                one["automated"] = true.into();
                one["automation"] = json!([
                    {"path": "PreDrive", "step": false, "events": [[-63072000.0, 0.0], [4.0, 0.0], [4.0, 12.0]]},
                ]);
            }
            vec![track(project, 1, "Synth", "audio", json!([tone(folder, 200.0, 0.2)]), json!([one]))]
        })
    };
    let (sound, said) = song(false).render(&[]);
    let still = level(&sound.unwrap(), 0.5, 3.5);
    assert!((0.2..0.4).contains(&still), "{still}"); // 0.8 of the way up, bent, and 6 dB down
    assert!(said.contains("Synth: Saturator"), "{said}");
    let moves = song(true).render(&[]).0.unwrap();
    let (before, after) = (level(&moves, 0.5, 1.9), level(&moves, 2.1, 3.5));
    assert!((before - 0.2 / 2f64.sqrt() / 2.0).abs() < 0.002, "{before}");
    assert!((after - still).abs() < 0.002, "{after}, not {still}");
}

fn notes(all: &[[f64; 4]], end: f64) -> Value {
    json!([{
        "kind": "midi", "name": "", "start": 0.0, "end": end, "loop_start": 0.0, "loop_end": end, "start_rel": 0.0,
        "loop_on": true, "off": false, "notes": all,
    }])
}

fn manual(name: &str, value: impl std::fmt::Display) -> String {
    format!("<{name}><Manual Value='{value}'/></{name}>")
}

/// Simpler with a sample, as a set holds it.
fn simpler(file: &str, mode: i64, more: &str) -> String {
    format!(
        "<OriginalSimpler>{on}<Player><MultiSampleMap><SampleParts><MultiSamplePart><RootKey Value='60'/>\
         <SampleRef><FileRef><Path Value='{file}'/></FileRef></SampleRef><SampleStart Value='0'/>\
         <SampleEnd Value='30000'/></MultiSamplePart></SampleParts></MultiSampleMap></Player>\
         <Globals><PlaybackMode Value='{mode}'/></Globals><VolumeAndPan>{volume}<OneShotEnvelope>\
         <SustainMode Value='0'/></OneShotEnvelope><Envelope>{decay}{sustain}{release}</Envelope></VolumeAndPan>{more}\
         </OriginalSimpler>",
        on = manual("On", "true"),
        volume = manual("Volume", 0),
        decay = manual("DecayTime", 1),
        sustain = manual("SustainLevel", 1),
        release = manual("ReleaseTime", 5),
    )
}

fn pad(note: i64, devices: &str, pan: f64, send: f64, choke: i64) -> String {
    format!(
        "<DrumBranch><BranchInfo><ReceivingNote Value='{}'/><SendingNote Value='60'/><ChokeGroup Value='{choke}'/>\
         </BranchInfo><DeviceChain><MidiToAudioDeviceChain><Devices>{devices}</Devices></MidiToAudioDeviceChain>\
         </DeviceChain><MixerDevice>{}{}{}<SendInfos><AudioBranchSendInfo Id='0'>{}</AudioBranchSendInfo></SendInfos>\
         </MixerDevice></DrumBranch>",
        128 - note,
        manual("Speaker", "true"),
        manual("Volume", 1),
        manual("Panorama", pan),
        manual("Send", send),
    )
}

fn rack(project: &Project, tag: &str, inside: &str) -> Value {
    json!([{
        "kind": "live", "tag": tag, "name": tag, "on": true, "index": 0, "role": "instrument", "print": "rack",
        "automated": false, "xml": project.put(format!("<{tag}>{inside}</{tag}>").as_bytes()).unwrap(),
    }])
}

#[test]
fn a_drum_rack_has_places_chokes_effects_and_returns() {
    let kit = |pads: &dyn Fn(&str) -> String, all: &[[f64; 4]]| {
        let song = Song::new("kit", |project, folder| {
            let clip = tone(folder, 300.0, 0.5);
            let file = clip["file"].as_str().unwrap().to_owned();
            let devices = rack(project, "DrumGroupDevice", &pads(&file));
            vec![track(project, 1, "Kit", "midi", notes(all, 8.0), devices)]
        });
        let (sound, said) = song.render(&[]);
        assert!(said.contains("Kit: Drum Rack"), "{said}");
        sound.unwrap()
    };
    let hit = [36.0, 1.0, 0.25, 70.0];
    // To the left end: 3 dB up on that side.
    let left = kit(&|file| format!("<Branches>{}</Branches>", pad(36, &simpler(file, 1, ""), -1.0, 0.0, 0)), &[hit]);
    assert!((level(&left, 0.55, 0.9) - 0.5).abs() < 0.03, "{}", level(&left, 0.55, 0.9)); // a plain one-shot is 0.89 of its file
    // Classic: a note is as long as it is held, and another pad of its group ends it.
    let two = |file: &str| {
        let one = |note, choke| pad(note, &simpler(file, 0, ""), 0.0, 0.0, choke);
        format!("<Branches>{}{}</Branches>", one(36, 1), one(38, 1))
    };
    let held = kit(&two, &[[36.0, 0.0, 1.0, 70.0], [38.0, 0.5, 0.125, 70.0]]);
    assert!(level(&held, 0.05, 0.24) > 0.3 && level(&held, 0.33, 0.5) < 1e-6);
    // A pad's own effect, and a return chain with one: the return alone is what the send lets through.
    let with = |file: &str| {
        let gate = "<Saturator><On><Manual Value='true'/></On><PostDrive><Manual Value='-6'/></PostDrive></Saturator>";
        format!(
            "<Branches>{}</Branches><ReturnBranches><ReturnBranch><DeviceChain><AudioToAudioDeviceChain><Devices>{gate}\
             </Devices></AudioToAudioDeviceChain></DeviceChain><MixerDevice>{}</MixerDevice></ReturnBranch>\
             </ReturnBranches>",
            pad(36, &simpler(file, 1, ""), 0.0, 0.1, 0),
            manual("Volume", 1),
        )
    };
    let both = kit(&with, &[hit]);
    let plain = kit(
        &|file| format!("<Branches>{}</Branches>", pad(36, &simpler(file, 0, ""), 0.0, 0.0, 0)),
        &[[36.0, 1.0, 1.0, 70.0]],
    );
    let more = level(&both, 0.55, 0.9) / level(&plain, 0.55, 0.9);
    assert!((more - 1.05).abs() < 0.005, "{more}");
}

#[test]
fn only_a_pad_that_is_played_has_to_play() {
    let song = |struck: f64| {
        Song::new("struck", |project, folder| {
            let clip = tone(folder, 300.0, 0.5);
            let file = clip["file"].as_str().unwrap().to_owned();
            let slices = simpler(&file, 2, "");
            let chain = format!(
                "<InstrumentGroupDevice><Branches><InstrumentBranch><DeviceChain><MidiToAudioDeviceChain><Devices>\
                 {slices}</Devices></MidiToAudioDeviceChain></DeviceChain></InstrumentBranch></Branches>\
                 </InstrumentGroupDevice>"
            );
            let foreign = "<Operator><On><Manual Value='true'/></On></Operator>";
            let mixed = format!("{}<Corpus><On><Manual Value='true'/></On></Corpus>", simpler(&file, 0, ""));
            let pads = [(36, simpler(&file, 0, "")), (38, foreign.into()), (40, mixed), (42, chain)]
                .map(|(note, devices)| pad(note, &devices, 0.0, 0.0, 0));
            let devices = rack(project, "DrumGroupDevice", &format!("<Branches>{}</Branches>", pads.concat()));
            vec![track(project, 1, "Kit", "midi", notes(&[[struck, 0.0, 1.0, 70.0]], 8.0), devices)]
        })
        .render(&[])
        .0
    };
    assert!(level(&song(36.0).unwrap(), 0.05, 0.4) > 0.3);
    for (struck, why) in [
        (38.0, "Kit: Drum Rack (the pad on note 38: Operator)"),
        (40.0, "Kit: Drum Rack (the pad on note 40: Corpus)"),
        (42.0, "Kit: Drum Rack (the pad on note 42: a chain: Simpler: it plays slices)"),
    ] {
        let said = song(struck).unwrap_err();
        assert!(said.contains(why), "{said}");
    }
}

#[test]
fn a_rack_of_effects_sums_its_chains() {
    let song = Song::new("chains", |project, folder| {
        let chain = |devices: &str, volume: f64| {
            format!(
                "<AudioEffectBranch><DeviceChain><AudioToAudioDeviceChain><Devices>{devices}</Devices>\
                 </AudioToAudioDeviceChain></DeviceChain><MixerDevice>{}{}{}</MixerDevice></AudioEffectBranch>",
                manual("Speaker", "true"),
                manual("Volume", volume),
                manual("Panorama", 0),
            )
        };
        let gate = "<Gate><On><Manual Value='true'/></On><Threshold><Manual Value='0.9'/></Threshold><Gain><Manual \
                    Value='-90'/></Gain></Gate>";
        let inside = format!("<Branches>{}{}{}</Branches>", chain("", 1.0), chain("", 0.5), chain(gate, 1.0));
        let devices = rack(project, "AudioEffectGroupDevice", &inside);
        vec![track(project, 1, "Perc", "audio", json!([tone(folder, 300.0, 0.2)]), devices)]
    });
    let (sound, said) = song.render(&[]);
    let got = level(&sound.unwrap(), 0.5, 3.0);
    assert!((got - 0.3 / 2f64.sqrt()).abs() < 1e-4, "{got}"); // whole, half, and nothing
    assert!(said.contains("Perc: Audio Effect Rack"), "{said}");
}

#[test]
fn a_wavetable_plays_a_chord_through_a_reverb() {
    let song = Song::new("chord", |project, _| {
        let xml: String = [
            ("Voice_Oscillator1_On", "true"),
            ("Voice_Oscillator1_Wavetables_WavePosition", "0.666"),
            ("Voice_Modulators_AmpEnvelope_Sustain", "0.7"),
            ("Voice_Unison_Mode", "1"),
            ("Voice_Unison_VoiceCount", "8"),
            ("Volume", "0.2"),
            ("MonoPoly", "1"),
        ]
        .iter()
        .map(|(name, value)| manual(name, value))
        .collect();
        let mut devices = rack(project, "InstrumentVector", &xml);
        let set = [("DecayTime", "1200"), ("MixDirect", "0.3"), ("SpinOn", "true")];
        devices.as_array_mut().unwrap().push(device(project, 1, "Reverb", &set));
        let chord = [[50.0, 0.0, 2.0, 104.0], [57.0, 0.0, 2.0, 104.0], [62.0, 0.0, 2.0, 104.0]];
        vec![track(project, 1, "Chord", "midi", notes(&chord, 8.0), devices)]
    });
    let (sound, said) = song.render(&[]);
    let sound = sound.unwrap();
    assert!(said.contains("Chord: Wavetable, Reverb"), "{said}");
    let (chord, tail, end) = (level(&sound, 0.1, 0.9), level(&sound, 1.3, 1.6), level(&sound, 3.2, 3.9));
    assert!(chord > 0.03 && chord < 0.3, "{chord}");
    assert!(tail < chord * 0.3 && tail > 1e-4 && end < tail * 0.1, "{chord} {tail} {end}");
}
