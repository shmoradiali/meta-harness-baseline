// checker INPUT OUTPUT
//
// Checks an answer the way the statement describes: every pair of the output
// is an edge of the graph, no node is in two pairs, and the matching is
// maximum, i.e., a search with Edmonds' blossom shrinking from all unmatched
// nodes at once finds no augmenting path (edmonds_check.hpp).  For graphs
// with at most 24 non-isolated nodes the size is also compared with a
// brute-force maximum matching.
//
// Prints "OK <K>" and returns 0, or prints "WRONG: <reason>" and returns 1.

#include <algorithm>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <vector>

#include "edmonds_check.hpp"
#include "test_util.hpp"

using namespace mcmtest;

namespace {

bool readAll(const char* path, std::string& data) {
  std::FILE* f = std::fopen(path, "rb");
  if (!f) return false;
  char buf[1 << 16];
  size_t got;
  while ((got = std::fread(buf, 1, sizeof buf, f)) > 0) data.append(buf, got);
  std::fclose(f);
  return true;
}

int wrong(const std::string& why) {
  std::printf("WRONG: %s\n", why.c_str());
  return 1;
}

}  // namespace

int main(int argc, char** argv) {
  if (argc < 3) {
    std::fprintf(stderr, "usage: checker INPUT OUTPUT\n");
    return 2;
  }
  std::string in, out;
  if (!readAll(argv[1], in)) return wrong("cannot read the input");
  if (!readAll(argv[2], out)) return wrong("cannot read the output");

  // ---- the graph ----
  long long n = -1, mDeclared = -1;
  std::vector<long long> eu, ev;
  {
    const char* p = in.c_str();
    while (*p) {
      const char* lineEnd = std::strchr(p, '\n');
      if (!lineEnd) lineEnd = p + std::strlen(p);
      if (*p == 'p') {
        char word[32];
        if (std::sscanf(p, "p %31s %lld %lld", word, &n, &mDeclared) != 3)
          return wrong("bad p line in the input");
      } else if (*p == 'e') {
        char* q;
        const long long u = std::strtoll(p + 1, &q, 10);
        const long long v = std::strtoll(q, &q, 10);
        eu.push_back(u);
        ev.push_back(v);
      }
      p = *lineEnd ? lineEnd + 1 : lineEnd;
    }
  }
  if (n < 0) return wrong("no p line in the input");
  if (static_cast<long long>(eu.size()) != mDeclared)
    std::fprintf(stderr, "note: %zu edge lines, %lld declared\n", eu.size(),
                 mDeclared);

  // compact names for the nodes that have edges (n may be huge)
  std::vector<long long> names;
  for (size_t i = 0; i < eu.size(); ++i) {
    if (eu[i] < 1 || eu[i] > n || ev[i] < 1 || ev[i] > n)
      return wrong("edge endpoint out of range in the input");
    names.push_back(eu[i]);
    names.push_back(ev[i]);
  }
  std::sort(names.begin(), names.end());
  names.erase(std::unique(names.begin(), names.end()), names.end());
  const int nc = static_cast<int>(names.size());
  auto idOf = [&](long long v) -> int {
    const auto it = std::lower_bound(names.begin(), names.end(), v);
    if (it == names.end() || *it != v) return -1;
    return static_cast<int>(it - names.begin());
  };
  EdgeList edges;
  edges.reserve(eu.size());
  for (size_t i = 0; i < eu.size(); ++i) {
    if (eu[i] == ev[i]) continue;  // a self-loop cannot be in a matching
    edges.push_back(std::make_pair(idOf(eu[i]), idOf(ev[i])));
  }
  Csr g = buildCsr(nc, edges);
  // sorted adjacency lists for the edge test
  Csr sorted = g;
  for (int v = 0; v < nc; ++v)
    std::sort(sorted.adj.begin() + sorted.off[v],
              sorted.adj.begin() + sorted.off[v + 1]);

  // ---- the answer ----
  const char* p = out.c_str();
  char word[32];
  int used = 0;
  long long k = -1;
  if (std::sscanf(p, " %31s %lld%n", word, &k, &used) != 2 ||
      std::strcmp(word, "matching") != 0 || k < 0)
    return wrong("the output does not start with 'matching K'");
  p += used;
  std::vector<int> mate(nc, -1);
  for (long long i = 0; i < k; ++i) {
    char* q;
    while (*p == ' ' || *p == '\n' || *p == '\t' || *p == '\r') ++p;
    if (*p < '0' || *p > '9') return wrong("fewer than K pairs");
    const long long u = std::strtoll(p, &q, 10);
    p = q;
    while (*p == ' ' || *p == '\n' || *p == '\t' || *p == '\r') ++p;
    if (*p < '0' || *p > '9') return wrong("fewer than K pairs");
    const long long v = std::strtoll(p, &q, 10);
    p = q;
    const int a = idOf(u), b = idOf(v);
    if (a < 0 || b < 0 || a == b ||
        !std::binary_search(sorted.adj.begin() + sorted.off[a],
                            sorted.adj.begin() + sorted.off[a + 1], b))
      return wrong("pair " + std::to_string(u) + " " + std::to_string(v) +
                   " is not an edge of the graph");
    if (mate[a] >= 0 || mate[b] >= 0)
      return wrong("a node is in two pairs (" + std::to_string(u) + " " +
                   std::to_string(v) + ")");
    mate[a] = b;
    mate[b] = a;
  }
  while (*p == ' ' || *p == '\n' || *p == '\t' || *p == '\r') ++p;
  if (*p) return wrong("text after the K pairs");

  // ---- maximum? ----
  if (EdmondsCheck(nc, g.off.data(), g.adj.data(), mate.data())
          .hasAugmentingPath())
    return wrong("an augmenting path exists: the matching is not maximum");
  if (nc <= 24) {
    const int best = bruteForceMatchingSize(nc, edges);
    if (best != k)
      return wrong("brute force finds a matching of size " +
                   std::to_string(best));
  }
  std::printf("OK %lld\n", k);
  return 0;
}
