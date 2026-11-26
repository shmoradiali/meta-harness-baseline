// solver INPUT OUTPUT
//
// Maximum cardinality matching in a general graph (DIMACS edge format in, "matching K" and the
// K edges out).  The matching itself is in core.h; this file is everything around it: reading
// and parsing the input, building the adjacency arrays, writing the answer, and the few system
// calls the program needs.
//
// The program uses no library.  Built with -DNOLIBC it is a static executable with its own
// entry point (it starts in a fraction of the time a dynamically linked C++ program needs);
// built without, it is an ordinary dynamically linked program with main().  The two builds run
// the same code.  The static one hands over to the dynamic one (solver-dynamic, next to it)
// when LD_PRELOAD is set, because a static executable cannot honour LD_PRELOAD (a profiler that
// is preloaded would otherwise see nothing).
//
// One line of statistics (sizes, counts and the time of each stage in units of 1000 clock
// ticks) goes to stderr.

#include <cpuid.h>
#include <immintrin.h>
#include <stddef.h>
#include <stdint.h>

#include "core.h"

// ---------------------------------------------------------------------------------------
// System calls (Linux x86-64)
// ---------------------------------------------------------------------------------------
static inline long sys6(long nr, long a, long b, long c, long d, long e, long f) {
  register long r10 __asm__("r10") = d;
  register long r8 __asm__("r8") = e;
  register long r9 __asm__("r9") = f;
  long ret;
  __asm__ volatile("syscall"
                   : "=a"(ret)
                   : "a"(nr), "D"(a), "S"(b), "d"(c), "r"(r10), "r"(r8), "r"(r9)
                   : "rcx", "r11", "memory");
  return ret;
}
static inline long sys3(long nr, long a, long b, long c) { return sys6(nr, a, b, c, 0, 0, 0); }

enum {
  SYS_read = 0,
  SYS_write = 1,
  SYS_open = 2,
  SYS_close = 3,
  SYS_fstat = 5,
  SYS_mmap = 9,
  SYS_munmap = 11,
  SYS_madvise = 28,
  SYS_execve = 59,
  SYS_readlink = 89,
  SYS_exit_group = 231
};
enum { O_RDONLY_ = 0, O_WRONLY_ = 1, O_CREAT_ = 0x40, O_TRUNC_ = 0x200 };
enum { PROT_READ_ = 1, PROT_WRITE_ = 2 };
enum { MAP_PRIVATE_ = 2, MAP_FIXED_ = 0x10, MAP_ANONYMOUS_ = 0x20, MAP_NORESERVE_ = 0x4000, MAP_POPULATE_ = 0x8000 };
enum { MADV_HUGEPAGE_ = 14, MADV_POPULATE_WRITE_ = 23 };

[[noreturn]] static void sys_exit(int code) {
  for (;;) sys3(SYS_exit_group, code, 0, 0);
}

#ifdef NOLIBC
// The compiler may call these for copies and fills.
extern "C" {
void* memset(void* d, int c, size_t n) {
  void* r = d;
  __asm__ volatile("rep stosb" : "+D"(d), "+c"(n) : "a"(c) : "memory");
  return r;
}
void* memcpy(void* d, const void* s, size_t n) {
  void* r = d;
  __asm__ volatile("rep movsb" : "+D"(d), "+S"(s), "+c"(n) : : "memory");
  return r;
}
void* memmove(void* d, const void* s, size_t n) {
  if ((uintptr_t)d - (uintptr_t)s >= n) return memcpy(d, s, n);
  char* dd = (char*)d + n - 1;  // overlapping, d behind s: copy backwards
  const char* ss = (const char*)s + n - 1;
  __asm__ volatile("std\n rep movsb\n cld" : "+D"(dd), "+S"(ss), "+c"(n) : : "memory");
  return d;
}
size_t strlen(const char* s) {
  const char* p = s;
  size_t n = ~(size_t)0;
  __asm__ volatile("repne scasb" : "+D"(p), "+c"(n) : "a"(0) : "memory");
  return (size_t)(p - s) - 1;
}
int memcmp(const void* a, const void* b, size_t n) {
  const volatile unsigned char* x = (const volatile unsigned char*)a;
  const volatile unsigned char* y = (const volatile unsigned char*)b;
  for (size_t i = 0; i < n; ++i)
    if (x[i] != y[i]) return x[i] < y[i] ? -1 : 1;
  return 0;
}
}
#endif

static size_t str_len(const char* s) {
  size_t n = 0;
  while (s[n]) ++n;
  return n;
}
static void err_str(const char* s) { sys3(SYS_write, 2, (long)s, (long)str_len(s)); }
[[noreturn]] static void die(const char* msg) {
  err_str("solver: ");
  err_str(msg);
  err_str("\n");
  sys_exit(1);
}
// ---------------------------------------------------------------------------------------
// Memory: anonymous mappings (zero-filled).  Large ones ask for 2 MB pages, which are several
// times cheaper to fault in than 4 KB pages when most of the memory is used.
// ---------------------------------------------------------------------------------------
static const size_t PAGE = 4096;
static const size_t HUGE = (size_t)2 << 20;

static void* map_anon(size_t bytes, bool huge) {
  if (bytes == 0) bytes = 1;
  if (huge) {
    size_t len = (bytes + HUGE - 1) & ~(HUGE - 1);
    long p = sys6(SYS_mmap, 0, (long)(len + HUGE), PROT_READ_ | PROT_WRITE_,
                  MAP_PRIVATE_ | MAP_ANONYMOUS_ | MAP_NORESERVE_, -1, 0);
    if (p < 0 && p > -4096) die("out of memory");
    char* a = (char*)(((uintptr_t)p + HUGE - 1) & ~(uintptr_t)(HUGE - 1));
    sys3(SYS_madvise, (long)a, (long)len, MADV_HUGEPAGE_);
    return a;
  }
  size_t len = (bytes + PAGE - 1) & ~(PAGE - 1);
  long p = sys6(SYS_mmap, 0, (long)len, PROT_READ_ | PROT_WRITE_,
                MAP_PRIVATE_ | MAP_ANONYMOUS_ | MAP_NORESERVE_, -1, 0);
  if (p < 0 && p > -4096) die("out of memory");
  return (void*)p;
}

// A mapping that starts on a 2 MB boundary, without 2 MB pages; huge_pages asks for them on a
// part of it.
static char* map_aligned(size_t bytes) {
  const size_t len = (bytes + HUGE - 1) & ~(HUGE - 1);
  long p = sys6(SYS_mmap, 0, (long)(len + HUGE), PROT_READ_ | PROT_WRITE_,
                MAP_PRIVATE_ | MAP_ANONYMOUS_ | MAP_NORESERVE_, -1, 0);
  if (p < 0 && p > -4096) die("out of memory");
  return (char*)(((uintptr_t)p + HUGE - 1) & ~(uintptr_t)(HUGE - 1));
}
static void huge_pages(char* from, char* to) {
  if (to > from) sys3(SYS_madvise, (long)from, (long)(to - from), MADV_HUGEPAGE_);
}

// Faults in [p, p + bytes) in one go.  One call costs much less than a page fault per page,
// above all at the start of a run, when the processor is still slow; it is only worth it for
// memory that is certainly used.  (Linux 5.14 and later; otherwise nothing happens and the
// pages come one by one.)
static void populate(void* p, size_t bytes) {
  if (bytes) sys3(SYS_madvise, (long)((uintptr_t)p & ~(uintptr_t)(PAGE - 1)),
                  (long)(bytes + ((uintptr_t)p & (PAGE - 1))), MADV_POPULATE_WRITE_);
}

// A region that is handed out front to back.
struct Arena {
  char* base = nullptr;
  size_t used = 0, size = 0;
  void reserve(size_t bytes) { size += (bytes + 63) & ~(size_t)63; }
  bool huge = false;
  void create(size_t huge_from) {
    huge = size >= huge_from;
    base = (char*)map_anon(size, huge);
  }
  void* take(size_t bytes) {
    void* p = base + used;
    used += (bytes + 63) & ~(size_t)63;
    if (used > size) die("arena overflow");
    return p;
  }
};

// ---------------------------------------------------------------------------------------
// Input
// ---------------------------------------------------------------------------------------
// The file is mapped; behind its end at least 4096 zero bytes can be read.
static bool load_input(const char* path, const char*& buf, size_t& size) {
  long fd = sys3(SYS_open, (long)path, O_RDONLY_, 0);
  if (fd < 0) return false;
  unsigned char stbuf[256];
  size_t fsize = 0;
  bool regular = false;
  if (sys3(SYS_fstat, fd, (long)stbuf, 0) == 0) {
    uint32_t mode;
    int64_t sz;
    __builtin_memcpy(&mode, stbuf + 24, 4);
    __builtin_memcpy(&sz, stbuf + 48, 8);
    regular = (mode & 0170000) == 0100000;
    if (sz > 0) fsize = (size_t)sz;
  }
  if (regular && fsize > 0) {
    size_t maplen = ((fsize + PAGE - 1) & ~(PAGE - 1)) + PAGE;
    long base = sys6(SYS_mmap, 0, (long)maplen, PROT_READ_, MAP_PRIVATE_ | MAP_ANONYMOUS_ | MAP_NORESERVE_, -1, 0);
    if (!(base < 0 && base > -4096)) {
      long r = sys6(SYS_mmap, base, (long)fsize, PROT_READ_, MAP_PRIVATE_ | MAP_FIXED_ | MAP_POPULATE_, fd, 0);
      if (r == base) {
        sys3(SYS_close, fd, 0, 0);
        buf = (const char*)base;
        size = fsize;
        return true;
      }
      sys3(SYS_munmap, base, (long)maplen, 0);
    }
  }
  // Anything else (not a regular file, or it cannot be mapped): read it.
  size_t cap = (fsize > ((size_t)1 << 20) ? fsize : ((size_t)1 << 20)) + 2 * PAGE;
  char* b = (char*)map_anon(cap, false);
  size_t len = 0;
  for (;;) {
    if (cap - len <= PAGE) {
      size_t ncap = cap * 2;
      char* nb = (char*)map_anon(ncap, false);
      __builtin_memcpy(nb, b, len);
      sys3(SYS_munmap, (long)b, (long)cap, 0);
      b = nb;
      cap = ncap;
    }
    long got = sys3(SYS_read, fd, (long)(b + len), (long)(cap - len - PAGE));
    if (got == -4 /* EINTR */) continue;
    if (got < 0) {
      sys3(SYS_close, fd, 0, 0);
      return false;
    }
    if (got == 0) break;
    len += (size_t)got;
  }
  sys3(SYS_close, fd, 0, 0);
  buf = b;
  size = len;
  return true;
}

// The digits [e - L, e), 1 <= L <= 8, as a number.  The 8 bytes before e must be readable.
__attribute__((always_inline)) static inline uint32_t swar_number(const char* e, unsigned L) {
  uint64_t w;
  __builtin_memcpy(&w, e - 8, 8);
  w &= ~(uint64_t)0 << (64 - 8 * L);
  w = (w & 0x0F0F0F0F0F0F0F0FULL) * 2561 >> 8;
  w = (w & 0x00FF00FF00FF00FFULL) * 6553601 >> 16;
  w = (w & 0x0000FFFF0000FFFFULL) * 42949672960001ULL >> 32;
  return (uint32_t)w;
}

static inline bool is_blank(char ch) { return ch == ' ' || ch == '\t' || ch == '\r'; }

// A decimal number after blanks; false if there is none.  Huge values saturate.
static inline bool slow_number(const char*& p, const char* end, uint64_t& value) {
  while (p < end && is_blank(*p)) ++p;
  if (p >= end || (unsigned)(*p - '0') > 9u) return false;
  uint64_t x = 0;
  while (p < end && (unsigned)(*p - '0') <= 9u) {
    if (x < ((uint64_t)1 << 40)) x = x * 10 + (unsigned)(*p - '0');
    ++p;
  }
  value = x;
  return true;
}

#ifndef COMPACT_LAYOUT  // tests: 0 = the layout of round 5 for all sizes
#define COMPACT_LAYOUT 1
#endif
#ifndef PARSE_PF
#define PARSE_PF 2048  // how far ahead of the parsers the input is fetched (bytes)
#endif

struct Parsed {
  uint32_t* E = nullptr;  // pairs; an endpoint that is no valid id is stored as 0
  size_t m = 0;
  uint64_t N = 0, M = 0;  // of the "p" line
  bool haveN = false;
};

// One line in the general way, as the evaluator's checker reads it: a line whose first
// character is 'e' gives an edge (two numbers, each after any blanks), a line whose first
// character is 'p' gives the number of nodes ("p WORD N M"; the last such line counts), and
// every other line is skipped.
static const char* slow_line(const char* p, const char* end, Parsed& out) {
  const char ch = *p;
  if (ch == 'e') {
    ++p;
    uint64_t a, b;
    if (slow_number(p, end, a) && slow_number(p, end, b)) {
      out.E[2 * out.m] = a <= 0x7FFFFFFFu ? (uint32_t)a : 0;
      out.E[2 * out.m + 1] = b <= 0x7FFFFFFFu ? (uint32_t)b : 0;
      ++out.m;
    }
  } else if (ch == 'p') {
    ++p;
    while (p < end && is_blank(*p)) ++p;
    while (p < end && !is_blank(*p) && *p != '\n') ++p;  // the word "edge"
    uint64_t a, b;
    if (slow_number(p, end, a)) {
      out.N = a <= 0x7FFFFFFFu ? a : 0x7FFFFFFFu;
      out.haveN = true;
      out.M = slow_number(p, end, b) ? b : 0;
    }
  }
  while (p < end && *p != '\n') ++p;
  return p < end ? p + 1 : end;
}

// Lines of the exact form "e U V\n" with numbers of at most 8 digits that fit, with the
// newline, into 16 bytes are parsed without a loop over their characters; all others go
// through slow_line.
STAGE static const char* parse_sse2(const char* const begin, const char* p, const char* const stop,
                                    const char* const end, Parsed& out) {
  const char* const fast_from = begin + 8;
  uint32_t* const E = out.E;
  size_t m = 0;
  const __m128i c0 = _mm_set1_epi8('0'), c9 = _mm_set1_epi8(9), cnl = _mm_set1_epi8('\n'),
                csp = _mm_set1_epi8(' ');
  while (p < stop) {
    _mm_prefetch(p + PARSE_PF, _MM_HINT_T0);
    if (p >= fast_from && p[0] == 'e' && p[1] == ' ') {
      const __m128i x = _mm_loadu_si128((const __m128i*)(p + 2));
      const unsigned nl = (unsigned)_mm_movemask_epi8(_mm_cmpeq_epi8(x, cnl));
      if (nl) {
        const unsigned j = (unsigned)__builtin_ctz(nl);
        const __m128i t = _mm_sub_epi8(x, c0);
        const unsigned dg = (unsigned)_mm_movemask_epi8(_mm_cmpeq_epi8(_mm_min_epu8(t, c9), t));
        const unsigned sp = (unsigned)_mm_movemask_epi8(_mm_cmpeq_epi8(x, csp));
        const unsigned low = ~dg & ((1u << j) - 1);  // the non-digits before the newline
        if (low && !(low & (low - 1)) && (low & sp)) {  // exactly one, a space
          const unsigned i1 = (unsigned)__builtin_ctz(low);
          const unsigned i2 = j - i1 - 1;
          if (i1 - 1 < 8 && i2 - 1 < 8) {
            E[2 * m] = swar_number(p + 2 + i1, i1);
            E[2 * m + 1] = swar_number(p + 2 + j, i2);
            ++m;
            p += j + 3;
            continue;
          }
        }
      }
    }
    out.m = m;
    p = slow_line(p, end, out);
    m = out.m;
  }
  out.m = m;
  return p;
}

// The same for processors with AVX2 and BMI2, several lines at a time.  A window of 64 bytes
// that starts at the beginning of a line is classified as a whole (digits, newlines, spaces,
// 'e'); if its complete lines all have the exact form "e U V\n" their numbers are converted
// with a byte shuffle and three multiply-adds each.  A window with anything else in it (the
// "p" line, comments, other spacing, numbers of more than 7 digits) gives its first line to
// slow_line.
struct ShuffleTable {
  uint8_t c[49][16];
};
static constexpr ShuffleTable make_shuffle_table() {
  ShuffleTable t{};
  for (int i1 = 1; i1 <= 7; ++i1)
    for (int i2 = 1; i2 <= 7; ++i2) {
      const int row = (i1 - 1) * 7 + (i2 - 1);
      for (int k = 0; k < 16; ++k) t.c[row][k] = 0x80;  // 0x80: a zero byte
      for (int k = 0; k < i1; ++k) t.c[row][8 - i1 + k] = (uint8_t)k;
      for (int k = 0; k < i2; ++k) t.c[row][16 - i2 + k] = (uint8_t)(i1 + 1 + k);
    }
  return t;
}
alignas(64) static constexpr ShuffleTable SHUFFLE = make_shuffle_table();
// REPEAT.c[L]: a 1 bit every L places (so that x * c[L] repeats the lowest L bits of x).
struct RepeatTable {
  uint64_t c[19];
};
static constexpr RepeatTable make_repeat_table() {
  RepeatTable t{};
  for (int L = 1; L <= 18; ++L) {
    uint64_t v = 0;
    for (int b = 0; b < 64; b += L) v |= (uint64_t)1 << b;
    t.c[L] = v;
  }
  return t;
}
static constexpr RepeatTable REPEAT = make_repeat_table();

// The pattern of a window whose lines all have i1 digits, a blank and i2 digits behind "e "
// (L = i1 + i2 + 4 bytes each, K lines): tmpl holds the bytes that must be exactly so ('e', the
// blanks, the newlines), exact says where they are, digit where digits must be, full is all the
// K * L places.
static void make_line_template(unsigned L, unsigned i1, unsigned K, uint8_t* tmpl, uint64_t& exact,
                               uint64_t& digit, uint64_t& full) {
  for (unsigned i = 0; i < 64; ++i) tmpl[i] = 0;
  exact = 0;
  for (unsigned k = 0; k < K; ++k) {
    const unsigned b = k * L;
    tmpl[b] = 'e';
    tmpl[b + 1] = ' ';
    tmpl[b + 2 + i1] = ' ';
    tmpl[b + L - 1] = '\n';
    exact |= ((uint64_t)1 << b) | ((uint64_t)1 << (b + 1)) | ((uint64_t)1 << (b + 2 + i1)) |
             ((uint64_t)1 << (b + L - 1));
  }
  full = K * L >= 64 ? ~(uint64_t)0 : (((uint64_t)1 << (K * L)) - 1);
  digit = full & ~exact;
}

__attribute__((target("avx2,bmi,bmi2,lzcnt,popcnt")))
STAGE static const char* parse_avx2(const char* p, const char* const stop, const char* const end, Parsed& out) {
  uint32_t* const E = out.E;
  size_t m = 0;
  const __m256i vnl = _mm256_set1_epi8('\n'), vsp = _mm256_set1_epi8(' '), ve = _mm256_set1_epi8('e');
  // x is a digit  <=>  x + (127 - '9') > 117 as signed bytes
  const __m256i vadd = _mm256_set1_epi8(127 - '9'), vthr = _mm256_set1_epi8(117);
  const __m128i c0 = _mm_set1_epi8('0');
  const __m128i mul10 = _mm_set1_epi16(0x010A);        // bytes 10, 1
  const __m128i mul100 = _mm_set1_epi32(0x00010064);    // words 100, 1
  const __m128i mul10000 = _mm_set1_epi32(0x00012710);  // words 10000, 1
  unsigned wait = 0, back = 0;  // (see "laid out alike" below)
  // The template: once a window has been found whose lines are all laid out alike, the next
  // windows are first held against that layout as a whole (two compares instead of the
  // classification below); tL is the line length (0: no template), tK the lines per window.
  unsigned tL = 0, tK = 0, tMiss = 0;
  unsigned tmplL = 0, tmplI1 = 0;  // the layout the template was made for
  unsigned seenL = 0, seenI1 = 0;  // the layout of the last window found to be uniform
  uint64_t tExact = 0, tDigit = 0, tFull = 0;
  __m256i tA = _mm256_setzero_si256(), tB = _mm256_setzero_si256();
  __m128i tShuf = _mm_setzero_si128();
  while (p < stop) {
    _mm_prefetch(p + PARSE_PF, _MM_HINT_T0);
    const __m256i a = _mm256_loadu_si256((const __m256i*)p);
    const __m256i b = _mm256_loadu_si256((const __m256i*)(p + 32));
    if (tL) {
      const uint64_t eq = (uint32_t)_mm256_movemask_epi8(_mm256_cmpeq_epi8(a, tA)) |
                          ((uint64_t)(uint32_t)_mm256_movemask_epi8(_mm256_cmpeq_epi8(b, tB)) << 32);
      const uint64_t dg =
          (uint32_t)_mm256_movemask_epi8(_mm256_cmpgt_epi8(_mm256_add_epi8(a, vadd), vthr)) |
          ((uint64_t)(uint32_t)_mm256_movemask_epi8(_mm256_cmpgt_epi8(_mm256_add_epi8(b, vadd), vthr)) << 32);
      if ((((eq & tExact) | (dg & tDigit)) & tFull) == tFull) {
        const char* q = p + 2;
        for (unsigned k = 0; k < tK; ++k, q += tL) {
          __m128i x = _mm_sub_epi8(_mm_loadu_si128((const __m128i*)q), c0);
          x = _mm_shuffle_epi8(x, tShuf);
          x = _mm_maddubs_epi16(x, mul10);
          x = _mm_madd_epi16(x, mul100);
          x = _mm_packus_epi32(x, x);
          x = _mm_madd_epi16(x, mul10000);
          _mm_storel_epi64((__m128i*)(E + 2 * (m + k)), x);
        }
        m += tK;
        p += tK * tL;
        tMiss = 0;
        continue;
      }
      if (++tMiss >= 4) tL = 0;  // the layout has changed: back to looking at every window
    }
    const uint64_t mnl = (uint32_t)_mm256_movemask_epi8(_mm256_cmpeq_epi8(a, vnl)) |
                         ((uint64_t)(uint32_t)_mm256_movemask_epi8(_mm256_cmpeq_epi8(b, vnl)) << 32);
    const unsigned K = (unsigned)_mm_popcnt_u64(mnl);  // complete lines in the window
    if (K - 1 < 10) {
      const uint64_t md =
          (uint32_t)_mm256_movemask_epi8(_mm256_cmpgt_epi8(_mm256_add_epi8(a, vadd), vthr)) |
          ((uint64_t)(uint32_t)_mm256_movemask_epi8(_mm256_cmpgt_epi8(_mm256_add_epi8(b, vadd), vthr)) << 32);
      const uint64_t msp = (uint32_t)_mm256_movemask_epi8(_mm256_cmpeq_epi8(a, vsp)) |
                           ((uint64_t)(uint32_t)_mm256_movemask_epi8(_mm256_cmpeq_epi8(b, vsp)) << 32);
      const uint64_t me = (uint32_t)_mm256_movemask_epi8(_mm256_cmpeq_epi8(a, ve)) |
                          ((uint64_t)(uint32_t)_mm256_movemask_epi8(_mm256_cmpeq_epi8(b, ve)) << 32);
      const unsigned last = 63 - (unsigned)_lzcnt_u64(mnl);   // the last newline
      const uint64_t region = ((uint64_t)2 << last) - 1;       // everything up to it
      const uint64_t ndr = ~md & region;                       // the non-digits
      const uint64_t starts = ((mnl << 1) | 1) & region;       // where the lines begin
      const uint64_t low = ((uint64_t)1 << (4 * K)) - 1;
      // Every line has four non-digits, the last of them the newline; it begins with 'e' and a
      // space; and there are two spaces per line.  Then the third non-digit of every line is a
      // space as well, and everything else is digits.
      if ((unsigned)_mm_popcnt_u64(ndr) == 4 * K &&
          _pext_u64(mnl, ndr) == (0x8888888888888888ULL & low) && (me & region) == starts &&
          ((starts << 1) & ~msp) == 0 && (unsigned)_mm_popcnt_u64(msp & region) == 2 * K) {
        // the third non-digit of every line (between U and V), and the fourth (the newline)
        uint64_t seps = _pdep_u64(0x4444444444444444ULL, ndr);
        uint64_t nls = mnl & region;
        // All lines of the window laid out alike (the same numbers of digits: the rule in files
        // whose names run in order)?  Then one shuffle serves them all and nothing has to be
        // looked up per line.  L: the length of the first line; its pattern of non-digits,
        // repeated every L bits, must be that of the window.  (In files where this is rare the
        // question itself costs more than it saves: after a "no" it is not asked for a while,
        // twice as long after each further "no".)
        if (wait) {
          --wait;
        } else {
          const unsigned L = (unsigned)_tzcnt_u64(mnl) + 1;
          const uint64_t first = ndr & (((uint64_t)1 << L) - 1);
          const unsigned back0 = back;
          back = back < 31 ? 2 * back + 1 : 63;
          wait = back;
          if (L <= 18 && ((first * REPEAT.c[L]) & region) == ndr) {
            const unsigned sep = (unsigned)_tzcnt_u64(seps);
            const unsigned i1 = sep - 2, i2 = L - sep - 2;
            if (i1 - 1 <= 6 && i2 - 1 <= 6) {
              const __m128i shuf = _mm_load_si128((const __m128i*)SHUFFLE.c[(i1 - 1) * 7 + (i2 - 1)]);
              const char* q = p + 2;
              for (unsigned k = 0; k < K; ++k, q += L) {
                __m128i x = _mm_sub_epi8(_mm_loadu_si128((const __m128i*)q), c0);
                x = _mm_shuffle_epi8(x, shuf);
                x = _mm_maddubs_epi16(x, mul10);
                x = _mm_madd_epi16(x, mul100);
                x = _mm_packus_epi32(x, x);
                x = _mm_madd_epi16(x, mul10000);
                _mm_storel_epi64((__m128i*)(E + 2 * (m + k)), x);
              }
              m += K;
              p += last + 1;
              // (a "yes" halves the waiting time; in a file of mixed layouts, where one window
              // in four is uniform by chance, the question stays rare)
              const bool steady = back0 == 0;
              back = back0 >> 1;
              wait = back;
              // The second window in a row with this layout makes it the template.
              if (steady && L == seenL && i1 == seenI1) {
                if (tmplL != L || tmplI1 != i1) {
                  alignas(32) uint8_t tmpl[64];
                  tK = 64 / L;
                  make_line_template(L, i1, tK, tmpl, tExact, tDigit, tFull);
                  tA = _mm256_load_si256((const __m256i*)tmpl);
                  tB = _mm256_load_si256((const __m256i*)(tmpl + 32));
                  tShuf = shuf;
                  tmplL = L;
                  tmplI1 = i1;
                }
                tL = L;
                tMiss = 0;
              }
              seenL = L;
              seenI1 = i1;
              continue;
            }
          }
        }
        unsigned s = 0;
        unsigned k = 0;
        for (; k < K; ++k) {
          const unsigned sep = (unsigned)_tzcnt_u64(seps);
          seps = _blsr_u64(seps);
          const unsigned nlp = (unsigned)_tzcnt_u64(nls);
          nls = _blsr_u64(nls);
          const unsigned i1 = sep - s - 2, i2 = nlp - sep - 1;  // the digits of U and of V
          if (i1 - 1 > 6 || i2 - 1 > 6) break;
          __m128i x = _mm_sub_epi8(_mm_loadu_si128((const __m128i*)(p + s + 2)), c0);
          x = _mm_shuffle_epi8(x, _mm_load_si128((const __m128i*)SHUFFLE.c[(i1 - 1) * 7 + (i2 - 1)]));
          x = _mm_maddubs_epi16(x, mul10);     // 8 numbers of 2 digits
          x = _mm_madd_epi16(x, mul100);       // 4 numbers of 4 digits
          x = _mm_packus_epi32(x, x);
          x = _mm_madd_epi16(x, mul10000);     // U, V
          _mm_storel_epi64((__m128i*)(E + 2 * m), x);
          ++m;
          s = nlp + 1;
        }
        if (k == K) {
          p += last + 1;
          continue;
        }
        p += s;  // this line has a number of more than 7 digits (or none)
      }
    }
    out.m = m;
    p = slow_line(p, end, out);
    m = out.m;
  }
  out.m = m;
  return p;
}

static bool cpu_has_avx2_bmi2() {
  unsigned a, b, c, d;
  if (!__get_cpuid(1, &a, &b, &c, &d)) return false;
  const unsigned need1 = (1u << 27) | (1u << 28) | (1u << 23) | (1u << 19) | (1u << 9);  // OSXSAVE AVX POPCNT SSE4.1 SSSE3
  if ((c & need1) != need1) return false;
  unsigned xlo, xhi;
  __asm__ volatile("xgetbv" : "=a"(xlo), "=d"(xhi) : "c"(0));
  if ((xlo & 6) != 6) return false;  // the system saves the AVX registers
  if (!__get_cpuid_count(7, 0, &a, &b, &c, &d)) return false;
  const unsigned need7 = (1u << 5) | (1u << 3) | (1u << 8);  // AVX2 BMI1 BMI2
  if ((b & need7) != need7) return false;
  if (!__get_cpuid(0x80000001u, &a, &b, &c, &d)) return false;
  return (c & (1u << 5)) != 0;  // LZCNT
}

#ifndef FORCE_PARSER  // tests: 1 = slow_line only, 2 = parse_sse2, 3 = parse_avx2
#define FORCE_PARSER 0
#endif
// Parses the lines that begin before stop (end: the end of the text) into out.E from out.m = 0
// on; returns where the next line begins.  which: 1 slow_line only, 2 parse_sse2, 3 parse_avx2.
static const char* parse_some(int which, const char* begin, const char* p, const char* stop,
                              const char* end, Parsed& out) {
  if (which == 1) {
    while (p < stop) p = slow_line(p, end, out);
    return p;
  }
  return which == 3 ? parse_avx2(p, stop, end, out) : parse_sse2(begin, p, stop, end, out);
}
static int which_parser() {
  if (FORCE_PARSER) return FORCE_PARSER;
  return cpu_has_avx2_bmi2() ? 3 : 2;
}

// ---------------------------------------------------------------------------------------
// Building the lists of a graph whose input has no order (a random graph, shuffled names)
//
// The direct way (count the degrees, then put every edge into the lists of its two ends) touches
// a random record and a random list per endpoint; when records and lists are larger than the
// cache, each of these waits for memory.  Here the work is split so that every pass stays
// inside the cache:
//   1. while the text is parsed, each edge {u, v} becomes two words, (u, v) and (v, u), and a
//      word (x, y) is appended to the bucket of x.  A bucket covers 2^shift consecutive names;
//      a word holds x within its bucket (shift bits) and y (ybits bits).  The buckets take
//      their room chunk by chunk from one pool, so no pass over the edges is needed to learn
//      their sizes;
//   2. bucket by bucket: count the degrees of its vertices, then put the words of each vertex
//      together in the list array (bucket_build).
// Within a bucket the words keep the order of the file, so every list has the same order as with
// the direct way: the two ways build the same arrays, and the matching stages cannot tell them
// apart.
// ---------------------------------------------------------------------------------------
#ifndef BUCKET_SHIFT
#define BUCKET_SHIFT 11  // a bucket covers at most 2048 names: 16 KB of records
#endif
#ifndef BUCKET_CHUNK
#define BUCKET_CHUNK 1008  // words per chunk: 4032 bytes, so that the chunks the buckets write to
                           // do not all lie at the same place within a page (they would fight
                           // for the same few cache lines)
#endif
#ifndef BUCKET_TEXT
#define BUCKET_TEXT 32768  // bytes of text that are parsed before their edges are distributed
#endif
#ifndef BUCKET_FROM
#define BUCKET_FROM ((size_t)8 << 20)  // records plus lists, bytes: below this the direct way is used
#endif
#ifndef FORCE_BUCKET  // tests: 1 = whenever possible, 2 = never
#define FORCE_BUCKET 0
#endif
// Bucketed graphs have fewer than 2^22 nodes (then a word has ten bits or more for x): this
// bounds the number of buckets.
static const unsigned BUCKET_NODE_BITS = 22;
static const size_t BUCKET_MAX =
    ((size_t)1 << (BUCKET_NODE_BITS - (BUCKET_SHIFT < 32 - BUCKET_NODE_BITS ? BUCKET_SHIFT : 32 - BUCKET_NODE_BITS))) + 1;
struct BSlot {
  uint32_t* pos;  // where the next word of the bucket goes
  uint32_t* lim;  // the end of its chunk
};
struct Buckets {
  unsigned shift = 0, ybits = 0;
  size_t NB = 0;
  BSlot* slot = nullptr;      // NB
  uint32_t* cur = nullptr;    // NB: the chunk the bucket writes to
  uint32_t* first = nullptr;  // NB: its first chunk + 1 (0: none)
  uint32_t* next = nullptr;   // per chunk: the next chunk of its bucket + 1 (0: none)
  uint32_t* pool = nullptr;   // chunks of BUCKET_CHUNK words
  size_t nchunks = 0;
  uint32_t n = 0;
};

// Bucket b gets its next chunk.
__attribute__((noinline, cold)) static void bucket_grow(Buckets& B, uint32_t b) {
  const uint32_t id = (uint32_t)B.nchunks++;
  if (B.first[b] == 0)
    B.first[b] = id + 1;
  else
    B.next[B.cur[b]] = id + 1;
  B.cur[b] = id;
  uint32_t* const chunk = B.pool + (size_t)id * BUCKET_CHUNK;
  B.slot[b].pos = chunk;
  B.slot[b].lim = chunk + BUCKET_CHUNK;
}

// The edges E[0 .. k) (pairs of names; those that cannot be in a matching are dropped).
__attribute__((always_inline)) static inline void bucket_scatter_body(Buckets& B, const uint32_t* E, size_t k) {
  const unsigned sh = B.shift, yb = B.ybits;
  const uint32_t xmask = ((uint32_t)1 << sh) - 1, n = B.n;
  BSlot* const slot = B.slot;
  for (size_t i = 0; i < k; ++i) {
    const uint32_t u = E[2 * i], v = E[2 * i + 1];
    if (__builtin_expect(u == v || (uint32_t)(u - 1) >= n || (uint32_t)(v - 1) >= n, 0)) continue;
    const uint32_t bu = u >> sh, bv = v >> sh;
    const uint32_t wu = ((u & xmask) << yb) | v, wv = ((v & xmask) << yb) | u;
    {
      uint32_t* p = slot[bu].pos;
      if (__builtin_expect(p == slot[bu].lim, 0)) {
        bucket_grow(B, bu);
        p = slot[bu].pos;
      }
      *p = wu;
      slot[bu].pos = p + 1;
    }
    {
      uint32_t* p = slot[bv].pos;
      if (__builtin_expect(p == slot[bv].lim, 0)) {
        bucket_grow(B, bv);
        p = slot[bv].pos;
      }
      *p = wv;
      slot[bv].pos = p + 1;
    }
  }
}
// (two copies: with BMI2 the two shifts by a variable count need no fixed register)
[[maybe_unused]] STAGE static void bucket_scatter(Buckets& B, const uint32_t* E, size_t k) {
  bucket_scatter_body(B, E, k);
}
__attribute__((target("bmi2")))
[[maybe_unused]] STAGE static void bucket_scatter_bmi2(Buckets& B, const uint32_t* E, size_t k) {
  bucket_scatter_body(B, E, k);
}

// The number of words in the buckets (twice the number of edges).
static size_t bucket_words(const Buckets& B) {
  size_t total = 0, nonempty = 0;
  for (size_t b = 0; b < B.NB; ++b) {
    if (!B.first[b]) continue;
    ++nonempty;
    total += (size_t)(B.slot[b].pos - (B.pool + (size_t)B.cur[b] * BUCKET_CHUNK));
  }
  return total + (B.nchunks - nonempty) * BUCKET_CHUNK;
}

// R: zero.  Afterwards R[v].deg is the degree of v and its list is adj[R[v-1].end .. R[v].end).
// Returns the number of words (twice the number of edges).
STAGE static size_t bucket_build(const Buckets& B, KRec* R, uint32_t* adj) {
  const unsigned yb = B.ybits;
  const uint32_t ymask = (uint32_t)(((uint64_t)1 << yb) - 1), xmask = ((uint32_t)1 << B.shift) - 1;
  const uint32_t n = B.n;
  uint32_t run = 0;
  for (size_t b = 0; b < B.NB; ++b) {
    const size_t base = b << B.shift;
    KRec* const Rb = R + base;
    const uint32_t last = B.cur[b];
    const uint32_t* const lastpos = B.slot[b].pos;
    for (uint32_t id = B.first[b]; id; id = B.next[id - 1]) {
      const uint32_t* w = B.pool + (size_t)(id - 1) * BUCKET_CHUNK;
      const uint32_t* const we = id - 1 == last ? lastpos : w + BUCKET_CHUNK;
      for (; w < we; ++w) ++Rb[*w >> yb].deg;
    }
    const uint32_t xe = (uint32_t)((base + xmask < n ? base + xmask : n) - base);
    for (uint32_t x = 0; x <= xe; ++x) {
      Rb[x].end = run;  // for now the start of the list
      run += Rb[x].deg;
    }
    for (uint32_t id = B.first[b]; id; id = B.next[id - 1]) {
      const uint32_t* w = B.pool + (size_t)(id - 1) * BUCKET_CHUNK;
      const uint32_t* const we = id - 1 == last ? lastpos : w + BUCKET_CHUNK;
      for (; w < we; ++w) adj[Rb[*w >> yb].end++] = *w & ymask;
    }
  }
  R[n + 1].end = run;
  return run;
}

// Is the input in an order in which the direct way stays inside the cache?  Sixteen pieces of
// the text are parsed (tmp: room for their edges), and for each the endpoints are run through a
// table of the 64 pages of 512 names that were touched last: a hit is an endpoint whose page is
// in the table.  Natural orders (grids, chains, lists sorted by node) hit nearly always, shuffled
// names and random graphs with more than a few ten thousand nodes nearly never.
#ifndef LOCAL_SPAN
#define LOCAL_SPAN 1024  // bytes of text per piece
#endif
// ---------------------------------------------------------------------------------------
// Dense graphs: the adjacency matrix as the way to the lists
//
// For a graph with few nodes and many edges (N * N <= DENSE_RATIO * M: a sixth of all pairs
// of nodes, or more, are edges) the edges are not kept.  While the text is parsed, chunk by chunk, each edge (u, v) sets one bit, v in row u,
// of a bit matrix that fits into the cache; then the matrix is made symmetric by blocks of 64
// by 64 bits (each block is transposed in registers and joined to its mirror block: a few
// operations per 64 bits instead of a second bit per edge at a far place); then the lists are
// read off the rows, front to back.  That takes the place of the edge array, of the pass that
// counts the degrees and of the pass that puts each edge into two lists at two cursors.  The
// lists come out sorted and without repeated edges.
// The matrix has W words per row and 64 W rows (the nodes 0 .. N and padding); row v is the
// W words from B[v * W]; bit x of it is the edge {v, x}.
// ---------------------------------------------------------------------------------------
#ifndef DENSE
#define DENSE 1  // tests: 0 = never, 2 = whenever the matrix is not larger than DENSE_MAX_BYTES
#endif
// (Measured on random graphs of 0.5 and 1 million edges: the matrix wins 11 to 17 % of the
// run at N * N = 4 M, 2 to 6 % at 6 M, nothing at 8 M, and loses 20 % at 16 M, where making it
// symmetric and reading the rows, both N * N / 64 words of work, weigh more than the passes
// over the edges that they replace.  Below some ten thousand edges there is nothing to win.)
#ifndef DENSE_RATIO
#define DENSE_RATIO 6
#endif
#ifndef DENSE_MIN_M
#define DENSE_MIN_M 32768
#endif
#ifndef DENSE_MAX_BYTES
#define DENSE_MAX_BYTES ((size_t)8 << 20)
#endif
// The edges E[0 .. k) into the matrix, one bit each; loops and names outside 1..n are dropped.
// In an input sorted by first node the bit falls into the same word for many edges in a row:
// the bits are collected in a register and put into the matrix when the word changes.
[[maybe_unused]] STAGE static void dense_set(uint64_t* B, size_t W, const uint32_t* E, size_t k, uint32_t n) {
  size_t cur = 0;    // (word 0 belongs to row 0, which is not used)
  uint64_t acc = 0;
  for (size_t i = 0; i < k; ++i) {
    const uint32_t u = E[2 * i], v = E[2 * i + 1];
    if (u == v || (uint32_t)(u - 1) >= n || (uint32_t)(v - 1) >= n) continue;
    const size_t w = (size_t)u * W + (v >> 6);
    if (w != cur) {
      B[cur] |= acc;
      cur = w;
      acc = 0;
    }
    acc |= (uint64_t)1 << (v & 63);
  }
  B[cur] |= acc;
}
// a[r] bit c  <->  a[c] bit r, for a block of 64 rows (after H. Warren, "Hacker's Delight",
// 7-3, with the bits counted from the lowest one).
static inline void transpose64(uint64_t* a) {
  uint64_t m = 0x00000000FFFFFFFFULL;
  for (unsigned j = 32; j != 0; j >>= 1, m ^= m << j) {
    for (unsigned k = 0; k < 64; k = (k + j + 1) & ~j) {
      const uint64_t t = ((a[k] >> j) ^ a[k + j]) & m;
      a[k] ^= t << j;
      a[k + j] ^= t;
    }
  }
}
// B becomes B or its transpose.
[[maybe_unused]] STAGE static void dense_symmetric(uint64_t* B, size_t W) {
  uint64_t a[64], c[64], ta[64], tc[64];
  for (size_t I = 0; I < W; ++I) {
    for (size_t J = I; J < W; ++J) {
      uint64_t* const pa = B + I * 64 * W + J;  // rows 64 I .., columns 64 J ..
      uint64_t* const pc = B + J * 64 * W + I;  // its mirror
      uint64_t any = 0;
      for (unsigned r = 0; r < 64; ++r) {
        ta[r] = a[r] = pa[r * W];
        tc[r] = c[r] = pc[r * W];
        any |= a[r] | c[r];
      }
      if (!any) continue;
      transpose64(ta);
      transpose64(tc);
      for (unsigned r = 0; r < 64; ++r) {
        pa[r * W] = a[r] | tc[r];
        pc[r * W] = c[r] | ta[r];
      }
    }
  }
}
// The number of list entries: twice the number of different edges.
static size_t dense_count(const uint64_t* B, size_t W) {
  size_t bits = 0;
  for (size_t i = 0, e = 64 * W * W; i < e; ++i) bits += (size_t)__builtin_popcountll(B[i]);
  return bits;
}
// The lists and the records from the matrix.
STAGE static void dense_build(const uint64_t* B, size_t W, uint32_t n, KRec* R, uint32_t* adj) {
  uint32_t p = 0;
  for (uint32_t v = 1; v <= n; ++v) {
    const uint64_t* row = B + (size_t)v * W;
    const uint32_t p0 = p;
    for (size_t j = 0; j < W; ++j) {
      uint64_t x = row[j];
      const uint32_t base = (uint32_t)(j << 6);
      while (x) {
        adj[p++] = base + (uint32_t)__builtin_ctzll(x);
        x &= x - 1;
      }
    }
    R[v].deg = p - p0;
    R[v].end = p;
  }
  R[n + 1].end = p;
}

[[maybe_unused]] static bool input_is_local(int which, const char* buf, size_t size, uint32_t* tmp) {
  const char* const end = buf + size;
  size_t hits = 0, total = 0;
  for (int k = 0; k < 16; ++k) {
    const char* p = buf + (size / 16) * (size_t)k;
    if (k) {
      while (p < end && *p != '\n') ++p;
      if (p < end) ++p;
    }
    Parsed s;
    s.E = tmp;
    parse_some(which, buf, p, p + LOCAL_SPAN < end ? p + LOCAL_SPAN : end, end, s);
    uint32_t table[64];
    for (int i = 0; i < 64; ++i) table[i] = 0xFFFFFFFFu;
    for (size_t i = 0; i < 2 * s.m; ++i) {
      const uint32_t pg = tmp[i] >> 9, sl = pg & 63;
      hits += table[sl] == pg;
      table[sl] = pg;
    }
    total += 2 * s.m;
  }
  return hits * 2 >= total;
}

// ---------------------------------------------------------------------------------------
// Output
// ---------------------------------------------------------------------------------------
// The 8 decimal digits of x < 10^8, first digit in the lowest byte (after P. Khuong).
static inline uint64_t digits8(uint32_t x) {
  const uint64_t hi = x / 10000, lo = x % 10000;
  const uint64_t merged = hi | (lo << 32);
  const uint64_t top = ((merged * 10486ULL) >> 20) & ((0x7FULL << 32) | 0x7FULL);
  const uint64_t bot = merged - 100ULL * top;
  const uint64_t hundreds = (bot << 16) + top;
  uint64_t tens = (hundreds * 103ULL) >> 10;
  tens &= (0xFULL << 48) | (0xFULL << 32) | (0xFULL << 16) | 0xFULL;
  tens += (hundreds - 10ULL * tens) << 8;
  return tens;
}
// Writes x in decimal; may write up to 8 bytes more than it returns.
__attribute__((always_inline)) static inline char* put_u32(char* p, uint32_t x) {
  if (x >= 100000000u) {
    const uint32_t hi = x / 100000000u;  // 1..42
    x %= 100000000u;
    if (hi >= 10) *p++ = (char)('0' + hi / 10);
    *p++ = (char)('0' + hi % 10);
    const uint64_t d = digits8(x) + 0x3030303030303030ULL;
    __builtin_memcpy(p, &d, 8);
    return p + 8;
  }
  const uint64_t d = digits8(x);
  // leading zero digits, at most 7 (so that 0 is written as "0")
  const unsigned zeros = (unsigned)__builtin_ctzll(d | 0x0100000000000000ULL) >> 3;
  const uint64_t a = (d + 0x3030303030303030ULL) >> (8 * zeros);
  __builtin_memcpy(p, &a, 8);
  return p + 8 - zeros;
}

// Long answers are written with a table of the 10,000 groups of four digits (tab[i]: the
// digits of i as characters, first digit in the lowest byte), for names below 10^7: a name
// then has at most seven digits, so that it fits into eight bytes together with the blank or
// newline behind it, and a number is one store.
//
// put_sep7: x < 10^7 and the separator sep behind it; writes 8 bytes, returns the new end.
__attribute__((always_inline)) static inline char* put_sep7(char* p, uint32_t x, uint64_t sep, const uint32_t* tab) {
  const uint32_t hi = x / 10000, lo = x - hi * 10000;
  const uint64_t d = tab[hi] | ((uint64_t)tab[lo] << 32);  // eight characters, leading zeros
  // eight times the number of leading zeros (at most 56, so that 0 is written as "0"; at
  // least 8, because x < 10^7)
  const unsigned zb = (unsigned)__builtin_ctzll((d ^ 0x3030303030303030ULL) | 0x0100000000000000ULL) & ~7u;
  const unsigned lb = 64 - zb;
  const uint64_t a = (d >> zb) | (sep << lb);
  __builtin_memcpy(p, &a, 8);
  return p + (lb >> 3) + 1;
}
static void fill_digit_table(uint32_t* tab) {
  uint32_t i = 0;
  for (uint32_t a = 0; a < 10; ++a)
    for (uint32_t b = 0; b < 10; ++b)
      for (uint32_t c = 0; c < 10; ++c)
        for (uint32_t d = 0; d < 10; ++d) tab[i++] = 0x30303030u + (a | (b << 8) | (c << 16) | (d << 24));
}
#ifndef TABLE_FROM
#define TABLE_FROM 4096  // pairs from which the digit table pays for its making
#endif

static char g_out[1 << 18];
static uint32_t g_tab[10000];

static void write_all(long fd, const char* p, size_t n) {
  while (n) {
    long w = sys3(SYS_write, fd, (long)p, (long)n);
    if (w == -4) continue;
    if (w <= 0) die("cannot write the output");
    p += w;
    n -= (size_t)w;
  }
}

// The matched pairs (v, w) with v < w, in the order of v: pairs[2 i], pairs[2 i + 1]; returns
// how many.  The mate of v is M[v], or, if R is not null, what ks_init left in R[v].deg.
// Without a branch per vertex: each candidate pair is written and the end moves on if it
// counts.  (Up to eight numbers are written behind the last pair.)
static size_t collect_pairs(const uint32_t* M, const KRec* R, uint32_t from, uint32_t n, uint32_t* pairs, size_t k) {
  if (R) {
    for (uint32_t v = from; v <= n; ++v) {
      const uint32_t d = R[v].deg;
      const uint32_t w = (d & ~KS_MATCHED) & (0u - (d >> 31));  // the mate, or 0
      pairs[2 * k] = v;
      pairs[2 * k + 1] = w;
      k += w > v;
    }
  } else {
    for (uint32_t v = from; v <= n; ++v) {
      const uint32_t w = M[v];
      pairs[2 * k] = v;
      pairs[2 * k + 1] = w;
      k += w > v;
    }
  }
  return k;
}
// The same, eight vertices at a time: their candidate pairs as eight 64-bit elements in two
// registers, each register pressed together by a table of the 16 ways to choose among four.
struct PairPerm {
  uint32_t idx[16][8];
};
static constexpr PairPerm make_pair_perm() {
  PairPerm t{};
  for (unsigned m = 0; m < 16; ++m) {
    unsigned j = 0;
    for (unsigned i = 0; i < 4; ++i)
      if (m >> i & 1) {
        t.idx[m][j++] = 2 * i;
        t.idx[m][j++] = 2 * i + 1;
      }
    for (; j < 8; ++j) t.idx[m][j] = 0;
  }
  return t;
}
alignas(64) static constexpr PairPerm PAIR_PERM = make_pair_perm();
__attribute__((target("avx2,bmi,bmi2,lzcnt,popcnt")))
static size_t collect_pairs_avx2(const uint32_t* M, const KRec* R, uint32_t n, uint32_t* pairs) {
  const __m256i iota = _mm256_setr_epi32(0, 1, 2, 3, 4, 5, 6, 7), low31 = _mm256_set1_epi32(0x7FFFFFFF);
  size_t k = 0;
  uint32_t v = 1;
  for (; (uint64_t)v + 7 <= n; v += 8) {
    __m256i w;
    if (R) {
      // the second halves of eight records: the degrees, with the mate where the top bit is set
      const __m256 a = _mm256_loadu_ps((const float*)&R[v]), b = _mm256_loadu_ps((const float*)&R[v + 4]);
      const __m256i d = _mm256_permute4x64_epi64(_mm256_castps_si256(_mm256_shuffle_ps(a, b, 0xDD)), 0xD8);
      w = _mm256_and_si256(_mm256_and_si256(d, _mm256_srai_epi32(d, 31)), low31);
    } else {
      w = _mm256_loadu_si256((const __m256i*)(M + v));
    }
    const __m256i vv = _mm256_add_epi32(_mm256_set1_epi32((int)v), iota);
    const unsigned mask = (unsigned)_mm256_movemask_ps(_mm256_castsi256_ps(_mm256_cmpgt_epi32(w, vv)));
    const __m256i lo = _mm256_unpacklo_epi32(vv, w), hi = _mm256_unpackhi_epi32(vv, w);
    const __m256i p0 = _mm256_permute2x128_si256(lo, hi, 0x20), p1 = _mm256_permute2x128_si256(lo, hi, 0x31);
    _mm256_storeu_si256((__m256i*)(pairs + 2 * k),
                        _mm256_permutevar8x32_epi32(p0, _mm256_load_si256((const __m256i*)PAIR_PERM.idx[mask & 15])));
    k += (size_t)__builtin_popcount(mask & 15);
    _mm256_storeu_si256((__m256i*)(pairs + 2 * k),
                        _mm256_permutevar8x32_epi32(p1, _mm256_load_si256((const __m256i*)PAIR_PERM.idx[mask >> 4])));
    k += (size_t)__builtin_popcount(mask >> 4);
  }
  return collect_pairs(M, R, v, n, pairs, k);
}

// M: the matching; or, if R is not null, the mates are in R[].deg as ks_init leaves them.
// pairs: room for the matched pairs and eight numbers more.  avx2: the processor has it.
// orig: the names of the vertices when
// they were renumbered, else null.  spare, spareBytes: memory that is mapped and no longer
// needed (what is left of the edge array); the text is put together there if it fits, which
// saves faulting in a buffer.
STAGE static void write_output(const char* path, const uint32_t* M, const KRec* R, uint32_t n, uint32_t* pairs,
                               bool avx2, const uint32_t* orig, char* spare, size_t spareBytes) {
  long fd = sys3(SYS_open, (long)path, O_WRONLY_ | O_CREAT_ | O_TRUNC_, 0644);
  if (fd < 0) die("cannot open the output");
  const size_t k = avx2 ? collect_pairs_avx2(M, R, n, pairs) : collect_pairs(M, R, 1, n, pairs, 0);
  // The buffer.  A pair takes two numbers of at most as many digits as the largest name, a
  // blank and a newline.
  unsigned digits = 10;
  if (!orig) {
    digits = 1;
    for (uint32_t x = n; x >= 10; x /= 10) ++digits;
  }
  const size_t need = 64 + k * (2 * (size_t)digits + 2);
  char* buf = g_out;
  size_t cap = sizeof g_out;
  if (need + 64 <= spareBytes && need <= ((size_t)1 << 20)) {  // all of it, in one piece
    buf = spare;
    cap = spareBytes;
  } else if (spareBytes >= sizeof g_out) {
    buf = spare;
  } else {
    populate(g_out, need < sizeof g_out ? need : sizeof g_out);
  }
  // The digit table, for long answers: in spare memory behind the buffer if there is room
  // (it is mapped already), else in memory of its own.
  uint32_t* tab = nullptr;
  if (k >= TABLE_FROM && !orig && n < 10000000u) {
    const size_t tabBytes = 10000 * sizeof(uint32_t);
    if (buf == spare && spareBytes >= cap + tabBytes && cap == sizeof g_out) {
      tab = (uint32_t*)(spare + cap);
    } else if (buf == spare && spareBytes >= need + 64 + tabBytes && cap != sizeof g_out) {
      tab = (uint32_t*)(spare + ((need + 64 + 63) & ~(size_t)63));
      cap = need + 64;
    } else {
      tab = g_tab;
    }
    fill_digit_table(tab);
  }
  char* const lim = buf + cap - 64;
  char* p = buf;
  __builtin_memcpy(p, "matching ", 9);
  p += 9;
  p = put_u32(p, (uint32_t)k);  // k <= n / 2 < 2^31
  *p++ = '\n';
  if (tab) {
    // The pairs are in the order of their first names v, and v < w <= n.  So from the first
    // pair with v >= 10^(digits - 1) on, every name has exactly `digits` digits: the text of
    // a pair has a fixed layout there, and nothing about it has to be found out per pair.
    uint32_t top = 1;
    for (unsigned i = 1; i < digits; ++i) top *= 10;
    size_t i = 0;
    for (; i < k && pairs[2 * i] < top; ++i) {
      if (p > lim) {
        write_all(fd, buf, (size_t)(p - buf));
        p = buf;
      }
      p = put_sep7(p, pairs[2 * i], ' ', tab);
      p = put_sep7(p, pairs[2 * i + 1], '\n', tab);
    }
    const unsigned drop = 64 - 8 * digits;  // the bits of the leading zeros
    const uint64_t blank = (uint64_t)' ' << (8 * digits), newline = (uint64_t)'\n' << (8 * digits);
    const size_t step = digits + 1;
    for (; i < k; ++i) {
      if (p > lim) {
        write_all(fd, buf, (size_t)(p - buf));
        p = buf;
      }
      const uint32_t v = pairs[2 * i], w = pairs[2 * i + 1];
      const uint32_t vh = v / 10000, vl = v - vh * 10000, wh = w / 10000, wl = w - wh * 10000;
      const uint64_t a = ((tab[vh] | ((uint64_t)tab[vl] << 32)) >> drop) | blank;
      const uint64_t b = ((tab[wh] | ((uint64_t)tab[wl] << 32)) >> drop) | newline;
      __builtin_memcpy(p, &a, 8);
      __builtin_memcpy(p + step, &b, 8);
      p += 2 * step;
    }
  } else {
    for (size_t i = 0; i < k; ++i) {
      if (p > lim) {
        write_all(fd, buf, (size_t)(p - buf));
        p = buf;
      }
      const uint32_t v = pairs[2 * i], w = pairs[2 * i + 1];
      p = put_u32(p, orig ? orig[v] : v);
      *p++ = ' ';
      p = put_u32(p, orig ? orig[w] : w);
      *p++ = '\n';
    }
  }
  write_all(fd, buf, (size_t)(p - buf));
  if (sys3(SYS_close, fd, 0, 0) < 0) die("cannot close the output");
}

// ---------------------------------------------------------------------------------------
// Sorting 32-bit keys (only used when the vertices have to be renumbered)
// ---------------------------------------------------------------------------------------
static void radix_sort(uint32_t* a, uint32_t* tmp, size_t n) {
  for (int shift = 0; shift < 32; shift += 8) {
    size_t cnt[257];
    for (int i = 0; i < 257; ++i) cnt[i] = 0;
    for (size_t i = 0; i < n; ++i) ++cnt[((a[i] >> shift) & 255u) + 1];
    for (int i = 0; i < 256; ++i) cnt[i + 1] += cnt[i];
    for (size_t i = 0; i < n; ++i) tmp[cnt[(a[i] >> shift) & 255u]++] = a[i];
    uint32_t* t = a;
    a = tmp;
    tmp = t;
  }
}

// ---------------------------------------------------------------------------------------
// The run
// ---------------------------------------------------------------------------------------
// The statistics line.
struct Line {
  char buf[1024];
  char* p = buf;
  void str(const char* t) {
    while (*t) *p++ = *t++;
  }
  void num(const char* label, uint64_t x) {
    str(label);
    char tmp[24];
    int k = 0;
    do {
      tmp[k++] = (char)('0' + x % 10);
      x /= 10;
    } while (x);
    while (k) *p++ = tmp[--k];
  }
};

// One region for the arrays whose sizes the "p" line tells: R, adj, st, M, V, B and, last, the
// edge array E (its room has to cover what the file could hold, but only the declared number of
// edges is expected to be used).  One region instead of three means fewer 2 MB pages that are
// cleared for a few entries, and 2 MB pages at all for graphs whose arrays are each smaller
// than that but together are not: clearing a 2 MB page costs as much as faulting in some 170
// pages of 4 KB.
// (E, R and adj are walked at the same pace when the input is in a natural order.  They start
// at different offsets within a page, 0, 1280 and 2560: otherwise every load from one would
// look to the processor like it depends on the store to another before it, "4K aliasing", which
// made these loops twice as slow.)
struct Layout {
  size_t offR, offAdj, offSt, offM, offUf, offV, offB, offE;
  size_t dense;  // R, adj, st, M end here: what is used in full
  size_t total;
  // compact layout only:
  size_t used;                  // R, adj, st, M and the expected part of E end here
  size_t hugeTo;                // 2 MB pages from the start up to here (a multiple of 2 MB)
  size_t forestFrom, forestTo;  // 2 MB pages for uf, V and B (multiples of 2 MB; equal: none)
};
// Clearing a 2 MB page costs as much as faulting in some 170 pages of 4 KB (0.7 MB).  A last
// stretch shorter than that is cheaper in small pages, unless the arrays of the search can
// share the 2 MB page: then it is worth it from 0.4 MB on.
#ifndef FILL_BLOCK
#define FILL_BLOCK 2048   // edges per block of the filling pass
#endif
#ifndef FILL_NEAR
#define FILL_NEAR 32768u  // a place within this many list entries of the block's first one is near
#endif
#ifndef FILL_FAR
#define FILL_FAR 2        // of 16 sampled places, this many far ones make the block fetch ahead (0: never)
#endif
#ifndef PAIRS_WIDE
#define PAIRS_WIDE 1        // tests: 0 = the pairs are collected one vertex at a time
#endif
#ifndef EARLY_FETCH
#define EARLY_FETCH 1     // tests: 0 = never, 2 = always
#endif
#ifndef EARLY_SHARE
#define EARLY_SHARE 4     // of five (sampled) vertices, so many must have two to four list entries
#endif
#ifndef EARLY_FROM
#define EARLY_FROM ((size_t)3 << 20)  // records and lists from which the greedy fetches early
#endif
static const size_t TAIL_ALONE = (size_t)700 << 10, TAIL_SHARED = (size_t)400 << 10;

// compact: for graphs that are certainly built the direct way.  The edge array comes right
// behind M, so that everything a run without a search touches is one stretch, and the arrays of
// the search follow.  (If the file has more edge lines than its "p" line declares, the edge
// array runs over them; the plan is given up then, and they are not used.)
static Layout layout_of(size_t n1, size_t edges, size_t ecap, bool compact) {
  Layout L;
  L.offR = 1280;
  const size_t a = (1280 + (n1 + 1) * sizeof(KRec) + 4095) & ~(size_t)4095;
  L.offAdj = a + 2560;
  size_t x = L.offAdj + ((2 * edges * 4 + 64 + 63) & ~(size_t)63);
  L.offSt = x;
  x += (n1 + 63) & ~(size_t)63;
  L.offM = x;
  x += (n1 * 4 + 63) & ~(size_t)63;
  L.dense = x;
  L.used = L.hugeTo = L.forestFrom = L.forestTo = 0;
  const size_t forest = ((n1 * 4 + 63) & ~(size_t)63) + ((n1 * sizeof(VRec) + 63) & ~(size_t)63) +
                        ((n1 * sizeof(BRec) + 63) & ~(size_t)63);
  if (compact) {
    L.offE = (x + 4095) & ~(size_t)4095;
    L.used = L.offE + edges * 8;
    size_t blocks = L.used / HUGE;
    const size_t tail = L.used - blocks * HUGE;
    const bool tailHuge = tail >= (blocks ? TAIL_SHARED : TAIL_ALONE);
    if (tailHuge) ++blocks;
    L.hugeTo = blocks * HUGE;
    x = (L.used + 64 + 63) & ~(size_t)63;
    const bool forestHuge = tailHuge || forest >= TAIL_SHARED;
    if (!tailHuge && forestHuge) x = (x + HUGE - 1) & ~(HUGE - 1);  // 2 MB pages of their own
    L.offUf = x;
    x += (n1 * 4 + 63) & ~(size_t)63;
    L.offV = x;
    x += (n1 * sizeof(VRec) + 63) & ~(size_t)63;
    L.offB = x;
    x += (n1 * sizeof(BRec) + 63) & ~(size_t)63;
    if (forestHuge) {
      L.forestFrom = L.offUf & ~(HUGE - 1);
      if (L.forestFrom < L.hugeTo) L.forestFrom = L.hugeTo;
      L.forestTo = (x + HUGE - 1) & ~(HUGE - 1);
    }
    const size_t eend = L.offE + ecap * 8;
    L.total = (eend > x ? eend : x) + 4096;
    return L;
  }
  L.offUf = x;
  x += (n1 * 4 + 63) & ~(size_t)63;
  L.offV = x;
  x += (n1 * sizeof(VRec) + 63) & ~(size_t)63;
  L.offB = x;
  x += (n1 * sizeof(BRec) + 63) & ~(size_t)63;
  L.offE = (x + 4095) & ~(size_t)4095;
  // (behind E: room for one more chunk per bucket, see Buckets)
  L.total = L.offE + ecap * 8 + (BUCKET_MAX + 8) * BUCKET_CHUNK * 4;
  return L;
}

STAGE static int run(int argc, char** argv) {
  if (argc < 3) {
    err_str("usage: solver INPUT OUTPUT\n");
    return 2;
  }
  const uint64_t t0 = __rdtsc();

  const char* buf = nullptr;
  size_t size = 0;
  if (!load_input(argv[1], buf, size)) die("cannot read the input");
  const uint64_t t1 = __rdtsc();

  // ---- parse: the edges as pairs of names ----
  Parsed in;
  const size_t ecap = size / 4 + 16;  // an edge line has at least four characters
  // If the file begins with its "p" line, the sizes are known now, and everything is laid out
  // in one region ("the plan"): with 2 MB pages if what is expected to be used is that large,
  // else what is certainly used is faulted in at once.  Whether the plan holds (the nodes and
  // edges are as declared) is seen after parsing.
  bool planned = false;
  uint32_t planN = 0;
  size_t planM = 0;
  char* planBase = nullptr;
  Layout PL = Layout();
  {
    Parsed head;
    uint32_t none[2];
    head.E = none;
    // (the "p" line, after comment lines if there are any: the lines before the first edge)
    for (const char* q = buf, *qe = buf + (size < 65536 ? size : 65536); q < qe && *q != 'e' && !head.haveN;)
      q = slow_line(q, buf + size, head);
    const size_t expect = head.M < ecap ? (size_t)head.M : ecap;
    if (head.haveN && head.N < 0x7FFFFFF0ULL && head.N <= 4 * (uint64_t)expect + 65536) {
      planned = true;
      planN = (uint32_t)head.N;
      planM = expect;
      // (the condition under which the bucketed build is considered, see below)
      const bool mayBucket = FORCE_BUCKET != 2 && planN >= 1 && planN < ((uint32_t)1 << BUCKET_NODE_BITS) &&
                             ((size_t)planN + 2) * sizeof(KRec) + 2 * planM * 4 > BUCKET_FROM;
      PL = layout_of((size_t)planN + 1, expect, ecap, !mayBucket && COMPACT_LAYOUT);
      if (PL.used) {
        if (PL.hugeTo || PL.forestTo > PL.forestFrom) {
          planBase = map_aligned(PL.total);
          huge_pages(planBase, planBase + PL.hugeTo);
          huge_pages(planBase + PL.forestFrom, planBase + PL.forestTo);
        } else {
          planBase = (char*)map_anon(PL.total, false);
        }
        if (PL.hugeTo < PL.used) populate(planBase + PL.hugeTo, PL.used - PL.hugeTo);
      } else {
        const bool huge = PL.offE + expect * 8 >= HUGE;
        planBase = (char*)map_anon(PL.total, huge);
        if (!huge) {
          populate(planBase, PL.dense);
          populate(planBase + PL.offE, expect * 8);
        }
      }
      in.E = (uint32_t*)(planBase + PL.offE);
    } else {
      in.E = (uint32_t*)map_anon(ecap * 8, false);
    }
  }
  const int which = which_parser();
  // Bucketed build (see Buckets): for a planned graph whose records and lists are larger than
  // the cache and whose input is in no order.
  bool bucketed = false;
  Buckets BK;
  size_t mlines = 0;
  // Dense build (see dense_set): the matrix lies where the edge array would begin, or, if it
  // does not fit there with the buffer for a chunk of edges behind it, in memory of its own.
  bool dense = false;
  uint64_t* DM = nullptr;
  size_t denseW = 0, denseRoom = 0;
  // Is the input in no order?  (Asked of graphs that do not fit into the cache: the answer
  // decides how the lists are built, and whether the greedy fetches early, see core.h.)
  bool scattered = false;
  const size_t planBytes = planned ? ((size_t)planN + 2) * sizeof(KRec) + 2 * planM * 4 : 0;
#ifndef DUMP_PARSE
  if (planned && DENSE && planN >= 2 && planM >= DENSE_MIN_M &&
      (DENSE == 2 || (uint64_t)planN * planN <= (uint64_t)DENSE_RATIO * planM)) {
    const size_t W = ((size_t)planN + 64) >> 6;  // words per row; 64 W rows
    const size_t mbytes = 64 * W * W * 8;
    if (mbytes <= DENSE_MAX_BYTES) {
      size_t text = BUCKET_TEXT;  // the text of a chunk; its edges: at most text / 4, and 64 for the last line
      if (planM * 8 >= mbytes + 4096 && text > (planM * 8 - mbytes) / 2 - 512) text = (planM * 8 - mbytes) / 2 - 512;
      const size_t tcap = (text / 4 + 64) * 8;
      uint32_t* const E0 = in.E;
      DM = mbytes + tcap <= planM * 8 ? (uint64_t*)E0 : (uint64_t*)map_anon(mbytes + tcap, false);
      uint32_t* tmpE = (uint32_t*)((char*)DM + mbytes);
      in.E = tmpE;
      const char* const end = buf + size;
      for (const char* p = buf; p < end;) {
        in.m = 0;
        p = parse_some(which, buf, p, p + text < end ? p + text : end, end, in);
        mlines += in.m;
        dense_set(DM, W, tmpE, in.m, planN);
      }
      if (in.haveN && in.N == planN) {
        dense_symmetric(DM, W);
        dense = true;
        denseW = W;
        denseRoom = mbytes + tcap;
      } else {  // the "p" line was not the last word on N: start again, the direct way
        in = Parsed();
        in.E = E0;
        mlines = 0;
      }
    }
  }
  if (!dense && planned && planN >= 1 && planBytes > (EARLY_FROM < BUCKET_FROM ? EARLY_FROM : BUCKET_FROM)) {
    const size_t tcap = (BUCKET_TEXT / 4 + 64) * 8;
    uint32_t* tmpE = (uint32_t*)map_anon(tcap, false);
    scattered = !input_is_local(which, buf, size, tmpE);
    if (FORCE_BUCKET != 2 && planN < ((uint32_t)1 << BUCKET_NODE_BITS) && planBytes > BUCKET_FROM &&
        (FORCE_BUCKET == 1 || scattered)) {
      BK.ybits = 32 - (unsigned)__builtin_clz(planN);
      BK.shift = 32 - BK.ybits < BUCKET_SHIFT ? 32 - BK.ybits : BUCKET_SHIFT;
      BK.NB = ((size_t)planN >> BK.shift) + 1;
      BK.n = planN;
      const size_t maxchunks = 2 * ecap / BUCKET_CHUNK + BK.NB + 2;
      const size_t small = BK.NB * (sizeof(BSlot) + 8);
      char* s = (char*)map_anon(small + maxchunks * 4, false);
      populate(s, small);
      BK.slot = (BSlot*)s;
      BK.cur = (uint32_t*)(s + BK.NB * sizeof(BSlot));
      BK.first = BK.cur + BK.NB;
      BK.next = BK.first + BK.NB;
      BK.pool = in.E;
      in.E = tmpE;
      const char* const end = buf + size;
      for (const char* p = buf; p < end;) {
        in.m = 0;
        p = parse_some(which, buf, p, p + BUCKET_TEXT < end ? p + BUCKET_TEXT : end, end, in);
        mlines += in.m;
        if (which == 3)
          bucket_scatter_bmi2(BK, tmpE, in.m);
        else
          bucket_scatter(BK, tmpE, in.m);
      }
      if (in.haveN && in.N == planN) {
        bucketed = true;
      } else {  // the "p" line was not the last word on N: start again, the direct way
        in = Parsed();
        in.E = BK.pool;
      }
    }
  }
#endif
  if (!bucketed && !dense) parse_some(which, buf, buf, buf + size, buf + size, in);
  uint32_t* E = bucketed ? BK.pool : dense ? (uint32_t*)DM : in.E;
  size_t mraw = bucketed || dense ? mlines : in.m;
  uint64_t N64 = in.N;
#ifdef DUMP_PARSE  // tests: write what the parser read, and stop
  {
    long fd = sys3(SYS_open, (long)argv[2], O_WRONLY_ | O_CREAT_ | O_TRUNC_, 0644);
    char line[64];
    char* q = put_u32(line, in.haveN ? (uint32_t)N64 : 0xFFFFFFFFu);
    *q++ = ' ';
    q = put_u32(q, (uint32_t)mraw);
    *q++ = '\n';
    write_all(fd, line, (size_t)(q - line));
    for (size_t i = 0; i < mraw; ++i) {
      q = put_u32(line, E[2 * i]);
      *q++ = ' ';
      q = put_u32(q, E[2 * i + 1]);
      *q++ = '\n';
      write_all(fd, line, (size_t)(q - line));
    }
    sys3(SYS_close, fd, 0, 0);
    return 0;
  }
#endif
  if (!in.haveN) {  // no "p" line: the largest name
    uint32_t mx = 0;
    for (size_t i = 0; i < 2 * mraw; ++i)
      if (E[i] > mx) mx = E[i];
    N64 = mx;
  }
  if (mraw >= ((size_t)1 << 31)) die("too many edges");
  const uint64_t t2 = __rdtsc();

  // ---- vertices: by name, or renumbered when the names are much sparser than the edges ----
  uint32_t n = (uint32_t)N64;
  uint32_t* orig = nullptr;
  if (!bucketed && !dense && N64 > 4 * (uint64_t)mraw + 65536) {
    uint32_t* ids = (uint32_t*)map_anon((2 * mraw + 2) * 4, false);
    uint32_t* tmp = (uint32_t*)map_anon((2 * mraw + 2) * 4, false);
    size_t k = 0, mm = 0;
    for (size_t i = 0; i < mraw; ++i) {
      const uint32_t u = E[2 * i], v = E[2 * i + 1];
      if (u == v || (uint64_t)u - 1 >= N64 || (uint64_t)v - 1 >= N64) continue;
      E[2 * mm] = u;
      E[2 * mm + 1] = v;
      ++mm;
      ids[k++] = u;
      ids[k++] = v;
    }
    mraw = mm;
    radix_sort(ids, tmp, k);
    size_t nn = 0;  // ids[1..nn]: the names in use, ascending
    for (size_t i = 0; i < k; ++i) {
      const uint32_t x = ids[i];
      if (nn == 0 || tmp[nn] != x) tmp[++nn] = x;
    }
    orig = tmp;
    for (size_t i = 0; i < 2 * mraw; ++i) {
      const uint32_t x = E[i];
      size_t lo = 1, hi = nn;
      while (lo < hi) {
        size_t mid = (lo + hi) >> 1;
        if (orig[mid] < x)
          lo = mid + 1;
        else
          hi = mid;
      }
      E[i] = (uint32_t)lo;
    }
    n = (uint32_t)nn;
    N64 = nn;
  }

  // ---- degrees; edges that cannot be in a matching (loops, names outside 1..N) are dropped ----
  const size_t n1 = (size_t)n + 1;
  const size_t rbytes = (n1 + 1) * sizeof(KRec) + 1280;
  const bool asPlanned = planned && n == planN && !orig && (bucketed || dense || mraw <= planM);
  KRec* R;
  if (asPlanned) {
    R = (KRec*)(planBase + PL.offR);
  } else {
    const bool huge = rbytes >= HUGE;
    char* base = (char*)map_anon(rbytes, huge);
    if (!huge) populate(base, rbytes);
    R = (KRec*)(base + 1280);
  }
  size_t m = bucketed ? bucket_words(BK) / 2 : dense ? dense_count(DM, denseW) / 2 : 0;
  if (!bucketed && !dense) {
    for (size_t i = 0; i < mraw; ++i) {
      const uint32_t u = E[2 * i], v = E[2 * i + 1];
      if (u == v || (uint32_t)(u - 1) >= n || (uint32_t)(v - 1) >= n) continue;
      if (m != i) {
        E[2 * m] = u;
        E[2 * m + 1] = v;
      }
      ++m;
      ++R[u].deg;
      ++R[v].deg;
    }
    uint32_t sum = 0;
    for (uint32_t v = 1; v <= n; ++v) {
      R[v].end = sum;  // for now the start of v's list
      sum += R[v].deg;
    }
    R[n + 1].end = sum;
  }
  const uint64_t t3 = __rdtsc();

  // ---- the other arrays ----
  // adj, st and M are used in full, V and B at random places.
  const size_t adjbytes = 2 * m * 4 + 64;
  Core c;
  c.n = n;
  c.R = R;
  uint32_t* adj;
  if (asPlanned) {
    adj = (uint32_t*)(planBase + PL.offAdj);
    if (m > planM) adj = (uint32_t*)map_anon(adjbytes, adjbytes >= HUGE);  // (bucketed or dense, more edges than declared)
    c.st = (u8*)(planBase + PL.offSt);
    c.M = (u32*)(planBase + PL.offM);
    c.uf = (u32*)(planBase + PL.offUf);
    c.V = (VRec*)(planBase + PL.offV);
    c.B = (BRec*)(planBase + PL.offB);
  } else {
    Arena ar;
    ar.reserve(2560);                 // (see Layout)
    ar.reserve(adjbytes);             // adj
    ar.reserve(n1);                   // st
    ar.reserve(n1 * 4);               // M
    ar.reserve(n1 * 4);               // uf
    ar.reserve(n1 * sizeof(VRec));    // V
    ar.reserve(n1 * sizeof(BRec));    // B
    ar.create(HUGE);
    ar.take(2560);
    adj = (uint32_t*)ar.take(adjbytes);
    c.st = (u8*)ar.take(n1);
    c.M = (u32*)ar.take(n1 * 4);
    c.uf = (u32*)ar.take(n1 * 4);
    c.V = (VRec*)ar.take(n1 * sizeof(VRec));
    c.B = (BRec*)ar.take(n1 * sizeof(BRec));
    if (!ar.huge) populate(adj, (size_t)((char*)c.uf - (char*)adj));  // adj, st, M
  }
  // The lists (written front to back, no initial content needed) go where memory is already
  // there: into the edge array, which is free once the adjacency lists are filled and until the
  // answer is written.  A list that is only begun then costs nothing; in a region of its own
  // every one of them would have a 2 MB page cleared for its first entries (0.2 to 0.4 ms each).
  // What does not fit goes into a region with 4 KB pages that come as they are touched.
  // Early fetches in the greedy (see core.h): for a graph that is laid out as planned, out of
  // the cache, in no order, and, as is known when the lists are built, of low degree.
  const bool early = EARLY_FETCH && asPlanned && !dense && (EARLY_FETCH == 2 || (scattered && planBytes > EARLY_FROM));
  u32* cidx = nullptr;
  {
    struct Want {
      u32** where;
      size_t bytes;
    };
    const Want want[10] = {{&cidx, early ? ((n1 >> KS_CS) + 3) * 4 : 0},
                           {&c.ksl[0], n1 * 4}, {&c.q, n1 * 4},      {&c.ksl[4], n1 * 4},
                           {&c.dead, n1 * 4},   {&c.ksl[1], n1 * 4}, {&c.ksl[2], n1 * 4},
                           {&c.ksl[3], n1 * 4}, {&c.P, (n1 + 1) * 4}, {&c.tk, (4 * n1 + 16) * 4}};
    // the part of E that the parser wrote (bucketed: the chunks that were used)
    const size_t room = bucketed ? BK.nchunks * BUCKET_CHUNK * 4 : dense ? denseRoom : mraw * 8;
    size_t used = 0, rest = 0;
    for (const Want& w : want) {
      const size_t b = (w.bytes + 63) & ~(size_t)63;
      if (used + b <= room) {
        *w.where = (u32*)((char*)E + used);
        used += b;
      } else {
        *w.where = nullptr;
        rest += b;
      }
    }
    if (rest) {
      char* s = (char*)map_anon(rest, false);
      for (const Want& w : want) {
        if (*w.where) continue;
        *w.where = (u32*)s;
        s += (w.bytes + 63) & ~(size_t)63;
      }
    }
  }
  // Do the per-vertex records and the lists fit into the second-level cache?  If not, the
  // passes over them fetch ahead.
  c.big = rbytes + adjbytes > (size_t)768 << 10;

  // ---- adjacency lists: R[v].end moves from the start of v's list to its end ----
  if (bucketed) {
    bucket_build(BK, R, adj);
  } else if (dense) {
    dense_build(DM, denseW, n, R, adj);
  } else {
    // An edge is put into the lists of its two ends, at their cursors.  Where the two places
    // are near the ones of the edges before (an input in order), the cache has them; where
    // they are not, they are fetched ahead.  Which it is, is asked block by block from eight
    // of the block's edges: fetching ahead costs a third of this pass where it is not needed,
    // and not doing it up to half where it is.
    const size_t D1 = 24, D2 = 12;  // how far ahead the counters and the targets are fetched
    for (size_t i = 0; i < m;) {
      const size_t i1 = m - i < FILL_BLOCK ? m : i + FILL_BLOCK;
      bool ahead = false;
      if (c.big && FILL_FAR && i1 - i >= 64) {
        const size_t step = (i1 - i) / 8;
        const uint32_t ref = R[E[2 * i]].end + FILL_NEAR;
        unsigned far = 0;
        for (size_t s8 = i; s8 < i + 8 * step; s8 += step) {
          far += (uint32_t)(ref - R[E[2 * s8]].end) > 2 * FILL_NEAR;
          far += (uint32_t)(ref - R[E[2 * s8 + 1]].end) > 2 * FILL_NEAR;
        }
        ahead = far >= FILL_FAR;
      }
      if (ahead) {
        const size_t stop = i1 + D1 <= m ? i1 : (m > D1 ? m - D1 : 0);
        for (; i < stop; ++i) {
          PREFETCH(&R[E[2 * (i + D1)]]);
          PREFETCH(&R[E[2 * (i + D1) + 1]]);
          __builtin_prefetch(adj + R[E[2 * (i + D2)]].end, 1);
          __builtin_prefetch(adj + R[E[2 * (i + D2) + 1]].end, 1);
          const uint32_t u = E[2 * i], v = E[2 * i + 1];
          adj[R[u].end++] = v;
          adj[R[v].end++] = u;
        }
      }
      for (; i < i1; ++i) {
        const uint32_t u = E[2 * i], v = E[2 * i + 1];
        adj[R[u].end++] = v;
        adj[R[v].end++] = u;
      }
    }
  }
  // The early fetches ask for the lists of all neighbours of a vertex with a short list; that
  // pays where most of those lists are then read (chains, triangle strips, grids: the picks
  // walk along them) and not where they are not (random graphs: under the launcher 1 to 5 %
  // slower with them).  The first kind is told by its degrees: EARLY_SHARE fifths or more of
  // the vertices have two to four list entries.  (Asked of 1024 vertices spread over all:
  // counting them all in the passes that make the records cost 0.3 ms per million.)
  uint32_t low = 0, lowOf = 0;
  if (early) {
    lowOf = n < 1024 ? n : 1024;
    for (uint32_t i = 0; i < lowOf; ++i) {
      const uint32_t v = 1 + (uint32_t)((uint64_t)i * n / lowOf);
      low += (uint32_t)(R[v].end - R[v - 1].end - 2) <= 2;
    }
  }
  if (early && (EARLY_FETCH == 2 || low * 5 >= lowOf * EARLY_SHARE)) {
    // where the list of every (1 << KS_CS)-th vertex starts (see ks_fetch_list)
    const u32 blocks = (n >> KS_CS) + 1;
    cidx[0] = 0;
    for (u32 i = 1; i <= blocks; ++i) {
      const u64 v = (u64)i << KS_CS;
      cidx[i] = R[(v <= n ? v : (u64)n + 1) - 1].end;
    }
    c.cidx = cidx;
  }
  c.adj = adj;
  const uint64_t t4 = __rdtsc();

  // ---- the matching ----
  ks_init(c);
  const uint64_t t5 = __rdtsc();
  forest_run(c);
  const uint64_t t6 = __rdtsc();

  {
    // E has room for the pairs (each one is an edge, and there are at most n / 2 of them);
    // what its written part holds beyond them is free for the text.
    const size_t kmax = (size_t)n / 2 < m ? (size_t)n / 2 : m;
    const size_t pairBytes = (2 * kmax + 8) * 4;
    const size_t have = bucketed ? BK.nchunks * BUCKET_CHUNK * 4 : dense ? denseRoom : mraw * 8;
    const size_t spareFrom = (pairBytes + 63) & ~(size_t)63;
    write_output(argv[2], c.M, c.matesInR ? R : nullptr, n, E, which == 3 && PAIRS_WIDE, orig, (char*)E + spareFrom,
                 have > spareFrom ? have - spareFrom : 0);
  }
  const uint64_t t7 = __rdtsc();

  {
    Line l;
    l.num("n ", n);
    l.num(" m ", m);
    l.num(" rule1 ", c.nRule1);
    l.num(" kernel ", c.nKernel);
    l.num(" k2 ", c.kdeg[2]);
    l.num(" k3 ", c.kdeg[3]);
    l.num(" k4 ", c.kdeg[4]);
    l.num(" greedy ", c.nGreedy);
    l.num(" stranded ", c.nStranded);
    l.num(" rescued ", c.nRescued);
    l.num(" looks ", c.nRescueLooks);
    l.num(" roots ", c.nRoots);
    l.num(" aug ", c.nAug);
    l.num(" blossoms ", c.nBlossom);
    l.num(" scans ", c.nScan);
    l.num(" killed ", c.nKilled);
    l.num(" grafts ", c.nGraft);
    l.num(" rounds ", c.nRounds);
    l.num(" plan ", asPlanned);  // 1: the arrays were laid out from the "p" line
    l.num(" rescans ", c.nRescan);
    l.num(" bucketed ", bucketed);
    l.num(" dense ", dense);
    l.num(" early ", c.cidx != nullptr);
    l.num(" deg24 ", low);
    l.num(" | kticks: map ", (t1 - t0) / 1000);
    l.num(" parse ", (t2 - t1) / 1000);
    l.num(" count ", (t3 - t2) / 1000);
    l.num(" fill ", (t4 - t3) / 1000);
    l.num(" greedy ", (t5 - t4) / 1000);
    l.num(" forest ", (t6 - t5) / 1000);
    l.num(" write ", (t7 - t6) / 1000);
    l.num(" total ", (t7 - t0) / 1000);
    l.str("\n");
    sys3(SYS_write, 2, (long)l.buf, (long)(l.p - l.buf));
  }
  return 0;
}

#ifdef NOLIBC
// A static executable cannot honour LD_PRELOAD; its dynamically linked twin can.
static void hand_over_if_preload(char** argv, char** envp) {
  bool want = false;
  for (char** e = envp; *e; ++e) {
    const char* s = *e;
    static const char key[] = "LD_PRELOAD=";
    size_t i = 0;
    while (key[i] && s[i] == key[i]) ++i;
    if (!key[i] && s[i]) want = true;
  }
  if (!want) return;
  static char path[4200];
  long len = sys3(SYS_readlink, (long)"/proc/self/exe", (long)path, 4096);
  if (len <= 0 || len >= 4096) {
    len = 0;
    for (const char* s = argv[0]; *s && len < 4095; ++s) path[len++] = *s;
  }
  path[len] = 0;
  static const char suffix[] = "-dynamic";
  for (size_t i = 0; i < sizeof suffix; ++i) path[len + (long)i] = suffix[i];
  sys3(SYS_execve, (long)path, (long)argv, (long)envp);  // returns only if it failed
}

extern "C" [[noreturn]] void start_c(long* sp) {
  const int argc = (int)sp[0];
  char** argv = (char**)(sp + 1);
  char** envp = argv + argc + 1;
  hand_over_if_preload(argv, envp);
  sys_exit(run(argc, argv));
}
__asm__(".text\n.globl _start\n.type _start,@function\n_start:\n"
        "  xor %ebp, %ebp\n"
        "  mov %rsp, %rdi\n"
        "  and $-16, %rsp\n"
        "  call start_c\n"
        "  hlt\n");
#else
int main(int argc, char** argv) { return run(argc, argv); }
#endif
