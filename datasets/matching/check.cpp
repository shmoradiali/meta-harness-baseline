// The checker of a matching answer (the evaluator's, never a candidate's):
//
//   check INPUT OUTPUT
//
// prints one JSON line: {"correct": true|false, "reason": ..., "size": K, "n": N, "m": M}, and
// exits 0 (2: it could not read INPUT, which is the evaluator's fault, not the answer's).
//
// It needs no reference answer. OUTPUT must be the word "matching", a count K and K pairs U V:
// each pair an edge of the graph (not a loop), no node in two pairs, nothing after the pairs. The
// matching is then maximum exactly when no augmenting path exists (Berge's theorem), and one
// search of Edmonds' algorithm from all unmatched nodes at once finds an augmenting path when
// there is one: the forest of alternating trees grows from every unmatched node, blossoms are
// shrunk (a union-find with an explicit base per blossom), and an edge between even nodes of two
// different trees closes an augmenting path. Time O(m log m) for the edge lookups, O(m a(n)) for
// the search.
#include <algorithm>
#include <cerrno>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <vector>

namespace {

std::string read_file(const char* path, bool* ok) {
  std::string data;
  FILE* f = std::fopen(path, "rb");
  if (!f) {
    *ok = false;
    return data;
  }
  char buffer[1 << 16];
  size_t got;
  while ((got = std::fread(buffer, 1, sizeof buffer, f)) > 0) data.append(buffer, got);
  std::fclose(f);
  *ok = true;
  return data;
}

struct Graph {
  int n = 0;
  long long m = 0;           // edge lines, loops included
  std::vector<int> eu, ev;   // the edges that are not loops
};

bool read_int(const char*& p, const char* end, long long* value) {
  while (p < end && (*p == ' ' || *p == '\t')) p++;
  if (p >= end || *p < '0' || *p > '9') return false;
  long long v = 0;
  while (p < end && *p >= '0' && *p <= '9') {
    v = v * 10 + (*p - '0');
    if (v > 0x7fffffffLL) return false;
    p++;
  }
  *value = v;
  return true;
}

// The input: "p edge N M", then M lines "e U V"; lines starting with c are comments.
bool parse_graph(const std::string& text, Graph& g, std::string* why) {
  const char* p = text.c_str();
  const char* end = p + text.size();
  bool header = false;
  long long lines = 0;
  while (p < end) {
    const char* line_end = static_cast<const char*>(std::memchr(p, '\n', end - p));
    if (!line_end) line_end = end;
    if (*p == 'p') {
      const char* q = p + 1;
      while (q < line_end && (*q == ' ' || *q == '\t')) q++;
      if (line_end - q < 4 || std::strncmp(q, "edge", 4) != 0) {
        *why = "the p line is not 'p edge N M'";
        return false;
      }
      q += 4;
      long long n, m;
      if (!read_int(q, line_end, &n) || !read_int(q, line_end, &m)) {
        *why = "the p line has no N and M";
        return false;
      }
      g.n = static_cast<int>(n);
      g.m = m;
      g.eu.reserve(m);
      g.ev.reserve(m);
      header = true;
    } else if (*p == 'e') {
      const char* q = p + 1;
      long long u, v;
      if (!header || !read_int(q, line_end, &u) || !read_int(q, line_end, &v) || u < 1 ||
          v < 1 || u > g.n || v > g.n) {
        *why = "a bad e line";
        return false;
      }
      lines++;
      if (u != v) {
        g.eu.push_back(static_cast<int>(u));
        g.ev.push_back(static_cast<int>(v));
      }
    }
    p = line_end + 1;
  }
  if (!header) {
    *why = "no p line";
    return false;
  }
  if (lines != g.m) {
    *why = "the number of e lines is not M";
    return false;
  }
  return true;
}

// The reason quotes tokens of the output, which a wrong program may fill with any bytes: the
// verdict line stays pure ASCII.
std::string escaped(const std::string& text) {
  std::string out;
  for (char c : text) {
    const unsigned char byte = static_cast<unsigned char>(c);
    if (byte < 32) {
      out += ' ';
      continue;
    }
    if (byte >= 0x7f) {
      out += '?';
      continue;
    }
    if (c == '"' || c == '\\') out += '\\';
    out += c;
  }
  return out;
}

std::string quoted(const std::string& token) {
  return "'" + (token.size() > 40 ? token.substr(0, 40) + "..." : token) + "'";
}

struct Tokens {
  const char* p;
  const char* end;
  std::string next() {
    while (p < end && (*p == ' ' || *p == '\n' || *p == '\t' || *p == '\r')) p++;
    const char* start = p;
    while (p < end && !(*p == ' ' || *p == '\n' || *p == '\t' || *p == '\r')) p++;
    return std::string(start, p);
  }
};

bool parse_integer(const std::string& token, long long* value) {
  if (token.empty() || token.size() > 20) return false;
  errno = 0;
  char* q;
  *value = std::strtoll(token.c_str(), &q, 10);
  return errno == 0 && *q == '\0';
}

// Union-find over the nodes, with each blossom's base kept at its root.
struct Blossoms {
  std::vector<int> up, rank_, base_;
  explicit Blossoms(int n) : up(n + 1), rank_(n + 1, 0), base_(n + 1) {
    for (int v = 0; v <= n; v++) up[v] = base_[v] = v;
  }
  int root(int v) {
    int r = v;
    while (up[r] != r) r = up[r];
    while (up[v] != r) {
      int next = up[v];
      up[v] = r;
      v = next;
    }
    return r;
  }
  int base(int v) { return base_[root(v)]; }
  // Joins v's blossom into the blossom whose base is b; b stays the base.
  void join(int v, int b) {
    int rv = root(v), rb = root(b);
    if (rv == rb) return;
    if (rank_[rv] > rank_[rb]) std::swap(rv, rb);
    up[rv] = rb;
    if (rank_[rv] == rank_[rb]) rank_[rb]++;
    base_[rb] = b;
  }
};

// Whether an augmenting path exists for the matching `mate` (0: unmatched).
bool augmenting_path_exists(int n, const std::vector<long long>& first, const std::vector<int>& adj,
                            const std::vector<int>& mate) {
  enum : unsigned char { NONE = 0, EVEN = 1, ODD = 2 };
  std::vector<unsigned char> label(n + 1, NONE);
  std::vector<int> tree(n + 1, 0), parent(n + 1, 0), mark(n + 1, 0);
  std::vector<int> queue;
  queue.reserve(n);
  Blossoms blossoms(n);
  for (int v = 1; v <= n; v++)
    if (mate[v] == 0) {
      label[v] = EVEN;
      tree[v] = v;
      queue.push_back(v);
    }
  int stamp = 0;
  // The base one step above base b in its tree (0 at the root).
  auto above = [&](int b) { return mate[b] == 0 ? 0 : blossoms.base(parent[mate[b]]); };
  // Shrinks the bases from b up to lca into lca's blossom; the odd nodes become even.
  auto shrink = [&](int b, int lca) {
    while (b != lca) {
      int odd = mate[b];
      int next = blossoms.base(parent[odd]);
      blossoms.join(b, lca);
      blossoms.join(odd, lca);
      label[odd] = EVEN;
      queue.push_back(odd);
      b = next;
    }
  };
  for (size_t head = 0; head < queue.size(); head++) {
    const int x = queue[head];
    for (long long a = first[x]; a < first[x + 1]; a++) {
      const int y = adj[a];
      if (label[y] == ODD) continue;
      const int bx = blossoms.base(x), by = blossoms.base(y);
      if (bx == by) continue;
      if (label[y] == NONE) {  // y is matched (every unmatched node is even)
        const int z = mate[y];
        label[y] = ODD;
        parent[y] = x;
        tree[y] = tree[z] = tree[x];
        label[z] = EVEN;
        queue.push_back(z);
        continue;
      }
      if (tree[x] != tree[y]) return true;  // two trees: an augmenting path
      // A blossom: the lowest common base, by walking up from both sides in turn.
      stamp++;
      int a1 = bx, a2 = by, lca = 0;
      while (true) {
        if (a1 != 0) {
          if (mark[a1] == stamp) {
            lca = a1;
            break;
          }
          mark[a1] = stamp;
          a1 = above(a1);
        }
        std::swap(a1, a2);
      }
      shrink(bx, lca);
      shrink(by, lca);
    }
  }
  return false;
}

int verdict(bool correct, const std::string& reason, const std::string& extra) {
  std::printf("{\"correct\": %s, \"reason\": \"%s\"%s}\n", correct ? "true" : "false",
              escaped(reason).c_str(), extra.c_str());
  return 0;
}

}  // namespace

int main(int argc, char** argv) {
  if (argc != 3) {
    std::fprintf(stderr, "usage: check INPUT OUTPUT\n");
    return 2;
  }
  bool ok;
  const std::string input = read_file(argv[1], &ok);
  Graph g;
  std::string why;
  if (!ok || !parse_graph(input, g, &why)) {
    std::fprintf(stderr, "cannot read the graph in %s: %s\n", argv[1], ok ? why.c_str() : "no file");
    return 2;
  }
  char sizes[96];
  std::snprintf(sizes, sizeof sizes, ", \"n\": %d, \"m\": %lld", g.n, g.m);
  const std::string output = read_file(argv[2], &ok);
  if (!ok) return verdict(false, "there is no output file", sizes);
  Tokens tokens{output.c_str(), output.c_str() + output.size()};
  const std::string word = tokens.next();
  if (word != "matching") return verdict(false, "the output does not start with 'matching'", sizes);
  long long k;
  const std::string count = tokens.next();
  if (!parse_integer(count, &k) || k < 0 || k > g.n / 2)
    return verdict(false, "the count K is not an integer from 0 to N/2: " + quoted(count), sizes);
  std::vector<int> mate(g.n + 1, 0);
  std::vector<uint64_t> pairs;
  pairs.reserve(k);
  for (long long i = 0; i < k; i++) {
    long long uv[2];
    for (int j = 0; j < 2; j++) {
      const std::string token = tokens.next();
      if (token.empty())
        return verdict(false, "the output ends after " + std::to_string(i) + " of its " +
                                  std::to_string(k) + " pairs", sizes);
      if (!parse_integer(token, &uv[j]) || uv[j] < 1 || uv[j] > g.n)
        return verdict(false, "not a node: " + quoted(token), sizes);
    }
    const int u = static_cast<int>(uv[0]), v = static_cast<int>(uv[1]);
    if (u == v) return verdict(false, "a pair joins node " + std::to_string(u) + " to itself", sizes);
    if (mate[u] != 0 || mate[v] != 0)
      return verdict(false, "node " + std::to_string(mate[u] != 0 ? u : v) + " is in two pairs", sizes);
    mate[u] = v;
    mate[v] = u;
    pairs.push_back((static_cast<uint64_t>(std::min(u, v)) << 32) | static_cast<uint64_t>(std::max(u, v)));
  }
  const std::string extra = tokens.next();
  if (!extra.empty()) return verdict(false, "more after the pairs: " + quoted(extra), sizes);
  // Every pair must be an edge.
  const size_t edges = g.eu.size();
  {
    std::vector<uint64_t> keys(edges);
    for (size_t e = 0; e < edges; e++) {
      const int u = g.eu[e], v = g.ev[e];
      keys[e] = (static_cast<uint64_t>(std::min(u, v)) << 32) | static_cast<uint64_t>(std::max(u, v));
    }
    std::sort(keys.begin(), keys.end());
    for (uint64_t key : pairs)
      if (!std::binary_search(keys.begin(), keys.end(), key))
        return verdict(false, "not an edge: " + std::to_string(key >> 32) + " " +
                                  std::to_string(key & 0xffffffffULL), sizes);
  }
  // Maximum: no augmenting path.
  std::vector<long long> first(g.n + 2, 0);
  for (size_t e = 0; e < edges; e++) {
    first[g.eu[e] + 1]++;
    first[g.ev[e] + 1]++;
  }
  for (int v = 1; v <= g.n + 1; v++) first[v] += first[v - 1];
  std::vector<int> adj(2 * edges);
  {
    std::vector<long long> at(first.begin(), first.end() - 1);
    for (size_t e = 0; e < edges; e++) {
      adj[at[g.eu[e]]++] = g.ev[e];
      adj[at[g.ev[e]]++] = g.eu[e];
    }
  }
  char more[160];
  std::snprintf(more, sizeof more, ", \"size\": %lld%s", k, sizes);
  if (augmenting_path_exists(g.n, first, adj, mate))
    return verdict(false, "an augmenting path exists: a matching of " + std::to_string(k) +
                              " edges is not maximum", more);
  return verdict(true, "a maximum matching of " + std::to_string(k) + " edges", more);
}
