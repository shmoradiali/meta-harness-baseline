// The example of Figure 3 of the paper (the graph and matching of [Gab17]):
// Part I must run exactly as the figure and its caption describe.
//
//   * the breakthrough happens in phase 7 (bridge fn), the shortest
//     augmenting path has length 13;
//   * the lcp- and lcp_odd-values are the ones printed in the figure;
//   * the blossoms before the breakthrough phase are {a,...,k} with base a
//     and {p,q,r} with base p (Figure 3 (j));
//   * Part III finds the one augmenting path and the matching becomes
//     perfect.
//
// Build:  g++ -std=c++17 -O2 -DMCM_CHECK -I../src figure3.cpp ../src/matching.cpp -o figure3

#include <cstdio>
#include <cstdlib>
#include <vector>

#include "matching.hpp"
#include "test_util.hpp"

using namespace mcmtest;

namespace {

int failures = 0;

void expect(bool ok, const char* what, int v = -1) {
  if (ok) return;
  ++failures;
  if (v >= 0)
    std::printf("FAILED: %s (vertex %c)\n", what, 'a' + v);
  else
    std::printf("FAILED: %s\n", what);
}

int id(char c) { return c - 'a'; }

void afterPart1(const mcm::Matcher& m, void*) {
  // the state at the breakthrough, Figure 3 (h)
  expect(m.delta() == 7, "breakthrough phase is 7");
  //                    a   b  c  d  e   f  g  h  i  j  k  l   m  n   o  p  q  r
  const int lcp[18] = {0, 10, 2, 4, 4, 10, 2, 6, 4, 6, 4, 0, -1, 2, -1, 4, 6, 6};
  const int odd[18] = {0,  1, 0, 3, 0,  1, 0, 3, 0, 3, 0, 0,  1, 0,  3, 0, 0, 5};
  for (int v = 0; v < 18; ++v) {
    if (lcp[v] >= 0) {
      expect(m.isEven(v), "vertex is even", v);
      expect(m.lcp(v) == lcp[v], "lcp-value", v);
    } else {
      expect(m.isOdd(v), "vertex is odd", v);
    }
    if (odd[v] > 0) {
      expect(m.bornOdd(v), "vertex was born odd", v);
      expect(m.lcpOdd(v) == odd[v], "lcp_odd-value", v);
    } else {
      expect(!m.bornOdd(v), "vertex was born even", v);
    }
  }
}

void afterPart2(const mcm::Matcher& m, void*) {
  // the maximal blossoms, Figure 3 (j)
  for (char c = 'a'; c <= 'k'; ++c)
    expect(m.delayedBase(id(c)) == id('a'), "blossom a-k has base a", id(c));
  for (char c = 'p'; c <= 'r'; ++c)
    expect(m.delayedBase(id(c)) == id('p'), "blossom p-r has base p", id(c));
  for (const char* c = "lmno"; *c; ++c)
    expect(m.delayedBase(id(*c)) == id(*c), "trivial blossom", id(*c));
  // nothing happened in phase 7 before the bridge fn was found
  expect(m.isEven(id('f')) && m.lcp(id('f')) == 10, "f is still even");
}

}  // namespace

int main() {
  // Figure 3 (a).  The order of the edges makes the growth-steps choose as in
  // the figure (d and r become odd, e and q even).
  const char* matching[] = {"bc", "fg", "mn", "de", "hi", "jk", "op", "qr"};
  const char* others[] = {"ab", "af", "cd", "ce", "gh", "gj", "ik", "eh",
                          "lm", "no", "pr", "pq", "fn", "fm", "fp"};
  EdgeList edges;
  for (const char* e : others) edges.push_back(std::make_pair(id(e[0]), id(e[1])));
  std::vector<int> mate(18, -1);
  for (const char* e : matching) {
    edges.push_back(std::make_pair(id(e[0]), id(e[1])));
    mate[id(e[0])] = id(e[1]);
    mate[id(e[1])] = id(e[0]);
  }
  Csr g = buildCsr(18, edges);
  mcm::Matcher m(g.n, g.off.data(), g.adj.data());
  m.setMatchingForTest(mate);
  m.hookAfterPart1 = afterPart1;
  m.hookAfterPart2 = afterPart2;
  m.run();
  expect(m.iterations().size() == 1, "one iteration");
  if (!m.iterations().empty()) {
    expect(m.iterations()[0].delta == 7, "sap of length 13");
    expect(m.iterations()[0].paths == 1, "one augmenting path");
  }
  expect(m.size() == 9, "perfect matching");
  // the path of Figure 3: l-m~n-f~g-j~k-i~h-e~d-c~b-a
  const char* path = "lmnfgjkihedcba";
  for (int i = 0; path[i] != 0 && path[i + 1] != 0; i += 2)
    expect(m.mate(id(path[i])) == id(path[i + 1]),
           "matching after the augmentation", id(path[i]));
  if (failures == 0) std::printf("ok: the run on the example of Figure 3 is as in the paper\n");
  return failures == 0 ? 0 : 1;
}
