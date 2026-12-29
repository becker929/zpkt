// Surge XT's engine as a servant: it renders the same notes again and again, with other settings each time.
//   surge-server NOTES SECONDS TABLE      NOTES: lines of "second, seconds, pitch, velocity 0 to 127" with blanks between
//                                         TABLE: one cycle of 2048 floats for the wavetable oscillator, or "-"
// Each line on the standard input is one try: "setting=value ...", by Surge's own names. "table1=1" gives the cycle to
// the first oscillator. The answer: processor seconds (a double), then the sound (floats: left, right, left ...).
// Every try starts from the same copy of the synth, so the same line gives the same samples.
#include "bench.h"
#include "SurgeStorage.h"
#include "SurgeSynthesizer.h"

struct Quiet : SurgeSynthesizer::PluginLayer {
  void surgeParameterUpdated(const SurgeSynthesizer::ID&, float) override {}
  void surgeMacroUpdated(long, float) override {}
} quiet;

struct Note { double at, len; int pitch; float vel; };

struct Servant {
  SurgeSynthesizer* s;
  SurgePatch& patch;
  std::map<std::string, Parameter*> named;
  void run(int blocks) { for (int i = 0; i < blocks; ++i) s->process(); }
  void seed(uint32_t x) { s->storage.rngGen.g.seed(x), srand(x); }
  Servant() : s(new SurgeSynthesizer(&quiet, SurgeStorage::skipPatchLoadDataPathSentinel)), patch(s->storage.getPatch()) {
    seed(1);
    s->setSamplerate(kRate);
    s->time_data.tempo = 120;
    s->audio_processing_active = true;
    run(10);
    for (Parameter* p : patch.param_ptr) if (p) named[p->get_storage_name()] = p;
  }
  void set(const std::string& k, float v) {
    auto it = named.find(k);
    if (it == named.end()) { fprintf(stderr, "Surge has no %s\n", k.c_str()); exit(2); }
    Parameter& p = *it->second;
    if (p.valtype == vt_float) p.val.f = std::clamp(v, p.val_min.f, p.val_max.f);
    else if (p.valtype == vt_int) p.val.i = std::clamp(int(lround(v)), p.val_min.i, p.val_max.i);
    else p.val.b = v > 0.5f;
    p.deactivated = false;
  }
  void table(int osc, const std::vector<float>& cycle) {
    std::vector<char> d(sizeof(wt_header) + 2 * cycle.size() * 4);
    wt_header h{};
    memcpy(h.tag, "vawt", 4);
    h.n_samples = cycle.size(), h.n_tables = 2, h.flags = 0;
    memcpy(d.data(), &h, sizeof h);
    for (int k = 0; k < 2; ++k) memcpy(d.data() + sizeof h + k * cycle.size() * 4, cycle.data(), cycle.size() * 4);
    if (!s->storage.load_wt_wt_mem(d.data(), d.size(), &patch.scene[0].osc[osc].wt)) { fprintf(stderr, "no wavetable\n"); exit(2); }
  }
};

int main(int argc, char** argv) {
  if (argc == 2 && !strcmp(argv[1], "names")) {
    Servant v;
    for (auto& kv : v.named) printf("%s %d %g %g\n", kv.first.c_str(), kv.second->valtype, kv.second->valtype == vt_float ? kv.second->val_min.f : kv.second->val_min.i, kv.second->valtype == vt_float ? kv.second->val_max.f : kv.second->val_max.i);
    return 0;
  }
  if (argc < 4) return 1;
  std::vector<Event> events;
  if (FILE* f = fopen(argv[1], "r")) {
    Note n;
    while (fscanf(f, "%lf %lf %d %f", &n.at, &n.len, &n.pitch, &n.vel) == 4) {
      events.push_back({lround(n.at * kRate), true, n.pitch, n.vel});
      events.push_back({lround((n.at + n.len) * kRate), false, n.pitch, 0});
    }
    fclose(f);
  }
  std::stable_sort(events.begin(), events.end(), [](const Event& a, const Event& b) { return a.at != b.at ? a.at < b.at : a.on < b.on; });
  long end = long(atof(argv[2]) * kRate);
  std::vector<float> cycle;
  if (strcmp(argv[3], "-")) {
    FILE* f = fopen(argv[3], "rb");
    cycle.resize(2048);
    if (!f || fread(cycle.data(), 4, 2048, f) != 2048) { fprintf(stderr, "no cycle\n"); return 1; }
    fclose(f);
  }
  arena::open();
  arena::on = true;
  Servant* v = new Servant;
  arena::on = false;
  size_t size = arena::head()->used;
  std::vector<char> copy(arena::base, arena::base + size);
  std::vector<float> out(2 * (end + BLOCK_SIZE));
  static char row[8192];
  while (fgets(row, sizeof row, stdin)) {
    size_t used = arena::head()->used;
    memcpy(arena::base, copy.data(), size);
    if (used > size) memset(arena::base + size, 0, used - size);  // what the last try took is as new
    arena::on = true;
    v->seed(1);
    uint32_t more = 0;  // "seed=7": the same settings with other phases
    for (char* t = strtok(row, " \n"); t; t = strtok(nullptr, " \n")) {
      char* e = strchr(t, '=');
      if (!e) continue;
      *e = 0;
      if (!strcmp(t, "seed")) more = atoi(e + 1);
      else if (!strncmp(t, "table", 5)) { if (!cycle.empty()) v->table(t[5] - '1', cycle); }
      else v->set(t, atof(e + 1));
      if (strstr(t, "_type")) v->run(6);  // an oscillator sets its own knobs when it is changed
    }
    v->run(60);
    v->seed(1);
    double c0 = cpu();
    size_t next = 0;
    for (long at = 0; at < end; at += BLOCK_SIZE) {
      while (next < events.size() && events[next].at < at + BLOCK_SIZE) {
        const Event& e = events[next++];
        if (e.on) v->seed(uint32_t(e.at * 131 + e.note + more * 7919)), v->s->playNote(0, e.note, char(std::clamp(e.vel, 1.f, 127.f)), 0);
        else v->s->releaseNote(0, e.note, 64);
      }
      v->s->process();
      for (int i = 0; i < BLOCK_SIZE; ++i) out[2 * (at + i)] = v->s->output[0][i], out[2 * (at + i) + 1] = v->s->output[1][i];
    }
    double took = cpu() - c0;
    arena::on = false;
    fwrite(&took, 8, 1, stdout);
    fwrite(out.data(), 4, 2 * end, stdout);
    fflush(stdout);
  }
  return 0;
}
