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
STAGE static void parse_sse2(const char* buf, size_t size, Parsed& out) {
  const char* p = buf;
  const char* const end = buf + size;
  const char* const fast_from = buf + 8;
  uint32_t* const E = out.E;
  size_t m = 0;
  const __m128i c0 = _mm_set1_epi8('0'), c9 = _mm_set1_epi8(9), cnl = _mm_set1_epi8('\n'),
                csp = _mm_set1_epi8(' ');
  while (p < end) {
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

__attribute__((target("avx2,bmi,bmi2,lzcnt,popcnt")))
STAGE static void parse_avx2(const char* buf, size_t size, Parsed& out) {
  const char* p = buf;
  const char* const end = buf + size;
  uint32_t* const E = out.E;
  size_t m = 0;
  const __m256i vnl = _mm256_set1_epi8('\n'), vsp = _mm256_set1_epi8(' '), ve = _mm256_set1_epi8('e');
  // x is a digit  <=>  x + (127 - '9') > 117 as signed bytes
  const __m256i vadd = _mm256_set1_epi8(127 - '9'), vthr = _mm256_set1_epi8(117);
  const __m128i c0 = _mm_set1_epi8('0');
  const __m128i mul10 = _mm_set1_epi16(0x010A);        // bytes 10, 1
  const __m128i mul100 = _mm_set1_epi32(0x00010064);    // words 100, 1
  const __m128i mul10000 = _mm_set1_epi32(0x00012710);  // words 10000, 1
  while (p < end) {
    _mm_prefetch(p + PARSE_PF, _MM_HINT_T0);
    const __m256i a = _mm256_loadu_si256((const __m256i*)p);
    const __m256i b = _mm256_loadu_si256((const __m256i*)(p + 32));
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
static void parse(const char* buf, size_t size, Parsed& out) {
  if (FORCE_PARSER == 1) {
    const char* p = buf;
    while (p < buf + size) p = slow_line(p, buf + size, out);
  } else if (FORCE_PARSER == 3 || (FORCE_PARSER == 0 && cpu_has_avx2_bmi2())) {
    parse_avx2(buf, size, out);
  } else {
    parse_sse2(buf, size, out);
  }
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

static char g_out[1 << 18];

static void write_all(long fd, const char* p, size_t n) {
  while (n) {
    long w = sys3(SYS_write, fd, (long)p, (long)n);
    if (w == -4) continue;
    if (w <= 0) die("cannot write the output");
    p += w;
    n -= (size_t)w;
  }
}

// M: the matching.  pairs: room for the matched pairs (n + 2 numbers).  orig: the names of the
// vertices when they were renumbered, else null.
STAGE static void write_output(const char* path, const uint32_t* M, uint32_t n, uint32_t* pairs,
                         const uint32_t* orig) {
  long fd = sys3(SYS_open, (long)path, O_WRONLY_ | O_CREAT_ | O_TRUNC_, 0644);
  if (fd < 0) die("cannot open the output");
  // The pairs (v, mate) with v < mate, without a branch per vertex.
  size_t k = 0;
  for (uint32_t v = 1; v <= n; ++v) {
    const uint32_t w = M[v];
    pairs[2 * k] = v;
    pairs[2 * k + 1] = w;
    k += w > v;
  }
  // (a pair takes at most 22 bytes; the buffer is faulted in as far as it will be used)
  {
    const size_t need = 32 + k * 22;
    populate(g_out, need < sizeof g_out ? need : sizeof g_out);
  }
  char* const lim = g_out + sizeof g_out - 64;
  char* p = g_out;
  __builtin_memcpy(p, "matching ", 9);
  p += 9;
  p = put_u32(p, (uint32_t)k);  // k <= n / 2 < 2^31
  *p++ = '\n';
  for (size_t i = 0; i < k; ++i) {
    if (p > lim) {
      write_all(fd, g_out, (size_t)(p - g_out));
      p = g_out;
    }
    const uint32_t v = pairs[2 * i], w = pairs[2 * i + 1];
    p = put_u32(p, orig ? orig[v] : v);
    *p++ = ' ';
    p = put_u32(p, orig ? orig[w] : w);
    *p++ = '\n';
  }
  write_all(fd, g_out, (size_t)(p - g_out));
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
};
static Layout layout_of(size_t n1, size_t edges, size_t ecap) {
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
  L.offUf = x;
  x += (n1 * 4 + 63) & ~(size_t)63;
  L.offV = x;
  x += (n1 * sizeof(VRec) + 63) & ~(size_t)63;
  L.offB = x;
  x += (n1 * sizeof(BRec) + 63) & ~(size_t)63;
  L.offE = (x + 4095) & ~(size_t)4095;
  L.total = L.offE + ecap * 8;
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
      PL = layout_of((size_t)planN + 1, expect, ecap);
      const bool huge = PL.offE + expect * 8 >= HUGE;
      planBase = (char*)map_anon(PL.total, huge);
      if (!huge) {
        populate(planBase, PL.dense);
        populate(planBase + PL.offE, expect * 8);
      }
      in.E = (uint32_t*)(planBase + PL.offE);
    } else {
      in.E = (uint32_t*)map_anon(ecap * 8, false);
    }
  }
  parse(buf, size, in);
  uint32_t* E = in.E;
  size_t mraw = in.m;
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
  if (N64 > 4 * (uint64_t)mraw + 65536) {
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
  const bool asPlanned = planned && n == planN && !orig && mraw <= planM;
  KRec* R;
  if (asPlanned) {
    R = (KRec*)(planBase + PL.offR);
  } else {
    const bool huge = rbytes >= HUGE;
    char* base = (char*)map_anon(rbytes, huge);
    if (!huge) populate(base, rbytes);
    R = (KRec*)(base + 1280);
  }
  size_t m = 0;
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
  {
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
  {
    struct Want {
      u32** where;
      size_t bytes;
    };
    const Want want[9] = {{&c.ksl[0], n1 * 4}, {&c.q, n1 * 4},      {&c.ksl[4], n1 * 4},
                          {&c.dead, n1 * 4},   {&c.ksl[1], n1 * 4}, {&c.ksl[2], n1 * 4},
                          {&c.ksl[3], n1 * 4}, {&c.P, (n1 + 1) * 4}, {&c.tk, (4 * n1 + 16) * 4}};
    const size_t room = mraw * 8;  // the part of E that the parser wrote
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
  {
    size_t i = 0;
    if (c.big) {
      const size_t D1 = 24, D2 = 12;  // how far ahead the counters and the targets are fetched
      if (m > D1) {
        for (; i < m - D1; ++i) {
          PREFETCH(&R[E[2 * (i + D1)]]);
          PREFETCH(&R[E[2 * (i + D1) + 1]]);
          __builtin_prefetch(adj + R[E[2 * (i + D2)]].end, 1);
          __builtin_prefetch(adj + R[E[2 * (i + D2) + 1]].end, 1);
          const uint32_t u = E[2 * i], v = E[2 * i + 1];
          adj[R[u].end++] = v;
          adj[R[v].end++] = u;
        }
      }
    }
    for (; i < m; ++i) {
      const uint32_t u = E[2 * i], v = E[2 * i + 1];
      adj[R[u].end++] = v;
      adj[R[v].end++] = u;
    }
  }
  c.adj = adj;
  const uint64_t t4 = __rdtsc();

  // ---- the matching ----
  ks_init(c);
  const uint64_t t5 = __rdtsc();
  forest_run(c);
  const uint64_t t6 = __rdtsc();

  write_output(argv[2], c.M, n, E, orig);  // E has room for the pairs: each one is an edge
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
