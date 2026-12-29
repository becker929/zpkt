/* A small VST3 effect for the tests of the plug-in host, written from the public description of the interface (no SDK).
   Its two halves are two objects, as in most plug-ins, and the controller knows nothing until the component has sent it a
   message: then it has five knobs. Drive (0 to 100 %, a gain of 1 to 2), Cutoff (20 Hz to 20 kHz, heard as a gain too), Type
   (Off, Soft, Hard: a gain of 1, 0.5 and 0.25), and in the group "Late" Tone (a gain of 1 to 0.5, taken over only when the
   plug-in is given a state) and Size (the same as Drive). Two more are not for people: a meter, and one named as a MIDI
   controller. */
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef unsigned char Id[16];
typedef struct Object {
  void **table;
  int kind; /* 0: the factory, 1: component, 2: processor, 3: component's end of the line, 4: controller, 5: its end, 6: groups */
  struct Half *half;
} Object;
#define KNOBS 5
typedef struct Half {
  Object faces[3];
  double told[KNOBS], tone, given[KNOBS];
  void *host, *other;
  int knows;
} Half;
#define CALL(of, place, gives, takes, ...) ((gives(*) takes)(*(void ***)(of))[place])(of, ##__VA_ARGS__)

static const uint32_t IDS[] = {
    0xE831FF31, 0xF2D54301, 0x928EBBEE, 0x25697802, /* component */
    0x42043F99, 0xB7DA453C, 0xA569E79D, 0x9AAEC33D, /* processor */
    0x70A4156F, 0x6E6E4026, 0x989148BF, 0xAA60D8D1, /* a line's end */
    0xDCD7BBE3, 0x7742448D, 0xA874AACC, 0x979C759E, /* controller */
    0x3D4BD6B5, 0x913A4FD2, 0xA886E768, 0xA5EB92C1, /* groups */
};
static void id_of(int k, Id out) {
  for (int i = 0; i < 16; i++) out[i] = (unsigned char)(IDS[k * 4 + i / 4] >> (24 - 8 * (i % 4)));
}
static int is(const void *wants, int k) {
  Id id;
  id_of(k, id);
  return !memcmp(wants, id, 16);
}
static void *TABLES[7][20];
static double START[KNOBS] = {0, 1, 0, 0, 0};

static int32_t query(Object *o, const void *wants, void **out) {
  static const int FACE[2][3] = {{0, 1, 2}, {3, 2, 4}};
  int controls = o->kind >= 4;
  *out = NULL;
  for (int i = 0; o->kind && i < 3; i++)
    if (is(wants, FACE[controls][i])) *out = &o->half->faces[i];
  return *out ? 0 : -1;
}
static uint32_t count(Object *o) { return (void)o, 1; }
static int32_t ok(void) { return 0; }

static Half *half(int controls) {
  Half *h = calloc(1, sizeof *h);
  for (int i = 0; i < 3; i++) h->faces[i] = (Object){TABLES[1 + 3 * controls + i], 1 + 3 * controls + i, h};
  memcpy(h->told, START, sizeof START);
  return h;
}
static int32_t initialize(Object *o, void *host) { return o->half->host = host, 0; }

/* The component. */
static int32_t its_controller(Object *o, void *out) { return (void)o, memset(out, 'c', 16), 0; }
static int32_t buses(Object *o, int32_t media, int32_t way) { return (void)o, (void)way, media == 0; }
typedef struct {
  int32_t media, way, channels;
  uint16_t name[128];
  int32_t kind, flags;
} Bus;
static int32_t bus(Object *o, int32_t media, int32_t way, int32_t i, Bus *out) {
  (void)o, (void)i;
  return memset(out, 0, sizeof *out), out->media = media, out->way = way, out->channels = 2, 0;
}
static int32_t set_state(Object *o, void *stream) {
  int32_t done = 0;
  double held[KNOBS];
  CALL(stream, 3, int32_t, (void *, void *, int32_t, int32_t *), held, sizeof held, &done);
  if (done != sizeof held) return 1;
  memcpy(o->half->told, held, sizeof held);
  memcpy(o->half->given, held, sizeof held);
  return o->half->tone = held[3], 0;
}
static int32_t get_state(Object *o, void *stream) {
#ifdef FORGETS /* it hands out the state that it was given, without what it was told since */
  double *mine = o->half->given;
#else
  double *mine = o->half->told;
#endif
  return CALL(stream, 4, int32_t, (void *, void *, int32_t, int32_t *), mine, sizeof o->half->told, NULL);
}

/* The processor. */
typedef struct {
  int32_t channels;
  uint64_t silent;
  float **at;
} Sides;
typedef struct {
  int32_t mode, size, samples, inputs, outputs;
  Sides *in, *out;
  void *changes;
} Data;
static uint32_t late(Object *o) { return (void)o, 0; }
static int32_t process(Object *o, Data *data) {
  Half *h = o->half;
  int many = data->changes ? CALL(data->changes, 3, int32_t, (void *)) : 0;
  for (int i = 0; i < many; i++) {
    void *queue = CALL(data->changes, 4, void *, (void *, int32_t), i);
    uint32_t param = CALL(queue, 3, uint32_t, (void *));
    int32_t at, points = CALL(queue, 4, int32_t, (void *));
    if (param >= 100 && param < 100 + KNOBS)
      CALL(queue, 5, int32_t, (void *, int32_t, int32_t *, double *), points - 1, &at, &h->told[param - 100]);
  }
  double kind = floor(fmin(h->told[2] * 3, 2));
  double gain = (1 + h->told[0]) * (0.5 + 0.5 * h->told[1]) * pow(0.5, kind) * (1 - 0.5 * h->tone) * (1 + h->told[4]);
  for (int ch = 0; ch < 2; ch++)
    for (int i = 0; i < data->samples; i++) data->out->at[ch][i] = data->in->at[ch][i] * (float)gain;
  return 0;
}

/* The line between the two: the component says hello, in a message that the host makes. */
static int32_t meet(Object *o, void *other) {
  Half *h = o->half;
  h->other = other;
  if (o->kind != 3) return 0;
  Id id;
  void *message = NULL;
  for (int i = 0; i < 4; i++)
    for (int b = 0; b < 4; b++)
      id[4 * i + b] = (unsigned char)((uint32_t[]){0x936F033B, 0xC6C047DB, 0xBB0882F8, 0x13C1E613}[i] >> (24 - 8 * b));
  CALL(h->host, 4, int32_t, (void *, void *, void *, void **), id, id, &message);
  if (!message) return 1;
  CALL(message, 4, void, (void *, const char *), "hello");
  void *held = CALL(message, 5, void *, (void *));
  CALL(held, 9, int32_t, (void *, const char *, const void *, uint32_t), "five", "12345", 5);
  return CALL(other, 5, int32_t, (void *, void *), message);
}
static int32_t hears(Object *o, void *message) {
  const void *held = NULL;
  uint32_t size = 0;
  if (strcmp(CALL(message, 3, const char *, (void *)), "hello")) return 1;
  void *its = CALL(message, 5, void *, (void *));
  CALL(its, 10, int32_t, (void *, const char *, const void **, uint32_t *), "five", &held, &size);
  return o->half->knows = size == 5 && !memcmp(held, "12345", 5), 0;
}

/* The controller. */
typedef struct {
  uint32_t id;
  uint16_t title[128], brief[128], units[128];
  int32_t steps;
  double start;
  int32_t unit, flags;
} Info;
static void wide(uint16_t *out, const char *text) {
  do *out++ = (unsigned char)*text;
  while (*text++);
}
static int32_t knobs(Object *o) { return o->half->knows ? KNOBS + 2 : 0; }
static int32_t knob(Object *o, int32_t i, Info *out) {
  static const char *NAMES[] = {"Drive", "Cutoff", "Type", "Tone", "Size", "Meter", "MIDI CC 0|1"};
  if (!o->half->knows || i < 0 || i >= KNOBS + 2) return 1;
  memset(out, 0, sizeof *out);
  out->id = 100 + i, wide(out->title, NAMES[i]), out->flags = i == 5 ? 2 : 1;
  out->unit = i == 3 || i == 4 ? 7 : 0, out->steps = i == 2 ? 2 : 0;
  if (i == 0) wide(out->units, "%");
  return 0;
}
static int32_t shows(Object *o, uint32_t id, double at, uint16_t *out) {
  char text[64] = "";
  double hz = 20 * pow(1000, at);
  (void)o;
#ifdef PANS /* Tone shows a side with its letter in front */
  int side = (int)round(at * 100 - 50);
  if (id == 103) snprintf(text, 64, side ? "%s%d" : "0", side < 0 ? "L" : side > 0 ? "R" : "", abs(side));
  else
#endif
#ifdef TWO_UNITS /* as Serum shows a volume */
  if (id == 100) snprintf(text, 64, at > 0 ? "%.0f%% (%.1f dB)" : "0%% (-inf dB)", at * 100, 40 * log10(at));
  else
#endif
  if (id == 101) snprintf(text, 64, hz < 1000 ? "%.0f Hz" : "%.1f kHz", hz < 1000 ? hz : hz / 1000);
  else if (id == 102) snprintf(text, 64, "%s", at < 0.33 ? "Off" : at < 0.67 ? "Soft" : "Hard");
  else snprintf(text, 64, "%.0f", at * 100);
  return wide(out, text), 0;
}
static double plain(Object *o, uint32_t id, double at) { return (void)o, id == 101 ? 20 * pow(1000, at) : at; }
static double stands(Object *o, uint32_t id) { return id - 100 < KNOBS ? o->half->told[id - 100] : 0; }
static int32_t groups(Object *o) { return (void)o, 2; }
typedef struct {
  int32_t id, parent;
  uint16_t name[128];
  int32_t programs;
} Group;
static int32_t group(Object *o, int32_t i, Group *out) {
  return (void)o, memset(out, 0, sizeof *out), out->id = 7 * i, wide(out->name, i ? "Late" : "Root"), 0;
}

/* The factory. */
typedef struct {
  Id id;
  int32_t many;
  char category[32], name[64];
} Class;
static int32_t classes(Object *o) { return (void)o, 1; }
static int32_t class(Object *o, int32_t i, Class *out) {
  (void)o, (void)i, memset(out, 0, sizeof *out), memset(out->id, 'p', 16);
  return strcpy(out->category, "Audio Module Class"), strcpy(out->name, "toy3"), 0;
}
static int32_t create(Object *o, const char *of, const void *wants, void **out) {
  return query(half(*of == 'c')->faces, wants, out) ? -1 : ((void)o, 0);
}

static void fill(int k, void *const *methods, int many) {
  TABLES[k][0] = query, TABLES[k][1] = TABLES[k][2] = count;
  for (int i = 3; i < 20; i++) TABLES[k][i] = ok;
  for (int i = 0; i < many; i++)
    if (methods[i]) TABLES[k][3 + i] = methods[i];
}
#define FILL(k, ...) fill(k, (void *[]){__VA_ARGS__}, sizeof((void *[]){__VA_ARGS__}) / sizeof(void *))
__attribute__((visibility("default"))) void *GetPluginFactory(void) {
  static Object factory = {TABLES[0], 0, NULL};
  FILL(0, NULL, classes, class, create);
  FILL(1, initialize, NULL, its_controller, NULL, buses, bus, NULL, NULL, NULL, set_state, get_state);
  FILL(2, NULL, NULL, NULL, late, NULL, NULL, process);
  FILL(3, meet, NULL, hears);
  FILL(4, initialize, NULL, set_state, NULL, NULL, knobs, knob, shows, NULL, plain, plain, stands);
  FILL(5, meet, NULL, hears);
  FILL(6, groups, group);
  return &factory;
}
