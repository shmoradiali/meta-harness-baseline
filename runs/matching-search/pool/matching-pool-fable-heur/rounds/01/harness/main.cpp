// solver INPUT OUTPUT [--stats] [--layout=auto|input|local]
//                     [--relocate-after=K] [--heur-factor=F]
//
// Reads a graph in the DIMACS edge format, computes a maximum cardinality
// matching with the algorithm of Mehlhorn and Nobahari (matching.hpp) and
// writes the matching.  As the authors' implementations do, the run starts
// from a greedy matching and switches to single augmenting-path searches
// near the end (Matcher::useAuthorsHeuristics).
//
// --stats prints the iterations and running times to stderr.  The other
// options choose where the data of the vertices lies in memory (see "Memory
// layout" below); they exist for the tests and have no influence on the
// answer.  --heur-factor=F (default 1, the authors' heur_factor) scales the
// switch test; it exists for the tests (0 switches at once, a huge value
// never).

#include <algorithm>
#include <cerrno>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <memory>
#include <string>
#include <vector>

#include "huge_pages.hpp"
#include "matching.hpp"

namespace {

// The adjacency lists of all vertices, one after the other.
typedef std::vector<int, mcm::HugePageAllocator<int>> AdjacencyArray;

// Reads the whole file into memory.
bool readFile(const char* path, std::vector<char>& data) {
  std::FILE* f = std::fopen(path, "rb");
  if (!f) return false;
  data.clear();
  if (std::fseek(f, 0, SEEK_END) == 0) {
    const long size = std::ftell(f);
    if (size > 0) data.reserve(static_cast<size_t>(size) + 1);
    std::fseek(f, 0, SEEK_SET);
  }
  const size_t chunk = static_cast<size_t>(1) << 24;
  for (;;) {
    const size_t old = data.size();
    data.resize(old + chunk);
    const size_t got = std::fread(data.data() + old, 1, chunk, f);
    data.resize(old + got);
    if (got < chunk) {
      // A signal (for example the timer of a profiler) may interrupt a read.
      if (std::ferror(f) && errno == EINTR) {
        std::clearerr(f);
        continue;
      }
      break;
    }
  }
  const bool ok = !std::ferror(f);
  std::fclose(f);
  return ok;
}

// Writes n bytes; a write that was interrupted by a signal is continued.
bool writeAll(std::FILE* f, const char* p, size_t n) {
  while (n > 0) {
    const size_t done = std::fwrite(p, 1, n, f);
    p += done;
    n -= done;
    if (n > 0) {
      if (!(std::ferror(f) && errno == EINTR)) return false;
      std::clearerr(f);
    }
  }
  return true;
}

inline bool isBlank(char c) { return c == ' ' || c == '\t' || c == '\r'; }

// Parses a non-negative decimal number at p (after blanks).  Returns false
// if there is none.  Values that do not fit are clamped to a huge value.
inline bool parseNumber(const char*& p, const char* end, long long& value) {
  while (p < end && isBlank(*p)) ++p;
  if (p >= end || *p < '0' || *p > '9') return false;
  long long x = 0;
  while (p < end && *p >= '0' && *p <= '9') {
    if (x < (1LL << 40)) x = x * 10 + (*p - '0');
    ++p;
  }
  value = x;
  return true;
}

struct Input {
  long long declaredN = -1;
  std::vector<int> eu, ev;  // endpoints as given in the file (1-based)
  long long maxId = 0;
};

// "p edge N M" followed by lines "e U V".  Lines that are neither (comments,
// empty lines) are skipped.
void parse(const std::vector<char>& data, Input& in) {
  const char* p = data.data();
  const char* end = p + data.size();
  const long long idLimit = 2147483647LL;
  while (p < end) {
    while (p < end && (isBlank(*p) || *p == '\n')) ++p;
    if (p >= end) break;
    const char c = *p;
    if (c == 'e') {
      ++p;
      long long u, v;
      if (parseNumber(p, end, u) && parseNumber(p, end, v) && u >= 1 &&
          v >= 1 && u <= idLimit && v <= idLimit) {
        in.eu.push_back(static_cast<int>(u));
        in.ev.push_back(static_cast<int>(v));
        if (u > in.maxId) in.maxId = u;
        if (v > in.maxId) in.maxId = v;
      }
    } else if (c == 'p') {
      ++p;
      while (p < end && isBlank(*p)) ++p;
      while (p < end && !isBlank(*p) && *p != '\n') ++p;  // the word "edge"
      long long n, m;
      if (parseNumber(p, end, n) && parseNumber(p, end, m)) {
        if (in.declaredN < 0) {
          in.declaredN = n;
          // an edge line has at least six characters
          const size_t expect = static_cast<size_t>(
              std::min<long long>(m, static_cast<long long>(data.size() / 6)));
          in.eu.reserve(expect + 1);
          in.ev.reserve(expect + 1);
        }
      }
    }
    while (p < end && *p != '\n') ++p;  // rest of the line
  }
}

double seconds() {
  using namespace std::chrono;
  return duration<double>(steady_clock::now().time_since_epoch()).count();
}

// ---------------------------------------------------------------------------
// Memory layout.
//
// The algorithm follows edges all the time, so it runs much faster if the
// data of adjacent vertices lies close together in memory.  Many inputs name
// their vertices so that this is the case; others (for example the same
// graphs with shuffled names) do not, although a good arrangement exists.
// For those the vertices are stored in the order of a traversal of the graph.
// Since this pays only if the algorithm runs for a while, it is done after
// the first iterations (--relocate-after, three by default), and only if the
// traversal finds a good arrangement.
//
// This changes only where the data of a vertex is stored.  The matcher still
// treats the vertices in the order of their names in the input, and the
// adjacency lists keep their order, so every step of the algorithm and the
// answer are exactly the same as without it (the tests compare the outputs).
//
//   --layout=input   never move the data
//   --layout=local   always move the data (after the first iterations)
//   --layout=auto    the default, as described
// ---------------------------------------------------------------------------

// Two vertices are "near" if their positions differ by at most kNear.
const long long kNear = 1 << 15;
// A layout is good if at least three quarters of the edges join near
// vertices.
inline bool goodLayout(unsigned long long nearEdges, unsigned long long edges) {
  return 4 * nearEdges >= 3 * edges;
}

// Is the numbering of the input good already?
bool inputIsLocal(const std::vector<int>& eu, const std::vector<int>& ev) {
  unsigned long long nearEdges = 0;
  for (size_t i = 0; i < eu.size(); ++i) {
    const long long d = static_cast<long long>(eu[i]) - ev[i];
    if (d <= kNear && d >= -kNear) ++nearEdges;
  }
  return goodLayout(nearEdges, eu.size());
}

// Traverses the graph and gives the vertices positions in the order in which
// they are reached: position[v] is the position of v and vertexAt the
// inverse.  The reached vertices that have not been expanded yet are
// expanded first-in first-out (breadth-first search) as long as there are
// few of them; this keeps neighbours near in graphs like grids and paths.
// When there are many, the vertex reached last is expanded (as in a
// depth-first search); this keeps long chains together.
//
// Returns false if the layout is not good; unless force is set, the
// traversal then stops as soon as this becomes apparent.
bool localOrder(int n, const std::vector<uint32_t>& off,
                const AdjacencyArray& adj, bool force,
                std::vector<int>& position, std::vector<int>& vertexAt) {
  const size_t kMaxFrontier = 1 << 14;
  const unsigned long long kCheckEvery = 1 << 16;
  position.assign(n, -1);
  vertexAt.clear();
  vertexAt.reserve(n);
  std::vector<int> reached;  // reached, not expanded: reached[head..]
  unsigned long long nearEnds = 0, ends = 0, expanded = 0;
  for (int s = 0; s < n; ++s) {
    if (position[s] >= 0) continue;
    reached.clear();
    size_t head = 0;
    position[s] = static_cast<int>(vertexAt.size());
    vertexAt.push_back(s);
    reached.push_back(s);
    while (head < reached.size()) {
      int v;
      if (reached.size() - head > kMaxFrontier) {
        v = reached.back();
        reached.pop_back();
      } else {
        v = reached[head++];
      }
      const long long pv = position[v];
      for (uint32_t e = off[v]; e < off[v + 1]; ++e) {
        const int w = adj[e];
        if (position[w] < 0) {
          position[w] = static_cast<int>(vertexAt.size());
          vertexAt.push_back(w);
          reached.push_back(w);
        }
        const long long d = pv - position[w];
        if (d <= kNear && d >= -kNear) ++nearEnds;
      }
      ends += off[v + 1] - off[v];
      if (++expanded % kCheckEvery == 0 && !force &&
          !goodLayout(nearEnds, ends))
        return false;
    }
  }
  return force || goodLayout(nearEnds, ends);
}

}  // namespace

int main(int argc, char** argv) {
  if (argc < 3) {
    std::fprintf(stderr,
                 "usage: %s INPUT OUTPUT [--stats] "
                 "[--layout=auto|input|local] [--relocate-after=K]\n",
                 argv[0]);
    return 2;
  }
  bool stats = false;
  enum { kAuto, kInput, kLocal } layout = kAuto;
  long long relocateAfter = 3;
  double heurFactor = 1;
  for (int i = 3; i < argc; ++i) {
    if (std::strcmp(argv[i], "--stats") == 0) {
      stats = true;
    } else if (std::strncmp(argv[i], "--heur-factor=", 14) == 0) {
      heurFactor = std::strtod(argv[i] + 14, nullptr);
    } else if (std::strncmp(argv[i], "--relocate-after=", 17) == 0) {
      relocateAfter = 0;
      for (const char* p = argv[i] + 17; *p >= '0' && *p <= '9'; ++p) {
        if (relocateAfter < 1000000000)
          relocateAfter = 10 * relocateAfter + (*p - '0');
      }
    } else if (std::strcmp(argv[i], "--layout=input") == 0) {
      layout = kInput;
    } else if (std::strcmp(argv[i], "--layout=local") == 0) {
      layout = kLocal;
    } else if (std::strcmp(argv[i], "--layout=auto") == 0) {
      layout = kAuto;
    } else {
      std::fprintf(stderr, "unknown option %s\n", argv[i]);
      return 2;
    }
  }
  const double t0 = seconds();

  Input in;
  {
    std::vector<char> data;
    if (!readFile(argv[1], data)) {
      std::fprintf(stderr, "cannot read %s\n", argv[1]);
      return 1;
    }
    parse(data, in);
  }
  const long long numNodes = in.declaredN >= 0 ? in.declaredN : in.maxId;

  // Keep the edges that can be in a matching: no self-loops, endpoints in
  // 1..N.
  size_t m = 0;
  for (size_t i = 0; i < in.eu.size(); ++i) {
    const int u = in.eu[i], v = in.ev[i];
    if (u == v || u > numNodes || v > numNodes) continue;
    in.eu[m] = u;
    in.ev[m] = v;
    ++m;
  }
  in.eu.resize(m);
  in.ev.resize(m);

  // Number the vertices that have at least one edge 0, 1, ... in the order of
  // their names; isolated vertices play no role.  orig[] maps back.
  std::vector<int> orig;
  if (static_cast<unsigned long long>(numNodes) <=
      4ULL * m + (1ULL << 20)) {
    std::vector<int> id(static_cast<size_t>(numNodes) + 1, -1);
    for (size_t i = 0; i < m; ++i) {
      id[in.eu[i]] = 0;
      id[in.ev[i]] = 0;
    }
    for (long long v = 1; v <= numNodes; ++v) {
      if (id[v] == 0) {
        id[v] = static_cast<int>(orig.size());
        orig.push_back(static_cast<int>(v));
      }
    }
    for (size_t i = 0; i < m; ++i) {
      in.eu[i] = id[in.eu[i]];
      in.ev[i] = id[in.ev[i]];
    }
  } else {
    // very few edges compared to the number of nodes: sort the endpoints
    orig.reserve(2 * m);
    orig.insert(orig.end(), in.eu.begin(), in.eu.end());
    orig.insert(orig.end(), in.ev.begin(), in.ev.end());
    std::sort(orig.begin(), orig.end());
    orig.erase(std::unique(orig.begin(), orig.end()), orig.end());
    for (size_t i = 0; i < m; ++i) {
      in.eu[i] = static_cast<int>(
          std::lower_bound(orig.begin(), orig.end(), in.eu[i]) - orig.begin());
      in.ev[i] = static_cast<int>(
          std::lower_bound(orig.begin(), orig.end(), in.ev[i]) - orig.begin());
    }
  }
  const int n = static_cast<int>(orig.size());

  // Adjacency lists in the order of the input.
  std::vector<uint32_t> off(static_cast<size_t>(n) + 1, 0);
  for (size_t i = 0; i < m; ++i) {
    ++off[in.eu[i] + 1];
    ++off[in.ev[i] + 1];
  }
  for (int v = 0; v < n; ++v) off[v + 1] += off[v];
  AdjacencyArray adj(2 * m);
  {
    std::vector<uint32_t> pos(off.begin(), off.end() - 1);
    for (size_t i = 0; i < m; ++i) {
      const int u = in.eu[i], v = in.ev[i];
      adj[pos[u]++] = v;
      adj[pos[v]++] = u;
    }
  }

  const bool mayRelocate =
      layout == kLocal ||
      (layout == kAuto && n > kNear && !inputIsLocal(in.eu, in.ev));

  // The authors' greedy initial matching (init() of GabowRevised.h): the
  // edges in the order of the input, each taken if both endpoints are free.
  // Self-loops were dropped above; init() skips them too.
  std::vector<int> greedy(static_cast<size_t>(n), -1);
  for (size_t i = 0; i < m; ++i) {
    const int u = in.eu[i], v = in.ev[i];
    if (greedy[u] < 0 && greedy[v] < 0) {
      greedy[u] = v;
      greedy[v] = u;
    }
  }
  std::vector<int>().swap(in.eu);
  std::vector<int>().swap(in.ev);
  const double t1 = seconds();

  // The matcher takes the vertices in the order of their names in the input.
  std::unique_ptr<mcm::Matcher> matcher(
      new mcm::Matcher(n, off.data(), adj.data()));
  // The authors count all nodes of the graph, isolated ones included, in
  // max_size_of_M.
  matcher->useAuthorsHeuristics(greedy, numNodes, heurFactor);
  std::vector<int>().swap(greedy);
  // The memory layout (see above).  position[v]: where vertex v is stored;
  // vertexAt: the inverse.
  bool relocated = false;
  std::vector<int> position, vertexAt;
  bool done = false;
  if (mayRelocate) {
    done = matcher->run(relocateAfter);
    if (!done && localOrder(n, off, adj, layout == kLocal, position, vertexAt)) {
      relocated = true;
      mcm::Matcher::Snapshot state;
      matcher->snapshot(state);
      matcher.reset();
      {
        std::vector<uint32_t> off2(static_cast<size_t>(n) + 1, 0);
        AdjacencyArray adj2(adj.size());
        uint32_t pos = 0;
        for (int i = 0; i < n; ++i) {
          const int v = vertexAt[i];
          off2[i] = pos;
          for (uint32_t e = off[v]; e < off[v + 1]; ++e)
            adj2[pos++] = position[adj[e]];
        }
        off2[n] = pos;
        off.swap(off2);
        adj.swap(adj2);
      }
      matcher.reset(new mcm::Matcher(n, off.data(), adj.data()));
      matcher->restore(state, position.data());
    }
  }
  if (!done) matcher->run();
  const double t2 = seconds();

  // Output: "matching K" and the K edges.
  std::FILE* out = std::fopen(argv[2], "wb");
  if (!out) {
    std::fprintf(stderr, "cannot write %s\n", argv[2]);
    return 1;
  }
  bool writeOk = true;
  std::string buf;
  buf.reserve(1 << 16);
  buf += "matching ";
  buf += std::to_string(matcher->size());
  buf += '\n';
  char line[32];
  for (int v = 0; v < n; ++v) {
    int w = matcher->mate(relocated ? position[v] : v);
    if (relocated && w >= 0) w = vertexAt[w];
    if (w > v) {
      const int len = std::snprintf(line, sizeof line, "%d %d\n", orig[v],
                                    orig[w]);
      buf.append(line, static_cast<size_t>(len));
      if (buf.size() >= (1 << 16) - 64) {
        writeOk = writeAll(out, buf.data(), buf.size()) && writeOk;
        buf.clear();
      }
    }
  }
  writeOk = writeAll(out, buf.data(), buf.size()) && writeOk;
  if (std::fclose(out) != 0 || !writeOk) {
    std::fprintf(stderr, "error writing %s\n", argv[2]);
    return 1;
  }
  const double t3 = seconds();

  if (stats) {
    const std::vector<mcm::Matcher::IterationInfo>& it = matcher->iterations();
    std::fprintf(stderr,
                 "nodes %lld (non-isolated %d) edges %zu matching %lld\n",
                 numNodes, n, m, matcher->size());
    std::fprintf(stderr, "greedy start: %lld edges\n", matcher->startSize());
    if (matcher->switchIteration() > 0) {
      std::fprintf(stderr,
                   "iterations %zu, then the switch before iteration %lld: "
                   "%lld single searches, %lld augmented\n",
                   it.size(), matcher->switchIteration(),
                   matcher->singleSearches(), matcher->singleAugmentations());
    } else {
      std::fprintf(stderr, "iterations %zu (plus the final Part I)\n",
                   it.size());
    }
    for (size_t i = 0; i < it.size(); ++i) {
      std::fprintf(stderr, "  iteration %zu: sap length %d, %lld paths\n",
                   i + 1, 2 * it[i].delta - 1, it[i].paths);
    }
    std::fprintf(stderr, "edge accesses %llu\n", matcher->edgeAccesses());
    std::fprintf(stderr, "layout: %s\n",
                 relocated ? "order of a traversal" : "order of the input");
    std::fprintf(stderr, "time: read %.3f s, matching %.3f s, write %.3f s\n",
                 t1 - t0, t2 - t1, t3 - t2);
  }
  return 0;
}
