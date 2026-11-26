// gen KIND ARGS... [shuffle SEED]  >  graph in DIMACS edge format
//
// Generator of test graphs.  KIND is one of
//
//   gnm N M SEED        N nodes, M random edges (no self-loops)
//   multi N M SEED      random edges with self-loops and repeated edges,
//                       and some isolated nodes
//   gnp N P SEED        every pair is an edge with probability P
//   bip N M SEED        random bipartite graph, sides N/2 and N - N/2
//   grid W H            grid
//   tri W H             triangular lattice (grid plus one diagonal per cell)
//   strip N             edges (i, i+1) and (i, i+2): a strip of triangles
//   complete N          complete graph
//   chains N LONG SEED  the family of Section 5 of the paper: a clique with
//                       about 2 sqrt(N) nodes, chains with 7 nodes attached
//                       to one node z of the clique and, if LONG = 1, also
//                       one chain with 2i+1 nodes for every i from 4 on
//                       (half of the nodes go into long chains)
//   cliques K S         ring of K cliques with S nodes
//   ba N D SEED         preferential attachment, D edges per new node
//   regular N D SEED    union of D random perfect matchings
//   badpath K           path with 2K+2 nodes, numbered so that the first
//                       iteration leaves exactly the two ends unmatched:
//                       one augmenting path of length 2K+1 remains
//   nested K            path v0..v2K with chords (v2i, v2i+2) and a pendant
//                       node at v2K-1, numbered so that after the first
//                       iteration one augmenting path of length 2K+1 remains
//                       and K nested blossoms can form
//   flowers K L SEED    K odd cycles of length L glued along a random tree
//   hypercube D         hypercube of dimension D
//   stars K S           K stars with S leaves, the centres on a path
//
// "shuffle SEED" at the end renames the nodes at random and shuffles the
// edge list.

#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <vector>

#include "test_util.hpp"

using namespace mcmtest;

namespace {

long long n = 0;                               // number of nodes
std::vector<std::pair<long long, long long>> edges;  // 0-based

void edge(long long u, long long v) { edges.push_back(std::make_pair(u, v)); }

long long arg(char** argv, int argc, int i) {
  if (i >= argc) {
    std::fprintf(stderr, "missing argument\n");
    std::exit(2);
  }
  return std::atoll(argv[i]);
}

}  // namespace

int main(int argc, char** argv) {
  if (argc < 2) {
    std::fprintf(stderr, "usage: gen KIND ARGS... [shuffle SEED]\n");
    return 2;
  }
  const std::string kind = argv[1];
  int used = 2;

  if (kind == "gnm" || kind == "multi") {
    n = arg(argv, argc, 2);
    const long long m = arg(argv, argc, 3);
    Rng r(arg(argv, argc, 4));
    used = 5;
    const bool multi = kind == "multi";
    const long long active = multi ? n - n / 10 : n;  // the rest is isolated
    for (long long i = 0; i < m; ++i) {
      long long u = r.below(active), v = r.below(active);
      if (!multi) {
        while (v == u) v = r.below(active);
      } else if (r.below(4) == 0 && !edges.empty()) {
        const auto e = edges[r.below(edges.size())];  // repeat an edge
        u = r.below(2) ? e.first : e.second;
        v = u == e.first ? e.second : e.first;
      }
      edge(u, v);
    }
  } else if (kind == "gnp") {
    n = arg(argv, argc, 2);
    const double p = std::atof(argv[3]);
    Rng r(arg(argv, argc, 4));
    used = 5;
    for (long long u = 0; u < n; ++u)
      for (long long v = u + 1; v < n; ++v)
        if (r.real() < p) edge(u, v);
  } else if (kind == "bip") {
    n = arg(argv, argc, 2);
    const long long m = arg(argv, argc, 3);
    Rng r(arg(argv, argc, 4));
    used = 5;
    const long long a = n / 2;
    for (long long i = 0; i < m; ++i) edge(r.below(a), a + r.below(n - a));
  } else if (kind == "grid" || kind == "tri") {
    const long long w = arg(argv, argc, 2), h = arg(argv, argc, 3);
    used = 4;
    n = w * h;
    for (long long i = 0; i < h; ++i)
      for (long long j = 0; j < w; ++j) {
        if (j + 1 < w) edge(i * w + j, i * w + j + 1);
        if (i + 1 < h) edge(i * w + j, (i + 1) * w + j);
        if (kind == "tri" && j + 1 < w && i + 1 < h)
          edge(i * w + j, (i + 1) * w + j + 1);
      }
  } else if (kind == "strip") {
    n = arg(argv, argc, 2);
    used = 3;
    for (long long i = 0; i < n; ++i) {
      if (i + 1 < n) edge(i, i + 1);
      if (i + 2 < n) edge(i, i + 2);
    }
  } else if (kind == "complete") {
    n = arg(argv, argc, 2);
    used = 3;
    for (long long u = 0; u < n; ++u)
      for (long long v = u + 1; v < n; ++v) edge(u, v);
  } else if (kind == "chains") {
    const long long total = arg(argv, argc, 2);
    const bool withLong = arg(argv, argc, 3) != 0;
    Rng r(arg(argv, argc, 4));
    used = 5;
    long long k = static_cast<long long>(2 * std::sqrt(static_cast<double>(total)));
    if (k < 2) k = 2;
    if (k > total) k = total;
    for (long long u = 0; u < k; ++u)
      for (long long v = u + 1; v < k; ++v) edge(u, v);
    const long long z = 0;
    n = k;
    auto chain = [&](long long len) {
      long long prev = z;
      for (long long i = 0; i < len; ++i) {
        edge(prev, n);
        prev = n++;
      }
    };
    if (withLong) {
      for (long long i = 4; n + 2 * i + 1 <= k + (total - k) / 2; ++i)
        chain(2 * i + 1);
    }
    while (n + 7 <= total) chain(7);
    (void)r;
  } else if (kind == "cliques") {
    const long long k = arg(argv, argc, 2), s = arg(argv, argc, 3);
    used = 4;
    n = k * s;
    for (long long c = 0; c < k; ++c) {
      for (long long u = 0; u < s; ++u)
        for (long long v = u + 1; v < s; ++v) edge(c * s + u, c * s + v);
      if (k > 1) edge(c * s + s - 1, ((c + 1) % k) * s);
    }
  } else if (kind == "ba") {
    n = arg(argv, argc, 2);
    const long long d = arg(argv, argc, 3);
    Rng r(arg(argv, argc, 4));
    used = 5;
    std::vector<long long> ends;  // every node once per incident edge
    for (long long v = 1; v < n; ++v) {
      for (long long j = 0; j < d; ++j) {
        const long long u =
            ends.empty() || r.below(8) == 0 ? r.below(v) : ends[r.below(ends.size())];
        edge(u, v);
        ends.push_back(u);
        ends.push_back(v);
      }
    }
  } else if (kind == "regular") {
    n = arg(argv, argc, 2);
    const long long d = arg(argv, argc, 3);
    Rng r(arg(argv, argc, 4));
    used = 5;
    std::vector<long long> perm(n);
    for (long long i = 0; i < n; ++i) perm[i] = i;
    for (long long j = 0; j < d; ++j) {
      r.shuffle(perm);
      for (long long i = 0; i + 1 < n; i += 2) edge(perm[i], perm[i + 1]);
    }
  } else if (kind == "badpath") {
    const long long k = arg(argv, argc, 2);
    used = 3;
    n = 2 * k + 2;
    // path v0 .. v(2k+1); v_i has number i-1 for 1 <= i <= 2k, the ends v0
    // and v(2k+1) have the two largest numbers
    auto id = [&](long long i) {
      return i == 0 ? 2 * k : i == 2 * k + 1 ? 2 * k + 1 : i - 1;
    };
    for (long long i = 1; i < 2 * k; ++i) edge(id(i), id(i + 1));
    edge(id(0), id(1));
    edge(id(2 * k), id(2 * k + 1));
  } else if (kind == "nested") {
    const long long k = arg(argv, argc, 2);
    used = 3;
    n = 2 * k + 2;
    auto id = [&](long long i) { return i == 0 ? 2 * k : i - 1; };  // v_i
    const long long w = 2 * k + 1;
    for (long long i = 1; i < 2 * k; i += 2) edge(id(i), id(i + 1));
    for (long long i = 0; i < 2 * k; i += 2) edge(id(i), id(i + 1));
    for (long long i = 0; i + 2 <= 2 * k; i += 2) edge(id(i), id(i + 2));
    edge(w, id(2 * k - 1));
  } else if (kind == "flowers") {
    const long long k = arg(argv, argc, 2), len = arg(argv, argc, 3);
    Rng r(arg(argv, argc, 4));
    used = 5;
    n = 1;
    for (long long c = 0; c < k; ++c) {
      const long long at = r.below(n);
      long long prev = at;
      for (long long i = 0; i + 1 < len; ++i) {
        edge(prev, n);
        prev = n++;
      }
      edge(prev, at);
    }
  } else if (kind == "hypercube") {
    const long long d = arg(argv, argc, 2);
    used = 3;
    n = 1LL << d;
    for (long long u = 0; u < n; ++u)
      for (long long b = 0; b < d; ++b)
        if (!(u >> b & 1)) edge(u, u | (1LL << b));
  } else if (kind == "stars") {
    const long long k = arg(argv, argc, 2), s = arg(argv, argc, 3);
    used = 4;
    n = k * (s + 1);
    for (long long c = 0; c < k; ++c) {
      const long long centre = c * (s + 1);
      for (long long i = 1; i <= s; ++i) edge(centre, centre + i);
      if (c + 1 < k) edge(centre, centre + s + 1);
    }
  } else {
    std::fprintf(stderr, "unknown kind %s\n", kind.c_str());
    return 2;
  }

  if (used + 1 < argc && std::strcmp(argv[used], "shuffle") == 0) {
    Rng r(std::atoll(argv[used + 1]));
    std::vector<long long> perm(n);
    for (long long i = 0; i < n; ++i) perm[i] = i;
    r.shuffle(perm);
    for (auto& e : edges) {
      e.first = perm[e.first];
      e.second = perm[e.second];
      if (r.below(2)) std::swap(e.first, e.second);
    }
    r.shuffle(edges);
  }

  static char buffer[1 << 20];
  std::setvbuf(stdout, buffer, _IOFBF, sizeof buffer);
  std::printf("p edge %lld %zu\n", n, edges.size());
  for (const auto& e : edges)
    std::printf("e %lld %lld\n", e.first + 1, e.second + 1);
  return 0;
}
