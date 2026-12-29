// Renders the same made-up notes with either synth and says how long it took. No plug-in host, no sound card.
#pragma once
#include <sys/mman.h>
#include <sys/resource.h>
#include <sys/wait.h>
#include <unistd.h>

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <new>
#include <string>
#include <vector>

// ---- one block of memory that holds the whole synth, so that a copy of it is a copy of the running synth
namespace arena {
struct Head {
  size_t used;
  void* free_[48];
};
inline char* base = nullptr;
inline bool on = false;
constexpr size_t kMost = size_t(4) << 30;
inline Head* head() { return (Head*)base; }
inline int cls(size_t n) {
  int c = 5;
  while ((size_t(1) << c) < n) ++c;
  return c;
}
inline void open() {
  base = (char*)mmap(nullptr, kMost, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON | MAP_NORESERVE, -1, 0);
  if (base == MAP_FAILED) { perror("mmap"); exit(1); }
  head()->used = 4096;
}
inline bool mine(void* p) { return base && (char*)p >= base && (char*)p < base + kMost; }
// Small blocks come in powers of two and are used again. Large ones take what they need and are never given back.
inline void* get(size_t n, size_t align) {
  align = std::max<size_t>(align, 64);
  size_t need = n + 64;
  int c = cls(need);
  Head* h = head();
  char* p;
  if (c < 17 && align == 64 && h->free_[c]) {
    p = (char*)h->free_[c];
    h->free_[c] = *(void**)p;
    *(uint64_t*)(p - 64) = c;
    return p;
  }
  size_t room = c < 17 ? size_t(1) << c : (need + 63) & ~size_t(63);
  size_t at = (h->used + 64 + align - 1) & ~(align - 1);
  h->used = at - 64 + room;
  p = base + at;
  *(uint64_t*)(p - 64) = c < 17 && align == 64 ? c : 99;
  return p;
}
inline void put(void* p) {
  uint64_t c = *(uint64_t*)((char*)p - 64);
  if (c == 99) return;
  *(void**)p = head()->free_[c];
  head()->free_[c] = p;
}
}  // namespace arena

inline long g_news = 0;  // how often memory was asked for while playing
inline bool g_playing = false;
#define ARENA_NEW(n, a)                                                    \
  if (g_playing) ++g_news;                                                 \
  if (arena::on) return arena::get(n, a);                                  \
  void* p = nullptr;                                                       \
  if (posix_memalign(&p, std::max<size_t>(a, 16), n ? n : 1)) abort();     \
  return p;
void* operator new(size_t n) { ARENA_NEW(n, 16) }
void* operator new[](size_t n) { ARENA_NEW(n, 16) }
void* operator new(size_t n, std::align_val_t a) { ARENA_NEW(n, size_t(a)) }
void* operator new[](size_t n, std::align_val_t a) { ARENA_NEW(n, size_t(a)) }
#define ARENA_DEL { if (!p) return; if (arena::mine(p)) arena::put(p); else free(p); }
void operator delete(void* p) noexcept ARENA_DEL
void operator delete[](void* p) noexcept ARENA_DEL
void operator delete(void* p, size_t) noexcept ARENA_DEL
void operator delete[](void* p, size_t) noexcept ARENA_DEL
void operator delete(void* p, std::align_val_t) noexcept ARENA_DEL
void operator delete[](void* p, std::align_val_t) noexcept ARENA_DEL
void operator delete(void* p, size_t, std::align_val_t) noexcept ARENA_DEL
void operator delete[](void* p, size_t, std::align_val_t) noexcept ARENA_DEL

// ---- the notes
constexpr int kRate = 44100;
struct Event { long at; bool on; int note; float vel; };
struct Way {
  std::string what = "plain";
  std::map<std::string, float> set;  // the synth's own names for its settings
  double seconds = 60, extra = -1, from = -1, snap = -1;
  int block = 64;
  bool every = false, seeded = false, dry = false;
  std::string out, list, file;  // file: notes of one's own, a line each: second, seconds, pitch, velocity 0 to 127
};
inline std::vector<Event> notes(const Way& w) {
  std::vector<Event> e;
  auto note = [&](double at, double len, int n, float v) {
    if (at + len > w.seconds) return;
    e.push_back({lround(at * kRate), true, n, v});
    e.push_back({lround((at + len) * kRate), false, n, 0});
  };
  if (!w.file.empty()) {
    double at, len;
    int n;
    float v;
    if (FILE* f = fopen(w.file.c_str(), "r")) {
      while (fscanf(f, "%lf %lf %d %f", &at, &len, &n, &v) == 4) note(at, len, n, v / 127);
      fclose(f);
    }
  } else if (w.what == "plain") {  // one voice at a time, eight notes each second and a half
    static const int line[8] = {36, 36, 48, 39, 36, 43, 46, 48};
    for (int i = 0; i * 0.1875 < w.seconds; ++i) note(i * 0.1875, 0.15, line[i % 8], i % 3 ? 0.7f : 0.95f);
  } else if (w.what == "mixed") {  // the line of `zpkt daw speed`, 160 beats a minute: one each half beat, a chord every fourth
    const double beat = 60.0 / 160;
    for (int k = 0; k * beat / 2 < w.seconds; ++k) note(k * beat / 2, 0.4 * beat, 36 + (7 * k) % 24, 100 / 127.f);
    for (int k = 0; k * beat < w.seconds; k += 4)
      for (int n : {48, 51, 55}) note(k * beat, 1.5 * beat, n, 80 / 127.f);
  } else {  // four-note chords; the tail's are short, with a long gap
    static const int chords[4][4] = {{48, 55, 60, 63}, {44, 51, 56, 60}, {51, 58, 63, 67}, {46, 53, 58, 62}};
    bool tail = w.what == "tail";
    double step = tail ? 7.5 : 2;
    for (int i = 0; i * step < w.seconds; ++i)
      for (int k = 0; k < 4; ++k) note(i * step, tail ? 1.0 : 1.9, chords[i % 4][k], 0.8f);
  }
  if (w.extra >= 0) note(w.extra + 0.06, 0.1, 70, 0.8f);  // one note more, for an edit
  std::stable_sort(e.begin(), e.end(), [](const Event& a, const Event& b) { return a.at != b.at ? a.at < b.at : a.on < b.on; });
  return e;
}

struct Synth {  // what each synth's file answers
  virtual ~Synth() {}
  virtual int most() const = 0;                 // the largest block it takes
  virtual bool only_most() const { return false; }  // it takes no smaller one
  virtual void event(const Event& e, int offset) = 0;
  virtual void play(int n, float* l, float* r) = 0;
  virtual void seed(uint32_t s) {}
  virtual void start(long at) {}  // the song starts here
};

typedef std::vector<float> Sound;  // left, right, left, right
struct Player {
  Synth& s;
  std::vector<Event> events;
  int block;
  size_t next = 0;
  long at = 0;
  Player(Synth& s_, const Way& w) : s(s_), events(notes(w)), block(s_.only_most() ? s_.most() : std::min(w.block, s_.most())) {}
  void begin(long from) {
    at = from / block * block;
    while (next < events.size() && events[next].at < at) ++next;
    s.start(at);
  }
  void run(long to, Sound& out) {  // appends
    float l[4096], r[4096];
    g_playing = true;
    while (at < to) {
      while (next < events.size() && events[next].at < at + block) {
        s.event(events[next], int(events[next].at - at));
        ++next;
      }
      s.play(block, l, r);
      size_t k = out.size();
      if (out.capacity() >= k + 2 * block) {
        out.resize(k + 2 * block);
        for (int i = 0; i < block; ++i) out[k + 2 * i] = l[i], out[k + 2 * i + 1] = r[i];
      }
      at += block;
    }
    g_playing = false;
  }
};

inline double now() { return std::chrono::duration<double>(std::chrono::steady_clock::now().time_since_epoch()).count(); }
inline double cpu() {
  rusage u;
  getrusage(RUSAGE_SELF, &u);
  return u.ru_utime.tv_sec + u.ru_utime.tv_usec * 1e-6 + u.ru_stime.tv_sec + u.ru_stime.tv_usec * 1e-6;
}
inline double db(double x) { return x > 0 ? 20 * log10(x) : -999; }
inline uint64_t mark(const Sound& a) {
  uint64_t h = 1469598103934665603ull;
  for (float f : a) { uint32_t u; memcpy(&u, &f, 4); h = (h ^ u) * 1099511628211ull; }
  return h;
}
// The largest difference in windows of 50 ms. Then: from when on does it stay under a level?
inline double settles(const Sound& a, const Sound& b, double level_db) {
  size_t n = std::min(a.size(), b.size()), win = kRate / 20 * 2, last = 0;
  for (size_t i = 0; i < n; i += win) {
    double m = 0;
    for (size_t k = i; k < std::min(n, i + win); ++k) m = std::max(m, (double)std::fabs(a[k] - b[k]));
    if (db(m) > level_db || m != m) last = i + win;
  }
  return last >= n ? -1 : last / 2.0 / kRate;  // -1: not before the end
}
inline double apart(const Sound& a, const Sound& b) {
  double m = 0;
  for (size_t i = 0; i < std::min(a.size(), b.size()); ++i) m = std::max(m, (double)std::fabs(a[i] - b[i]));
  return db(m);
}

template <class Make>
int bench(int argc, char** argv, const char* who, Make make) {
  Way w;
  for (int i = 1; i < argc; ++i) {
    std::string a = argv[i];
    size_t eq = a.find('=');
    if (eq == std::string::npos) { w.what = a; continue; }
    std::string k = a.substr(0, eq), v = a.substr(eq + 1);
    if (k == "--seconds") w.seconds = atof(v.c_str());
    else if (k == "--block") w.block = atoi(v.c_str());
    else if (k == "--out") w.out = v;
    else if (k == "--notes") w.file = v;
    else if (k == "--test") w.list = v;       // snap, from, edit
    else if (k == "--at") w.snap = atof(v.c_str());
    else if (k == "--dry") w.dry = atoi(v.c_str());
    else if (k == "--seeded") w.seeded = atoi(v.c_str());
    else w.set[k] = atof(v.c_str());
  }
  long end = long(w.seconds * kRate);
  Sound a;
  a.reserve(2 * end + 8192);
  if (w.list == "snap") {  // copy the running synth, play on, put the copy back and play again
    arena::open();
    arena::on = true;
    Synth* s = make(w);
    arena::on = false;
    Player p(*s, w);
    long at = long(w.snap * kRate);
    arena::on = true;
    p.run(at, a);
    arena::on = false;
    size_t size = arena::head()->used;
    std::vector<char> copy(size), copy2(size);
    double t0 = now();
    memcpy(copy.data(), arena::base, size);
    double t1 = now();
    size_t next = p.next;
    long where = p.at;
    int pipe_[2];
    Sound b, c;
    b.reserve(a.capacity());
    c.reserve(a.capacity());
    arena::on = true;
    p.run(where + kRate / 100, b);
    arena::on = false;
    size_t moved = 0;
    for (size_t i = 0; i < size; i += 4096) moved += memcmp(&copy[i], arena::base + i, std::min<size_t>(4096, size - i)) != 0;
    arena::on = true;
    p.run(end, b);
    arena::on = false;
    size_t moved2 = 0;
    for (size_t i = 0; i < size; i += 4096) moved2 += memcmp(&copy[i], arena::base + i, std::min<size_t>(4096, size - i)) != 0;
    memcpy(arena::base, copy.data(), size);
    p.next = next, p.at = where;
    arena::on = true;
    p.run(end, c);
    arena::on = false;
    printf("%s %s snap: state %.1f MB, changing %.2f MB in 10 ms, %.2f MB by the end, copied in %.2f ms, played on twice: %s (%.0f dB), %ld news\n",
           who, w.what.c_str(), size / 1e6, moved * 4096 / 1e6, moved2 * 4096 / 1e6, (t1 - t0) * 1e3,
           mark(b) == mark(c) ? "the same samples" : "NOT the same", apart(b, c), g_news);
    return 0;
  }
  if (w.list == "from" || w.list == "edit") {  // begin in mid-song, or put one note in: when is it as in the whole render?
    Synth* s = make(w);
    Player p(*s, w);
    p.run(end, a);
    Way w2 = w;
    if (w.list == "edit") w2.extra = w.snap;
    Synth* s2 = make(w2);
    Player p2(*s2, w2);
    Sound b;
    b.reserve(a.capacity());
    if (w.list == "from") p2.begin(long(w.snap * kRate));
    long begin = p2.at;
    p2.run(end, b);
    if (w.list == "edit") begin = long(w.snap * kRate) / p2.block * p2.block, b.erase(b.begin(), b.begin() + 2 * begin);
    Sound rest(a.begin() + 2 * begin, a.end());
    printf("%s %s %s at %.2f s: under -60 dB after %.2f s, -100 after %.2f, -200 after %.2f (-1: never)\n", who, w.what.c_str(),
           w.list.c_str(), w.snap, settles(rest, b, -60), settles(rest, b, -100), settles(rest, b, -200));
    return 0;
  }
  double t0 = now();
  Synth* s = make(w);
  double t1 = now(), c1 = cpu();
  Player p(*s, w);
  p.run(end, a);
  double t2 = now(), c2 = cpu();
  double m = 0, e = 0;
  bool bad = false;
  for (float f : a) { m = std::max(m, (double)std::fabs(f)); e += f * f; bad |= !std::isfinite(f); }
  std::string more;
  for (auto& kv : w.set) more += " " + kv.first + "=" + std::to_string(kv.second).substr(0, 6);
  printf("%s %s%s block=%d: %.1f times real time (%.3f s for %.0f s, cpu %.3f), opened in %.0f ms, peak %.1f dB, rms %.1f dB%s, mark %016llx, %ld news\n",
         who, w.what.c_str(), more.c_str(), p.block, w.seconds / (t2 - t1), t2 - t1, w.seconds, c2 - c1, (t1 - t0) * 1e3, db(m),
         db(sqrt(e / a.size())), bad ? ", NOT FINITE" : "", (unsigned long long)mark(a), g_news);
  if (!w.out.empty()) {
    FILE* f = fopen(w.out.c_str(), "wb");
    if (!f) { perror(w.out.c_str()); return 1; }
    fwrite(a.data(), 4, a.size(), f);
    fclose(f);
  }
  return 0;
}
