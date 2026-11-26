// Generators of small test graphs of several kinds.

#ifndef MCM_TESTS_SMALL_GRAPHS_HPP
#define MCM_TESTS_SMALL_GRAPHS_HPP

#include <algorithm>
#include <string>
#include <vector>

#include "test_util.hpp"

namespace mcmtest {

struct SmallGraph {
  int n = 0;
  EdgeList edges;
  std::string kind;
};

inline void addEdge(SmallGraph& g, int u, int v) {
  if (u != v) g.edges.push_back(std::make_pair(u, v));
}

inline SmallGraph gnp(Rng& r, int n, double p) {
  SmallGraph g;
  g.n = n;
  g.kind = "gnp";
  for (int u = 0; u < n; ++u)
    for (int v = u + 1; v < n; ++v)
      if (r.real() < p) addEdge(g, u, v);
  return g;
}

inline SmallGraph bipartite(Rng& r, int n, double p) {
  SmallGraph g;
  g.n = n;
  g.kind = "bipartite";
  const int a = n <= 1 ? n : r.range(1, n - 1);
  for (int u = 0; u < a; ++u)
    for (int v = a; v < n; ++v)
      if (r.real() < p) addEdge(g, u, v);
  return g;
}

inline SmallGraph treePlus(Rng& r, int n, int extra) {
  SmallGraph g;
  g.n = n;
  g.kind = "tree+";
  for (int v = 1; v < n; ++v) addEdge(g, v, static_cast<int>(r.below(v)));
  for (int i = 0; i < extra && n >= 2; ++i)
    addEdge(g, static_cast<int>(r.below(n)), static_cast<int>(r.below(n)));
  return g;
}

inline SmallGraph structured(Rng& r, int n) {
  SmallGraph g;
  g.n = n;
  switch (r.below(7)) {
    case 0:
      g.kind = "path";
      for (int v = 0; v + 1 < n; ++v) addEdge(g, v, v + 1);
      break;
    case 1:
      g.kind = "cycle";
      for (int v = 0; v + 1 < n; ++v) addEdge(g, v, v + 1);
      if (n >= 3) addEdge(g, n - 1, 0);
      break;
    case 2:
      g.kind = "complete";
      for (int u = 0; u < n; ++u)
        for (int v = u + 1; v < n; ++v) addEdge(g, u, v);
      break;
    case 3: {
      g.kind = "complete bipartite";
      const int a = n <= 1 ? n : r.range(1, n - 1);
      for (int u = 0; u < a; ++u)
        for (int v = a; v < n; ++v) addEdge(g, u, v);
      break;
    }
    case 4:
      g.kind = "star";
      for (int v = 1; v < n; ++v) addEdge(g, 0, v);
      break;
    case 5:
      g.kind = "wheel";
      for (int v = 1; v < n; ++v) {
        addEdge(g, 0, v);
        addEdge(g, v, v + 1 < n ? v + 1 : 1);
      }
      break;
    default: {
      g.kind = "grid";
      int w = 1;
      while ((w + 1) * (w + 1) <= n) ++w;
      const int h = n / w;
      for (int i = 0; i < h; ++i)
        for (int j = 0; j < w; ++j) {
          if (j + 1 < w) addEdge(g, i * w + j, i * w + j + 1);
          if (i + 1 < h) addEdge(g, i * w + j, (i + 1) * w + j);
        }
      break;
    }
  }
  return g;
}

// Odd cycles and paths glued together at single vertices: many blossoms.
inline SmallGraph cactus(Rng& r, int n) {
  SmallGraph g;
  g.n = n;
  g.kind = "cactus";
  int used = n > 0 ? 1 : 0;
  while (used < n) {
    const int at = static_cast<int>(r.below(used));
    const int room = n - used;
    if (r.below(3) == 0 || room < 2) {
      int len = r.range(1, std::min(room, 3));  // a path
      int prev = at;
      while (len-- > 0) {
        addEdge(g, prev, used);
        prev = used++;
      }
    } else {
      int len = 2 * r.range(1, std::min(room / 2, 3));  // an odd cycle
      int prev = at;
      while (len-- > 0) {
        addEdge(g, prev, used);
        prev = used++;
      }
      addEdge(g, prev, at);
    }
  }
  return g;
}

// Union of d random perfect matchings: regular-like graphs.
inline SmallGraph regularLike(Rng& r, int n, int d) {
  SmallGraph g;
  g.n = n;
  g.kind = "regular-like";
  std::vector<int> perm(n);
  for (int i = 0; i < n; ++i) perm[i] = i;
  for (int k = 0; k < d; ++k) {
    r.shuffle(perm);
    for (int i = 0; i + 1 < n; i += 2) addEdge(g, perm[i], perm[i + 1]);
  }
  return g;
}

// Several small dense pieces, some of them connected by single edges.
inline SmallGraph pieces(Rng& r, int n) {
  SmallGraph g;
  g.n = n;
  g.kind = "pieces";
  int start = 0;
  std::vector<int> firsts;
  while (start < n) {
    const int size = r.range(1, std::min(n - start, 5));
    const double p = 0.3 + 0.7 * r.real();
    for (int u = start; u < start + size; ++u)
      for (int v = u + 1; v < start + size; ++v)
        if (r.real() < p) addEdge(g, u, v);
    firsts.push_back(start);
    start += size;
  }
  for (size_t i = 1; i < firsts.size(); ++i) {
    if (r.below(2)) {
      const int a = firsts[i - 1] + static_cast<int>(r.below(firsts[i] - firsts[i - 1]));
      const int end = i + 1 < firsts.size() ? firsts[i + 1] : n;
      const int b = firsts[i] + static_cast<int>(r.below(end - firsts[i]));
      addEdge(g, a, b);
    }
  }
  return g;
}

// A long path with chords: long augmenting paths and nested blossoms.
inline SmallGraph pathChords(Rng& r, int n, int chords) {
  SmallGraph g;
  g.n = n;
  g.kind = "path+chords";
  for (int v = 0; v + 1 < n; ++v) addEdge(g, v, v + 1);
  for (int i = 0; i < chords && n >= 3; ++i) {
    const int u = static_cast<int>(r.below(n));
    const int span = 2 * r.range(1, 3);  // even span: closes an odd cycle
    if (u + span < n) addEdge(g, u, u + span);
  }
  return g;
}

// The family of Section 5 in small: a clique, short chains and chains of
// growing length attached to one vertex of the clique.
inline SmallGraph chains(Rng& r, int n) {
  SmallGraph g;
  g.n = n;
  g.kind = "clique+chains";
  const int k = std::min(n, r.range(1, 5));
  for (int u = 0; u < k; ++u)
    for (int v = u + 1; v < k; ++v) addEdge(g, u, v);
  int used = k;
  int len = 1;
  while (used < n) {
    int l = std::min(n - used, r.below(2) ? len++ : r.range(1, 4));
    int prev = 0;
    while (l-- > 0) {
      addEdge(g, prev, used);
      prev = used++;
    }
  }
  return g;
}

// Rename the vertices at random, shuffle the edge list, flip edges, and
// sometimes duplicate edges.
inline void scramble(Rng& r, SmallGraph& g, bool duplicates) {
  std::vector<int> perm(g.n);
  for (int i = 0; i < g.n; ++i) perm[i] = i;
  r.shuffle(perm);
  for (auto& e : g.edges) {
    e.first = perm[e.first];
    e.second = perm[e.second];
    if (r.below(2)) std::swap(e.first, e.second);
  }
  if (duplicates && !g.edges.empty()) {
    const int k = r.range(1, 4);
    for (int i = 0; i < k; ++i) g.edges.push_back(g.edges[r.below(g.edges.size())]);
  }
  r.shuffle(g.edges);
}

inline SmallGraph randomSmallGraph(Rng& r, int n) {
  SmallGraph g;
  switch (r.below(12)) {
    case 0:
      g = gnp(r, n, r.real());
      break;
    case 1:
      g = gnp(r, n, n > 1 ? (0.5 + 2.5 * r.real()) / n : 0.5);  // sparse
      break;
    case 2:
      g = bipartite(r, n, 0.1 + 0.6 * r.real());
      break;
    case 3:
      g = treePlus(r, n, r.range(0, 3));
      break;
    case 4:
      g = structured(r, n);
      break;
    case 5:
      g = cactus(r, n);
      break;
    case 6:
      g = regularLike(r, n, r.range(1, 4));
      break;
    case 7:
      g = pieces(r, n);
      break;
    case 8:
      g = pathChords(r, n, r.range(0, n));
      break;
    case 9:
      g = chains(r, n);
      break;
    case 10:
      g = treePlus(r, n, r.range(0, n));
      break;
    default:
      g = gnp(r, n, n > 1 ? (1.0 + 2.0 * r.real()) / n : 0.5);
      break;
  }
  if (r.below(4) != 0) scramble(r, g, r.below(5) == 0);
  return g;
}

}  // namespace mcmtest

#endif  // MCM_TESTS_SMALL_GRAPHS_HPP
