// Small helpers shared by the test programs.

#ifndef MCM_TESTS_TEST_UTIL_HPP
#define MCM_TESTS_TEST_UTIL_HPP

#include <algorithm>
#include <cstdint>
#include <utility>
#include <vector>

namespace mcmtest {

struct Rng {
  uint64_t s;
  explicit Rng(uint64_t seed) : s(seed * 0x9E3779B97F4A7C15ULL + 0x1234567ULL) {
    next();
    next();
  }
  uint64_t next() {  // splitmix64
    uint64_t z = (s += 0x9E3779B97F4A7C15ULL);
    z = (z ^ (z >> 30)) * 0xBF58476D1CE4E5B9ULL;
    z = (z ^ (z >> 27)) * 0x94D049BB133111EBULL;
    return z ^ (z >> 31);
  }
  // uniform in [0, k)
  uint64_t below(uint64_t k) { return next() % k; }
  int range(int lo, int hi) { return lo + static_cast<int>(below(hi - lo + 1)); }
  double real() { return (next() >> 11) * (1.0 / 9007199254740992.0); }
  template <class T>
  void shuffle(std::vector<T>& a) {
    for (size_t i = a.size(); i > 1; --i) std::swap(a[i - 1], a[below(i)]);
  }
};

typedef std::vector<std::pair<int, int>> EdgeList;

struct Csr {
  int n = 0;
  std::vector<uint32_t> off;
  std::vector<int> adj;
};

// Adjacency lists in edge order; self-loops are dropped.
inline Csr buildCsr(int n, const EdgeList& edges) {
  Csr g;
  g.n = n;
  g.off.assign(static_cast<size_t>(n) + 1, 0);
  for (const auto& e : edges) {
    if (e.first == e.second) continue;
    ++g.off[e.first + 1];
    ++g.off[e.second + 1];
  }
  for (int v = 0; v < n; ++v) g.off[v + 1] += g.off[v];
  g.adj.resize(g.off[n]);
  std::vector<uint32_t> pos(g.off.begin(), g.off.end() - 1);
  for (const auto& e : edges) {
    if (e.first == e.second) continue;
    g.adj[pos[e.first]++] = e.second;
    g.adj[pos[e.second]++] = e.first;
  }
  return g;
}

// Size of a maximum matching by dynamic programming over vertex subsets
// (n <= 24): best[S] = maximum matching inside S.
inline int bruteForceMatchingSize(int n, const EdgeList& edges) {
  std::vector<uint32_t> nb(n, 0);
  for (const auto& e : edges) {
    if (e.first == e.second) continue;
    nb[e.first] |= 1u << e.second;
    nb[e.second] |= 1u << e.first;
  }
  std::vector<signed char> best(static_cast<size_t>(1) << n, 0);
  for (uint32_t s = 1; s < (1u << n); ++s) {
    const int v = __builtin_ctz(s);
    const uint32_t rest = s & (s - 1);
    signed char b = best[rest];  // v stays unmatched
    uint32_t cand = nb[v] & rest;
    while (cand) {
      const int w = __builtin_ctz(cand);
      cand &= cand - 1;
      const signed char c = static_cast<signed char>(1 + best[rest & ~(1u << w)]);
      if (c > b) b = c;
    }
    best[s] = b;
  }
  return best[(static_cast<size_t>(1) << n) - 1];
}

}  // namespace mcmtest

#endif  // MCM_TESTS_TEST_UTIL_HPP
