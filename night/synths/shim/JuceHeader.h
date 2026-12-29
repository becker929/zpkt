// Stands in for JUCE. Vital's sound engine needs only this much of it. Nothing here is taken from JUCE.
#pragma once
#include <algorithm>
#include <atomic>
#include <cfloat>
#include <climits>
#include <cmath>
#include <complex>
#include <cstdint>
#include <cstring>
#include <functional>
#include <iostream>
#include <limits>
#include <map>
#include <memory>
#include <set>
#include <string>
#include <utility>
#include <vector>
#include "kissfft/kissfft.h"
#if defined(__SSE2__)
#include <immintrin.h>
#endif
#if defined(__APPLE__)  // Vital includes it inside a namespace of its own, so it has to be here already
#define VIMAGE_H
#include <Accelerate/Accelerate.h>
#endif
#define JUCE_LEAK_DETECTOR(x)
#define JUCE_DECLARE_NON_COPYABLE_WITH_LEAK_DETECTOR(x) x(const x&) = delete; x& operator=(const x&) = delete;
#define JUCE_DECLARE_NON_COPYABLE(x) x(const x&) = delete; x& operator=(const x&) = delete;
struct String {
  std::string s;
  String() {}
  String(const char* c) : s(c) {}
  String(const std::string& c) : s(c) {}
  std::string toStdString() const { return s; }
};
struct StringArray {};
struct File {};
struct MemoryOutputStream {
  MemoryOutputStream(size_t = 0) {}
  const void* getData() const { return nullptr; }
  size_t getDataSize() const { return 0; }
};
struct Base64 {
  static String toBase64(const void*, size_t) { return {}; }
  template <class O> static bool convertFromBase64(O&, const std::string&) { return false; }
};
struct FloatVectorOperations {
  static void disableDenormalisedNumberSupport(bool = true) {
#if defined(__SSE2__)
    _mm_setcsr(_mm_getcsr() | 0x8040);
#elif defined(__aarch64__)
    uint64_t r;
    asm volatile("mrs %0, fpcr" : "=r"(r));
    asm volatile("msr fpcr, %0" : : "r"(r | (1ull << 24)));
#endif
  }
};
