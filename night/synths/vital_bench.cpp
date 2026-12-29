// Vital's engine alone: no JUCE (shim/JuceHeader.h stands in), no window, no plug-in host.
#include "JuceHeader.h"
#include "bench.h"
#include "chorus_module.h"
#include "line_generator.h"
#include "modulation_connection_processor.h"
#include "sound_engine.h"
#include "synth_oscillator.h"
#include "synth_parameters.h"
#include "synth_types.h"
#include "tuning.h"
#include "wave_frame.h"
#include "wavetable.h"

long g_note_clock = 0;  // the song's clock when a note starts; 0: phases as Vital draws them
vital::mono_float Tuning::convertMidiNote(int note) const { return note; }

struct Vital : Synth {
  vital::SoundEngine engine;
  double time = 0;
  bool seeded = false;
  long clock = 0;
  void set(const std::string& name, float v) {
    auto c = engine.getControls();
    auto it = c.find(name);
    if (it == c.end()) { fprintf(stderr, "Vital has no %s\n", name.c_str()); exit(2); }
    it->second->set(v);
  }
  void move(const std::string& from, const std::string& to, float amount) {  // as SynthBase::createModulationChange does it
    vital::ModulationConnection* c = engine.getModulationBank().createConnection(from, to);
    vital::modulation_change m;
    m.source = engine.getModulationSource(from);
    m.mono_destination = engine.getMonoModulationDestination(to);
    m.mono_modulation_switch = engine.getMonoModulationSwitch(to);
    m.destination_scale = vital::Parameters::getParameterRange(to);
    m.poly_modulation_switch = engine.getPolyModulationSwitch(to);
    m.poly_destination = engine.getPolyModulationDestination(to);
    m.modulation_processor = c->modulation_processor.get();
    m.disconnecting = false;
    m.num_audio_rate = 0;
    engine.connectModulation(m);
    set("modulation_" + std::to_string(c->modulation_processor->index() + 1) + "_amount", amount);
  }
  void table(int osc) {  // 64 frames, from a saw to a square
    vital::Wavetable* t = engine.getWavetable(osc);
    t->setNumFrames(64);
    auto f = std::make_unique<vital::WaveFrame>();
    constexpr int n = vital::WaveFrame::kWaveformSize;
    for (int i = 0; i < 64; ++i) {
      float m = i / 63.f;
      f->clear();
      f->index = i;
      for (int k = 0; k < n; ++k) f->time_domain[k] = (1 - m) * (1 - 2.f * k / n) + m * (k < n / 2 ? 1.f : -1.f);
      f->toFrequencyDomain();
      t->loadWaveFrame(f.get(), i);
    }
    t->postProcess(2.f);
  }
  explicit Vital(const Way& w) {
    auto all = engine.getControls();
    for (auto& c : all) c.second->set(vital::Parameters::getDetails(c.first).default_value);
    for (int i = 0; i < vital::kNumLfos; ++i) engine.getLfoSource(i)->initTriangle();
    engine.setSampleRate(kRate);
    engine.setBpm(120);
    table(0);
    auto secs = [](float s) { return powf(s, 0.25f); };
    set("osc_1_on", 1);
    set("filter_1_on", 1);
    set("filter_1_style", 1);  // 24 dB
    set("filter_1_cutoff", 60);
    set("filter_1_resonance", 0.3f);
    set("env_1_attack", secs(0.002f));
    set("env_1_release", secs(0.05f));
    set("env_2_decay", secs(0.15f));
    set("env_2_sustain", 0.2f);
    move("env_2", "filter_1_cutoff", 0.35f);
    move("lfo_1", "osc_1_wave_frame", 0.8f);
    set("lfo_1_sync", 0);
    set("lfo_1_frequency", -1);
    if (w.what != "plain") {
      set("polyphony", 16);
      set("osc_1_unison_voices", 16);
      set("osc_1_unison_detune", 4.47f);
      set("env_1_release", secs(0.3f));
      set("volume", 4000);
    }
    if (w.what == "tail") {
      set("env_1_release", secs(4));
      set("reverb_on", 1);
      set("reverb_decay_time", 1.5f);
      set("delay_on", 1);
    }
    if (w.what == "warp" || w.what == "warpchord") set("osc_1_spectral_morph_type", vital::SynthOscillator::kVocode);
    if (w.what == "mixed") {  // as many parts as the patches of the songs have
      auto want = [&](const char* k, float d) { return w.set.count(k) ? w.set.at(k) : d; };
      int oscs = int(want("oscs", 3));
      for (int i = 1; i <= oscs; ++i) {
        std::string o = "osc_" + std::to_string(i);
        if (i > 1) table(i - 1);
        set(o + "_on", 1);
        set(o + "_unison_voices", want("unison", 2));
        set(o + "_destination", want("filters", 2) > 1 ? 2 : 0);  // both filters
      }
      set("filter_1_on", want("filters", 2) > 0);
      set("filter_2_on", want("filters", 2) > 1);
      set("filter_2_cutoff", 90);
      set("env_1_release", secs(want("release", 2)));
      set("polyphony", want("poly", 8));
    }
    for (auto& kv : w.set)
      if (kv.first != "oscs" && kv.first != "unison" && kv.first != "filters" && kv.first != "release" && kv.first != "poly") set(kv.first, kv.second);
    seeded = w.seeded;
    engine.checkOversampling();
    engine.updateAllModulationSwitches();
    engine.allSoundsOff();
  }
  void start(long at) override { clock = at, time = double(at) / kRate; }
  int most() const override { return vital::kMaxBufferSize; }
  void event(const Event& e, int at) override {
    if (e.on) engine.noteOn(e.note, e.vel, at, 0);
    else engine.noteOff(e.note, 0.5f, at, 0);
  }
  void play(int n, float* l, float* r) override {
    if (seeded) g_note_clock = clock + 1;
    clock += n;
    engine.correctToTime(time);
    time += double(n) / kRate;
    engine.process(n);
    const float* o = (const float*)engine.output(0)->buffer;
    for (int i = 0; i < n; ++i) l[i] = o[i * vital::poly_float::kSize], r[i] = o[i * vital::poly_float::kSize + 1];
  }
};
int main(int argc, char** argv) {
  return bench(argc, argv, "vital", [](const Way& w) -> Synth* { return new Vital(w); });
}
