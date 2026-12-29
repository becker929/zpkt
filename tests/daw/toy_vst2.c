/* A small VST2 effect for the tests of the plug-in host, written from the public description of the interface (no SDK).
   Parameters: 0 an echo's feedback, 1 how much of a slow sine of its own is added to the gain, 2 its delay in samples
   (times 100000). The sine runs from when the plug-in is switched on, so two takes that start at different places of
   a song differ by it, as those of a chorus or a reverb with a motion do. 3 makes it stop dead in a copy of the process
   it was opened in, as a plug-in would that cannot be copied. At a
   quarter it is only half as loud there. With 4 it falls asleep in a pause, and the sine starts anew when it wakes.
   With 5 it counts the silent samples it ever heard and keeps that to itself, but for one second in every ten, in
   which its gain hangs on it: two takes with another past sound the same for a while, and then they do not.
   With 6 it adds up all it ever heard, and a quiet tone hangs on a million times that: a change of the last bit
   is one for good, and one that counts, as in some distortions.
   Built with -DINSTRUMENT it is one, of four voices that take the notes in turn: the motion then is how much each
   voice's tone hangs on how many notes that voice has played before. */
#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

typedef struct AEffect AEffect;
typedef intptr_t (*Host)(AEffect *, int32_t, int32_t, intptr_t, void *, float);
struct AEffect {
  int32_t magic;
  intptr_t (*dispatcher)(AEffect *, int32_t, int32_t, intptr_t, void *, float);
  void *process;
  void (*set)(AEffect *, int32_t, float);
  float (*get)(AEffect *, int32_t);
  int32_t programs, params, inputs, outputs, flags;
  intptr_t r1, r2;
  int32_t delay, q1, q2;
  float ratio;
  void *object, *user;
  int32_t id, version;
  void (*replacing)(AEffect *, float **, float **, int32_t);
  void *doubles;
  char future[56];
};
#define SIZE 100000
typedef struct {
  float values[7], line[2][SIZE];
  long at, ran, still, silent;
  int home, next, pitch[4], played[4];
  double phase[4], sum;
} Toy;
typedef struct {
  int32_t type, bytes, delta, flags, length, offset;
  unsigned char midi[4];
} Midi;
typedef struct {
  int32_t count;
  intptr_t reserved;
  Midi *events[2];
} Events;

static void play(Toy *toy, Events *events) {
  for (int k = 0; k < events->count; k++) {
    unsigned char *midi = events->events[k]->midi;
    if (midi[0] == 0x90) {
      int voice = toy->next++ % 4;
      toy->pitch[voice] = midi[1], toy->phase[voice] = 0, toy->played[voice]++;
    } else if (midi[0] == 0x80) {
      for (int voice = 0; voice < 4; voice++)
        if (toy->pitch[voice] == midi[1]) toy->pitch[voice] = 0;
    }
  }
}
static float voices(Toy *toy) {
  double sum = 0;
  for (int v = 0; v < 4; v++) {
    if (!toy->pitch[v]) continue;
    toy->phase[v] += 440 * pow(2, (toy->pitch[v] - 69) / 12.0) / 44100;
    sum += 0.1 * sin(6.283185307 * toy->phase[v]) * (1 + toy->values[1] * (toy->played[v] % 7));
  }
  return (float)sum;
}

static const char *NAMES[] = {"Feedback", "Motion", "Delay", "Alone", "Sleeps", "Secret", "Crumbs"};
static intptr_t dispatch(AEffect *fx, int32_t op, int32_t i, intptr_t v, void *p, float f) {
  Toy *toy = fx->object;
  (void)f;
  if (op == 12 && v) memset(toy->line, 0, sizeof toy->line), toy->at = toy->ran = toy->silent = 0, toy->sum = 0;
  if (op == 25) play(toy, p);
  if (op == 8) strcpy(p, NAMES[i]);
  if (op == 6) strcpy(p, i == 2 ? "smp" : i < 2 ? "%" : "");
  if (op == 7 && i == 2) sprintf(p, "%ld", 1 + (long)(toy->values[2] * (SIZE - 1)));
  if (op == 7 && i != 2) i < 2 ? sprintf(p, "%.1f", 100 * toy->values[i]) : sprintf(p, toy->values[i] > 0.5f ? "On" : "Off");
  if (op == 1) free(toy), free(fx);
  return 0;
}
static void set(AEffect *fx, int32_t i, float v) { ((Toy *)fx->object)->values[i] = v; }
static float get(AEffect *fx, int32_t i) { return ((Toy *)fx->object)->values[i]; }
static void run(AEffect *fx, float **in, float **out, int32_t n) {
  Toy *toy = fx->object;
  if (toy->values[3] > 0.5f && toy->home != getpid()) abort();
#ifdef INSTRUMENT
  for (int32_t k = 0; k < n; k++) out[0][k] = out[1][k] = voices(toy);
  (void)in;
  return;
#endif
  float loud = toy->values[3] > 0.2f && toy->home != getpid() ? 0.5f : 1.0f;
  long back = 1 + (long)(toy->values[2] * (SIZE - 1));
  for (int32_t k = 0; k < n; k++, toy->at = (toy->at + 1) % SIZE, toy->ran++) {
    toy->still = in[0][k] == 0 ? toy->still + 1 : 0;
    if (toy->values[4] > 0.5f && toy->still > 10000) toy->ran = 0;
    toy->silent += in[0][k] == 0;
    float gain = 1.0f + toy->values[1] * sinf((float)(toy->ran % 1000000) * 1e-4f);
    if (toy->values[5] > 0.5f && toy->ran % 441000 > 396900) gain += 1e-6f * (float)(toy->silent % 100000);
    for (int ch = 0; ch < 2; ch++) {
      float wet = toy->line[ch][(toy->at + SIZE - back) % SIZE] * toy->values[0];
      toy->line[ch][toy->at] = in[ch][k] + wet;
      out[ch][k] = (in[ch][k] + wet) * gain * loud;
    }
    if (toy->values[6] > 0.5f) {
      toy->sum += in[0][k];
      out[0][k] += 0.01f * (float)sin(1e6 * toy->sum);
    }
  }
}
__attribute__((visibility("default"))) AEffect *VSTPluginMain(Host host) {
  AEffect *fx = calloc(1, sizeof *fx);
  (void)host;
  fx->magic = 0x56737450, fx->dispatcher = dispatch, fx->set = set, fx->get = get, fx->replacing = run;
  fx->params = 7, fx->inputs = fx->outputs = 2, fx->flags = 1 << 4, fx->id = 0x7a746f79, fx->version = 1;
  Toy *toy = fx->object = calloc(1, sizeof(Toy));
  toy->home = getpid();
#ifdef INSTRUMENT
  fx->flags |= 1 << 8, fx->inputs = 0;
#endif
  return fx;
}
