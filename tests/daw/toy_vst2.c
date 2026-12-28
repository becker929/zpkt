/* A small VST2 effect for the tests of the plug-in host, written from the public description of the interface (no SDK).
   Parameters: 0 an echo's feedback, 1 how much of a slow sine of its own is added to the gain, 2 its delay in samples
   (times 100000). The sine runs from when the plug-in is switched on, so two takes that start at different places of
   a song differ by it, as those of a chorus or a reverb with a motion do. */
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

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
  float values[3], line[2][SIZE];
  long at, ran;
} Toy;

static intptr_t dispatch(AEffect *fx, int32_t op, int32_t i, intptr_t v, void *p, float f) {
  Toy *toy = fx->object;
  (void)i, (void)p, (void)f;
  if (op == 12 && v) memset(toy->line, 0, sizeof toy->line), toy->at = toy->ran = 0;
  if (op == 1) free(toy), free(fx);
  return 0;
}
static void set(AEffect *fx, int32_t i, float v) { ((Toy *)fx->object)->values[i] = v; }
static float get(AEffect *fx, int32_t i) { return ((Toy *)fx->object)->values[i]; }
static void run(AEffect *fx, float **in, float **out, int32_t n) {
  Toy *toy = fx->object;
  long back = 1 + (long)(toy->values[2] * (SIZE - 1));
  for (int32_t k = 0; k < n; k++, toy->at = (toy->at + 1) % SIZE, toy->ran++) {
    float gain = 1.0f + toy->values[1] * sinf((float)(toy->ran % 1000000) * 1e-4f);
    for (int ch = 0; ch < 2; ch++) {
      float wet = toy->line[ch][(toy->at + SIZE - back) % SIZE] * toy->values[0];
      toy->line[ch][toy->at] = in[ch][k] + wet;
      out[ch][k] = (in[ch][k] + wet) * gain;
    }
  }
}
__attribute__((visibility("default"))) AEffect *VSTPluginMain(Host host) {
  AEffect *fx = calloc(1, sizeof *fx);
  (void)host;
  fx->magic = 0x56737450, fx->dispatcher = dispatch, fx->set = set, fx->get = get, fx->replacing = run;
  fx->params = 3, fx->inputs = fx->outputs = 2, fx->flags = 1 << 4, fx->id = 0x7a746f79, fx->version = 1;
  fx->object = calloc(1, sizeof(Toy));
  return fx;
}
