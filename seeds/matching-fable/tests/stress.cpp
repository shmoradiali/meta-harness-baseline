// In-process stress test of the matching algorithm on many small graphs.
//
//   stress [SEED [COUNT [MAXN [INIT]]]]
//
// INIT = 0: the algorithm starts from the empty matching, as in the paper and
// in the solver.  INIT = 1: in three of four runs the algorithm is started
// from some other matching (maximal, maximal or maximum with a few edges
// removed, random), which puts Parts I-III into situations with long
// augmenting paths and many blossoms that rarely arise from the empty
// matching on small graphs.  This start is available in test builds only.
//
// For every graph:
//   * the matching returned is a matching of the graph and has the size of a
//     maximum matching (dynamic programming over vertex subsets);
//   * Part I is compared with a brute-force enumeration of all alternating
//     paths (Lemma 7): the breakthrough phase Delta gives the length
//     2 Delta - 1 of a shortest augmenting path, every lcp-value is the
//     length of a shortest even-length alternating path from a free vertex,
//     every lcp_odd-value the length of a shortest odd-length one, and at the
//     beginning of the breakthrough phase the search structures contain what
//     the lemma says;
//   * every iteration augments along vertex-disjoint paths of length
//     2 Delta - 1 (assertions inside the solver, compiled with -DMCM_CHECK),
//     and the result of the augmentation is again a matching;
//   * the length of the shortest augmenting path grows from iteration to
//     iteration (as it must when the set of paths is maximal);
//   * for graphs with more than 22 vertices, where brute force is too slow,
//     the answer is checked with the oracle of edmonds_check.hpp; for the
//     smaller ones the oracle is checked against brute force as well;
//   * in a third of the cases a second run is made that moves to a random
//     renumbering of the vertices after 0 to 3 iterations (the solver does
//     this to improve its memory layout); it must give the same matching.
//
// Build:  g++ -std=c++17 -O2 -DMCM_CHECK -I../src stress.cpp ../src/matching.cpp -o stress

#include <cstdio>
#include <cstdlib>
#include <set>
#include <vector>

#include "edmonds_check.hpp"
#include "matching.hpp"
#include "small_graphs.hpp"
#include "test_util.hpp"

using namespace mcmtest;

namespace {

const int kInf = 1 << 28;

// Brute force: all simple alternating paths that start in a free vertex with
// a non-matching edge.
struct AltPaths {
  const Csr* g;
  std::vector<int> mate;
  std::vector<int> Lcp, LcpOdd;  // shortest even / odd length, kInf if none
  int sap;                       // length of a shortest augmenting path
  std::vector<char> vis;
  long long budget;
  bool gaveUp;

  void run(const Csr& graph, const mcm::Matcher& m, long long maxSteps) {
    g = &graph;
    const int n = graph.n;
    mate.resize(n);
    for (int v = 0; v < n; ++v) mate[v] = m.mate(v);
    Lcp.assign(n, kInf);
    LcpOdd.assign(n, kInf);
    sap = kInf;
    vis.assign(n, 0);
    budget = maxSteps;
    gaveUp = false;
    for (int f = 0; f < n && !gaveUp; ++f) {
      if (mate[f] >= 0) continue;
      Lcp[f] = 0;
      vis[f] = 1;
      dfs(f, 0);
      vis[f] = 0;
    }
  }

  void dfs(int v, int len) {  // v is at even distance len from the start
    for (uint32_t e = g->off[v]; e < g->off[v + 1]; ++e) {
      const int w = g->adj[e];
      if (vis[w] || w == mate[v]) continue;
      if (--budget < 0) {
        gaveUp = true;
        return;
      }
      if (len + 1 < LcpOdd[w]) LcpOdd[w] = len + 1;
      const int m = mate[w];
      if (m < 0) {
        if (len + 1 < sap) sap = len + 1;
        continue;
      }
      if (vis[m]) continue;
      if (len + 2 < Lcp[m]) Lcp[m] = len + 2;
      vis[w] = vis[m] = 1;
      dfs(m, len + 2);
      vis[w] = vis[m] = 0;
      if (gaveUp) return;
    }
  }
};

struct Context {
  const SmallGraph* graph;
  const Csr* csr;
  std::set<std::pair<int, int>> edgeSet;
  AltPaths alt;
  bool checkPaths;
  long long sizeBefore;
  long long lcpChecks, iterationsSeen, skippedPathChecks;
  uint64_t seed;
};

[[noreturn]] void fail(const Context& c, const char* what) {
  std::fprintf(stderr, "FAILED (%s), seed %llu, kind %s, n %d\n", what,
               static_cast<unsigned long long>(c.seed), c.graph->kind.c_str(),
               c.graph->n);
  std::fprintf(stderr, "p edge %d %zu\n", c.graph->n, c.graph->edges.size());
  for (const auto& e : c.graph->edges)
    std::fprintf(stderr, "e %d %d\n", e.first + 1, e.second + 1);
  std::exit(1);
}

void afterPart1(const mcm::Matcher& m, void* arg) {
  Context& c = *static_cast<Context*>(arg);
  c.sizeBefore = m.size();
  if (!c.checkPaths) return;
  c.alt.run(*c.csr, m, 3000000);
  if (c.alt.gaveUp) {
    ++c.skippedPathChecks;
    return;
  }
  // the breakthrough phase gives the length of the saps
  if (2 * m.delta() - 1 != c.alt.sap) fail(c, "sap length");
  for (int v = 0; v < m.n(); ++v) {
    if (m.isEven(v) && m.lcp(v) != c.alt.Lcp[v]) fail(c, "lcp != Lcp");
    if (m.bornOdd(v) && m.lcpOdd(v) != c.alt.LcpOdd[v])
      fail(c, "lcp_odd != Lcp_odd");
    ++c.lcpChecks;
  }
}

void afterPart2(const mcm::Matcher& m, void* arg) {
  Context& c = *static_cast<Context*>(arg);
  if (!c.checkPaths || c.alt.gaveUp) return;
  // The state is the one at the end of phase Delta - 1.  Let D be the last
  // even phase before the breakthrough phase.  Lemma 7: S contains exactly
  // the vertices reachable by an alternating path of length at most D, and
  // lcp(v) is defined if Lcp(v) <= D.
  const int D = (m.delta() - 1) & ~1;
  for (int v = 0; v < m.n(); ++v) {
    const bool reachable = c.alt.Lcp[v] <= D || c.alt.LcpOdd[v] <= D - 1;
    if (reachable && m.isUnlabeled(v)) fail(c, "reachable vertex not in S");
    if (!reachable && !m.isUnlabeled(v)) fail(c, "unreachable vertex in S");
    if (c.alt.Lcp[v] <= D && !m.isEven(v)) fail(c, "lcp undefined");
    if (m.isEven(v) && m.lcp(v) != c.alt.Lcp[v]) fail(c, "lcp != Lcp (II)");
    if (m.isOdd(v) && m.lcpOdd(v) != c.alt.LcpOdd[v])
      fail(c, "lcp_odd != Lcp_odd (II)");
    // an odd vertex has no even-length alternating path of length <= D
    if (m.isOdd(v) && c.alt.Lcp[v] <= D) fail(c, "odd vertex with short Lcp");
  }
}

void afterIteration(const mcm::Matcher& m, void* arg) {
  Context& c = *static_cast<Context*>(arg);
  ++c.iterationsSeen;
  const int n = m.n();
  long long matched = 0;
  for (int v = 0; v < n; ++v) {
    const int w = m.mate(v);
    if (w < 0) continue;
    if (w >= n || m.mate(w) != v) fail(c, "mate not symmetric");
    if (!c.edgeSet.count(std::make_pair(std::min(v, w), std::max(v, w))))
      fail(c, "matched pair is not an edge");
    ++matched;
  }
  if (matched != 2 * m.size()) fail(c, "size mismatch");
  const long long paths = static_cast<long long>(m.pathEdgeCounts().size());
  if (m.size() != c.sizeBefore + paths) fail(c, "augmentation count");
  // every path has Delta non-matching edges
  long long prev = 0;
  for (long long end : m.pathEdgeCounts()) {
    if (end - prev != m.delta()) fail(c, "path length");
    prev = end;
  }
}

}  // namespace

int main(int argc, char** argv) {
  const uint64_t seed0 = argc > 1 ? std::strtoull(argv[1], nullptr, 10) : 1;
  const long long count = argc > 2 ? std::atoll(argv[2]) : 100000;
  const int maxN = argc > 3 ? std::atoi(argv[3]) : 12;
  const int init = argc > 4 ? std::atoi(argv[4]) : 0;
  mcm::Matcher::Coverage cov;
  long long maxDelta = 0, startedNonEmpty = 0, relocationChecks = 0,
            oracleNegatives = 0;

  long long graphs = 0, totalIterations = 0, lcpChecks = 0, skipped = 0,
            maxIterations = 0, oracleChecks = 0;
  for (long long t = 0; t < count; ++t) {
    const uint64_t seed = seed0 * 1000003ULL + static_cast<uint64_t>(t);
    Rng r(seed);
    const int n = r.range(0, maxN);
    SmallGraph graph = randomSmallGraph(r, n);
    Csr csr = buildCsr(graph.n, graph.edges);

    Context c;
    c.graph = &graph;
    c.csr = &csr;
    c.seed = seed;
    for (const auto& e : graph.edges)
      c.edgeSet.insert(std::make_pair(std::min(e.first, e.second),
                                      std::max(e.first, e.second)));
    c.checkPaths = n <= 14;
    c.sizeBefore = 0;
    c.lcpChecks = c.iterationsSeen = c.skippedPathChecks = 0;

    mcm::Matcher m(csr.n, csr.off.data(), csr.adj.data());
    std::vector<int> start;
    if (init != 0 && n >= 2 && r.below(4) != 0) {
      // a start matching
      start.assign(n, -1);
      const int kind = static_cast<int>(r.below(4));
      if (kind == 2) {
        // a maximum matching ...
        mcm::Matcher inner(csr.n, csr.off.data(), csr.adj.data());
        inner.run();
        for (int v = 0; v < n; ++v) start[v] = inner.mate(v);
      } else {
        // a maximal matching (kind 0, 1) or a random one (kind 3)
        EdgeList order = graph.edges;
        r.shuffle(order);
        for (const auto& e : order) {
          if (e.first == e.second) continue;
          if (start[e.first] >= 0 || start[e.second] >= 0) continue;
          if (kind == 3 && r.below(2)) continue;
          start[e.first] = e.second;
          start[e.second] = e.first;
        }
      }
      if (kind == 1 || kind == 2) {
        // ... with a few edges removed
        int remove = r.range(1, 4);
        for (int tries = 0; tries < 50 && remove > 0; ++tries) {
          const int v = static_cast<int>(r.below(n));
          if (start[v] < 0) continue;
          start[start[v]] = -1;
          start[v] = -1;
          --remove;
        }
      }
      m.setMatchingForTest(start);
      c.sizeBefore = m.size();
      ++startedNonEmpty;
    }
    // sometimes with counters that wrap around all the time
    const int counterLimit = r.below(4) == 0 ? r.range(1, 40) : 2147483647;
    m.counterLimitForTest = counterLimit;
    m.hookAfterPart1 = afterPart1;
    m.hookAfterPart2 = afterPart2;
    m.hookAfterIteration = afterIteration;
    m.hookArg = &c;
    m.run();

    // final answer
    std::vector<int> mate(n);
    long long matched = 0;
    for (int v = 0; v < n; ++v) {
      mate[v] = m.mate(v);
      if (mate[v] >= 0) {
        if (m.mate(mate[v]) != v) fail(c, "final mate not symmetric");
        if (!c.edgeSet.count(std::make_pair(std::min(v, mate[v]),
                                            std::max(v, mate[v]))))
          fail(c, "final matched pair is not an edge");
        ++matched;
      }
    }
    if (matched != 2 * m.size()) fail(c, "final size mismatch");
    const bool oracleSaysMore =
        EdmondsCheck(n, csr.off.data(), csr.adj.data(), mate.data())
            .hasAugmentingPath();
    if (n <= 22) {
      const int best = bruteForceMatchingSize(n, graph.edges);
      if (m.size() != best) fail(c, "not a maximum matching");
      if (oracleSaysMore) fail(c, "oracle disagrees with brute force");
      ++oracleChecks;
      // The oracle must also recognize matchings that are not maximum: a
      // random matching (maximal or not) has an augmenting path iff it is
      // smaller than the brute-force optimum.
      std::vector<int> other(n, -1);
      EdgeList order = graph.edges;
      r.shuffle(order);
      const bool sparse = r.below(2) == 0;
      int otherSize = 0;
      for (const auto& e : order) {
        if (e.first == e.second) continue;
        if (other[e.first] >= 0 || other[e.second] >= 0) continue;
        if (sparse && r.below(3) == 0) continue;
        other[e.first] = e.second;
        other[e.second] = e.first;
        ++otherSize;
      }
      const bool more =
          EdmondsCheck(n, csr.off.data(), csr.adj.data(), other.data())
              .hasAugmentingPath();
      if (more != (otherSize < best)) fail(c, "oracle wrong on a matching");
      if (otherSize < best) ++oracleNegatives;
    } else if (oracleSaysMore) {
      fail(c, "augmenting path left");
    }

    // A run that moves to another numbering of the vertices after k
    // iterations (as the solver does to improve its memory layout) must do
    // exactly the same as the run above.
    if (n >= 1 && r.below(3) == 0) {
      const int k = r.range(0, 3);
      mcm::Matcher before(csr.n, csr.off.data(), csr.adj.data());
      if (!start.empty()) before.setMatchingForTest(start);
      const bool finished = before.run(k);
      std::vector<int> position(n), vertexAt(n);
      for (int v = 0; v < n; ++v) position[v] = v;
      r.shuffle(position);
      for (int v = 0; v < n; ++v) vertexAt[position[v]] = v;
      Csr moved;  // the same graph, adjacency lists in the same order
      moved.n = n;
      moved.off.assign(static_cast<size_t>(n) + 1, 0);
      for (int i = 0; i < n; ++i) {
        const int v = vertexAt[i];
        moved.off[i + 1] = moved.off[i] + (csr.off[v + 1] - csr.off[v]);
        for (uint32_t e = csr.off[v]; e < csr.off[v + 1]; ++e)
          moved.adj.push_back(position[csr.adj[e]]);
      }
      mcm::Matcher::Snapshot state;
      before.snapshot(state);
      mcm::Matcher after(n, moved.off.data(), moved.adj.data());
      after.counterLimitForTest = counterLimit;
      after.restore(state, position.data());
      if (!finished) after.run();
      if (after.size() != m.size() ||
          after.iterations().size() != m.iterations().size())
        fail(c, "run with relocation differs (size or iterations)");
      for (int v = 0; v < n; ++v) {
        const int expect = mate[v] < 0 ? -1 : position[mate[v]];
        if (after.mate(position[v]) != expect)
          fail(c, "run with relocation differs");
      }
      ++relocationChecks;
    }

    ++graphs;
    for (const auto& it : m.iterations())
      if (it.delta > maxDelta) maxDelta = it.delta;
    {
      const mcm::Matcher::Coverage& k = m.coverage;
      cov.part1Blossoms += k.part1Blossoms;
      cov.part1NestedBlossoms += k.part1NestedBlossoms;
      cov.part1Reverted += k.part1Reverted;
      cov.part1Ungrown += k.part1Ungrown;
      cov.part3GrowSteps += k.part3GrowSteps;
      cov.part3BlossomSteps += k.part3BlossomSteps;
      cov.part3BlossomNodes += k.part3BlossomNodes;
      cov.part3BigNodes += k.part3BigNodes;
      cov.liftBornOdd += k.liftBornOdd;
      cov.liftBornEven += k.liftBornEven;
      cov.pathBlossomEdges += k.pathBlossomEdges;
    }
    totalIterations += c.iterationsSeen;
    if (c.iterationsSeen > maxIterations) maxIterations = c.iterationsSeen;
    lcpChecks += c.lcpChecks;
    skipped += c.skippedPathChecks;
  }
  std::printf(
      "ok: %lld graphs (n <= %d), %lld iterations (max %lld per graph), "
      "%lld lcp checks, %lld path enumerations given up, %lld compared with "
      "brute force, %lld relocated runs compared\n",
      graphs, maxN, totalIterations, maxIterations, lcpChecks, skipped,
      oracleChecks, relocationChecks);
  std::printf(
      "    oracle: agreed with brute force on %lld maximum and %lld "
      "non-maximum matchings\n",
      oracleChecks + (oracleChecks - oracleNegatives), oracleNegatives);
  std::printf(
      "    started from a non-empty matching: %lld; longest sap: %lld\n"
      "    Part I: %lld blossoms (%lld around older blossoms); Part II made "
      "%lld vertices odd and %lld unlabeled again\n"
      "    Part III: %lld grow steps, %lld blossom steps (%lld nodes), %lld "
      "non-trivial maximal blossoms scanned\n"
      "    lifting: %lld steps over born-even, %lld over born-odd vertices, "
      "%lld path edges through blossoms of Part III\n",
      startedNonEmpty, 2 * maxDelta - 1, cov.part1Blossoms,
      cov.part1NestedBlossoms, cov.part1Reverted, cov.part1Ungrown,
      cov.part3GrowSteps, cov.part3BlossomSteps, cov.part3BlossomNodes,
      cov.part3BigNodes, cov.liftBornEven, cov.liftBornOdd,
      cov.pathBlossomEdges);
  return 0;
}
