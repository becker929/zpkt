// Surge XT's engine alone (surge-common): no JUCE, no window, no plug-in host.
#include "bench.h"
#include "SurgeStorage.h"
#include "SurgeSynthesizer.h"

struct Quiet : SurgeSynthesizer::PluginLayer {
  void surgeParameterUpdated(const SurgeSynthesizer::ID&, float) override {}
  void surgeMacroUpdated(long, float) override {}
} quiet;

struct Surge_ : Synth {
  SurgeSynthesizer* s;
  SurgePatch& patch;
  SurgeSceneStorage& a;
  bool seeded;
  void put(Parameter& p, float natural) {  // in the setting's own unit
    if (p.valtype == vt_float) p.val.f = natural;
    else if (p.valtype == vt_int) p.val.i = int(natural);
    else p.val.b = natural > 0.5f;
  }
  Parameter* named(const std::string& name) {
    for (Parameter* p : patch.param_ptr) if (p && name == p->get_storage_name()) return p;
    return nullptr;
  }
  void table(int which = 0) {  // 64 frames of 2048, from a saw to a square
    constexpr int n = 2048;
    std::vector<char> d(sizeof(wt_header) + 64 * n * 4);
    wt_header h{};
    memcpy(h.tag, "vawt", 4);
    h.n_samples = n, h.n_tables = 64, h.flags = 0;
    memcpy(d.data(), &h, sizeof h);
    float* f = (float*)(d.data() + sizeof h);
    for (int i = 0; i < 64; ++i)
      for (int k = 0; k < n; ++k) { float m = i / 63.f; f[i * n + k] = (1 - m) * (1 - 2.f * k / n) + m * (k < n / 2 ? 1.f : -1.f); }
    if (!s->storage.load_wt_wt_mem(d.data(), d.size(), &a.osc[which].wt)) { fprintf(stderr, "no wavetable\n"); exit(2); }
  }
  void run(int blocks) { for (int i = 0; i < blocks; ++i) s->process(); }
  void effect(int slot, int type, std::map<std::string, float> named_) {
    Parameter& t = patch.fx[slot].type;
    s->setParameter01(s->idForParameter(&t), t.value_to_normalized(type), false);
    run(10);
    for (auto& kv : named_) {
      bool ok = false;
      for (auto& p : patch.fx[slot].p) if (kv.first == p.get_name()) put(p, kv.second), ok = true;
      if (!ok) { fprintf(stderr, "no %s in effect %d\n", kv.first.c_str(), type); exit(2); }
    }
    run(10);
  }
  explicit Surge_(const Way& w)
      : s(new SurgeSynthesizer(&quiet, SurgeStorage::skipPatchLoadDataPathSentinel)), patch(s->storage.getPatch()), a(patch.scene[0]), seeded(w.seeded) {
    seed(1);
    s->setSamplerate(kRate);
    s->time_data.tempo = 120;
    s->audio_processing_active = true;
    run(10);
    int osc = w.set.count("osc") ? int(w.set.at("osc")) : int(ot_wavetable);
    s->setParameter01(s->idForParameter(&a.osc[0].type), a.osc[0].type.value_to_normalized(osc), false);
    run(10);
    if (osc == ot_wavetable || osc == ot_window) table();
    int unison = osc == ot_wavetable ? 6 : 6;
    put(a.filterunit[0].type, 2);  // 24 dB low-pass, below
    a.filterunit[0].type.val.i = sst::filters::fut_lp24;
    put(a.filterunit[0].cutoff, 0);  // half tones from A 440: about 262 Hz further down
    a.filterunit[0].cutoff.val.f = 60 - 69;
    a.filterunit[0].resonance.val.f = 0.3f;
    a.filterunit[0].envmod.val.f = 45;
    a.adsr[1].a.val.f = -8, a.adsr[1].d.val.f = log2f(0.15f), a.adsr[1].s.val.f = 0.2f, a.adsr[1].r.val.f = log2f(0.05f);
    a.adsr[0].a.val.f = log2f(0.004f), a.adsr[0].s.val.f = 1, a.adsr[0].r.val.f = log2f(0.05f);
    a.lfo[0].rate.val.f = -1;
    a.lfo[0].shape.val.i = lt_tri;
    if (osc == ot_wavetable) s->setModDepth01(s->idForParameter(&a.osc[0].p[0]).getSynthSideId(), ms_lfo1, 0, 0, 0.8f);
    if (w.what != "plain") {
      a.osc[0].p[unison].val.i = 16;
      a.osc[0].p[unison - 1].val.f = 0.2f;
      a.adsr[0].r.val.f = log2f(0.3f);
      patch.polylimit.val.i = 16;
    }
    if (w.what == "tail") {
      a.adsr[0].r.val.f = 2;  // 4 s
      effect(0, fxt_delay, {});
      effect(1, fxt_reverb2, {{"Decay Time", 1.5f}, {"Mix", 0.25f}});
    }
    if (w.what == "mixed") {  // as many parts as the patches of the songs have
      auto want = [&](const char* k, float d) { return w.set.count(k) ? w.set.at(k) : d; };
      for (int i = 0; i < int(want("oscs", 3)); ++i) {
        if (i) s->setParameter01(s->idForParameter(&a.osc[i].type), a.osc[i].type.value_to_normalized(osc), false), run(10);
        if (i && osc == ot_wavetable) table(i);
        (i == 0 ? a.mute_o1 : i == 1 ? a.mute_o2 : a.mute_o3).val.b = false;
        a.osc[i].p[unison].val.i = int(want("unison", 2));
        a.osc[i].p[unison - 1].val.f = 0.2f;
      }
      if (want("filters", 2) < 1) a.filterunit[0].type.val.i = sst::filters::fut_none;
      if (want("filters", 2) > 1) a.filterunit[1].type.val.i = sst::filters::fut_lp24, a.filterunit[1].cutoff.val.f = 20;
      a.adsr[0].r.val.f = log2f(want("release", 2));
      patch.polylimit.val.i = int(want("poly", 8));
    }
    for (auto& kv : w.set) {
      if (kv.first == "osc") continue;
      if (w.what == "mixed" && (kv.first == "oscs" || kv.first == "unison" || kv.first == "filters" || kv.first == "release" || kv.first == "poly")) continue;
      if (kv.first == "unison") { a.osc[0].p[unison].val.i = int(kv.second); continue; }
      Parameter* p = named(kv.first);
      if (!p) { fprintf(stderr, "Surge has no %s\n", kv.first.c_str()); exit(2); }
      put(*p, kv.second);
    }
    run(200);
    seed(1);
  }
  void seed(uint32_t x) override {
    s->storage.rngGen.g.seed(x);
    srand(x);
  }
  int most() const override { return BLOCK_SIZE; }
  bool only_most() const override { return true; }
  long count = 0;
  void event(const Event& e, int) override {  // it takes notes between two blocks only
    if (seeded && e.on) seed(uint32_t(e.at * 131 + e.note));
    if (e.on) s->playNote(0, e.note, char(e.vel * 127), 0);
    else s->releaseNote(0, e.note, 64);
  }
  void play(int n, float* l, float* r) override {
    s->process();
    memcpy(l, s->output[0], n * 4);
    memcpy(r, s->output[1], n * 4);
  }
};
int main(int argc, char** argv) {
  return bench(argc, argv, "surge", [](const Way& w) -> Synth* { return new Surge_(w); });
}
