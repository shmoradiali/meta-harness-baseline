// The checker of a shortest-paths answer (the evaluator's, never a candidate's):
//
//   check INPUT OUTPUT
//
// prints one JSON line: {"correct": true|false, "answer": ..., "reason": ..., ...}, and exits 0
// (2: it could not read INPUT, which is the evaluator's fault, not the answer's).
//
// It needs no reference answer: each answer carries its own proof.
// - "distances" and N values: d(source) = 0; a value is finite exactly for the nodes the source
//   reaches; no arc can lower a value (d(v) <= d(u) + w for every arc u->v with d(u) finite); and
//   the tight arcs (d(v) = d(u) + w) reach every finite node from the source. The first two
//   rules and the third give d(v) <= dist(v), the tight paths d(v) >= dist(v); and the third
//   rule cannot hold on a reachable negative cycle, so the answer also proves there is none.
// - "negative-cycle" and the cycle's nodes v1 ... vk (distinct): the arcs v1->v2, ..., vk->v1
//   exist, the cycle is negative (each step at its shortest parallel arc) and the source reaches
//   it.
#include <algorithm>
#include <cerrno>
#include <climits>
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
  long long n = 0, m = 0;
  long long source = 0;
  std::vector<long long> first;  // CSR by tail
  std::vector<int> head;
  std::vector<long long> length;
};

// The input, as the evaluator built it: well formed, so a plain scan is enough.
bool parse_graph(const std::string& text, Graph& g) {
  std::vector<int> tails, heads;
  std::vector<long long> lengths;
  const char* p = text.c_str();
  const char* end = p + text.size();
  while (p < end) {
    const char* line_end = static_cast<const char*>(std::memchr(p, '\n', end - p));
    if (!line_end) line_end = end;
    if (*p == 'p') {
      if (std::sscanf(p, "p sp %lld %lld", &g.n, &g.m) != 2) return false;
      tails.reserve(g.m);
      heads.reserve(g.m);
      lengths.reserve(g.m);
    } else if (*p == 'n') {
      if (std::sscanf(p, "n %lld", &g.source) != 1) return false;
    } else if (*p == 'a') {
      char* q;
      long u = std::strtol(p + 1, &q, 10);
      long v = std::strtol(q, &q, 10);
      long long w = std::strtoll(q, &q, 10);
      tails.push_back(static_cast<int>(u));
      heads.push_back(static_cast<int>(v));
      lengths.push_back(w);
    }
    p = line_end + 1;
  }
  if (g.n <= 0 || g.source < 1 || g.source > g.n || (long long)tails.size() != g.m) return false;
  for (long long i = 0; i < g.m; i++)
    if (tails[i] < 1 || tails[i] > g.n || heads[i] < 1 || heads[i] > g.n) return false;
  g.first.assign(g.n + 2, 0);
  for (int u : tails) g.first[u + 1LL]++;
  for (long long u = 1; u <= g.n + 1; u++) g.first[u] += g.first[u - 1];
  g.head.resize(g.m);
  g.length.resize(g.m);
  std::vector<long long> next(g.first.begin(), g.first.end() - 1);
  for (long long i = 0; i < g.m; i++) {
    long long at = next[tails[i]]++;
    g.head[at] = heads[i];
    g.length[at] = lengths[i];
  }
  return true;
}

// The nodes the source reaches.
std::vector<char> reached(const Graph& g) {
  std::vector<char> seen(g.n + 1, 0);
  std::vector<int> stack{static_cast<int>(g.source)};
  seen[g.source] = 1;
  while (!stack.empty()) {
    int u = stack.back();
    stack.pop_back();
    for (long long a = g.first[u]; a < g.first[u + 1LL]; a++)
      if (!seen[g.head[a]]) {
        seen[g.head[a]] = 1;
        stack.push_back(g.head[a]);
      }
  }
  return seen;
}

// The reason quotes tokens of the output, which a wrong program may fill with any bytes: the
// verdict line stays pure ASCII (control bytes become spaces, bytes from 0x7f on become '?'), so
// that the runner always reads it as one line of JSON.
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

int verdict(bool correct, const char* answer, const std::string& reason, const std::string& extra) {
  std::printf("{\"correct\": %s, \"answer\": %s%s%s, \"reason\": \"%s\"%s}\n",
              correct ? "true" : "false", answer ? "\"" : "", answer ? answer : "null",
              answer ? "\"" : "", escaped(reason).c_str(), extra.c_str());
  return 0;
}

// The next whitespace-separated token of the output, or an empty one at its end.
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

}  // namespace

int main(int argc, char** argv) {
  if (argc != 3) {
    std::fprintf(stderr, "usage: check INPUT OUTPUT\n");
    return 2;
  }
  bool ok;
  std::string input = read_file(argv[1], &ok);
  Graph g;
  if (!ok || !parse_graph(input, g)) {
    std::fprintf(stderr, "cannot read the graph in %s\n", argv[1]);
    return 2;
  }
  input.clear();
  input.shrink_to_fit();
  char sizes[96];
  std::snprintf(sizes, sizeof sizes, ", \"n\": %lld, \"m\": %lld", g.n, g.m);
  std::string output = read_file(argv[2], &ok);
  if (!ok) return verdict(false, nullptr, "the program wrote no output file", sizes);
  Tokens tokens{output.c_str(), output.c_str() + output.size()};
  std::string kind = tokens.next();
  std::vector<char> seen = reached(g);
  long long reachable = std::count(seen.begin() + 1, seen.end(), 1);
  char counts[160];
  std::snprintf(counts, sizeof counts, "%s, \"reachable\": %lld", sizes, reachable);

  if (kind == "distances") {
    const long long INF = LLONG_MAX;
    std::vector<long long> d(g.n + 1, INF);
    for (long long v = 1; v <= g.n; v++) {
      std::string token = tokens.next();
      if (token.empty())
        return verdict(false, "distances", "the output has fewer than N values", counts);
      if (token == "inf") continue;
      if (!parse_integer(token, &d[v]))
        return verdict(false, "distances",
                       "value " + std::to_string(v) + " is neither an integer nor inf: " +
                           token.substr(0, 40),
                       counts);
    }
    if (!tokens.next().empty())
      return verdict(false, "distances", "the output has more than N values", counts);
    if (d[g.source] != 0)
      return verdict(false, "distances", "the source's distance is not 0", counts);
    for (long long v = 1; v <= g.n; v++) {
      if (seen[v] && d[v] == INF)
        return verdict(false, "distances",
                       "node " + std::to_string(v) + " is reachable but its value is inf", counts);
      if (!seen[v] && d[v] != INF)
        return verdict(false, "distances",
                       "node " + std::to_string(v) + " is not reachable but has a finite value",
                       counts);
    }
    // No arc lowers a value.
    for (long long u = 1; u <= g.n; u++) {
      if (d[u] == INF) continue;
      for (long long a = g.first[u]; a < g.first[u + 1LL]; a++) {
        __int128 through = static_cast<__int128>(d[u]) + g.length[a];
        if (through < d[g.head[a]])
          return verdict(false, "distances",
                         "arc " + std::to_string(u) + "->" + std::to_string(g.head[a]) +
                             " would lower the value of node " + std::to_string(g.head[a]) +
                             " (no shortest distance, or a negative cycle was missed)",
                         counts);
      }
    }
    // The tight arcs reach every finite node from the source.
    std::vector<char> tight(g.n + 1, 0);
    std::vector<int> stack{static_cast<int>(g.source)};
    tight[g.source] = 1;
    long long found = 1;
    while (!stack.empty()) {
      int u = stack.back();
      stack.pop_back();
      for (long long a = g.first[u]; a < g.first[u + 1LL]; a++) {
        int v = g.head[a];
        if (!tight[v] && static_cast<__int128>(d[u]) + g.length[a] == d[v]) {
          tight[v] = 1;
          found++;
          stack.push_back(v);
        }
      }
    }
    if (found != reachable) {
      for (long long v = 1; v <= g.n; v++)
        if (seen[v] && !tight[v])
          return verdict(false, "distances",
                         "the value of node " + std::to_string(v) +
                             " is below its distance (no path from the source has that length)",
                         counts);
    }
    return verdict(true, "distances", "", counts);
  }

  if (kind == "negative-cycle") {
    std::vector<int> cycle;
    std::vector<char> on(g.n + 1, 0);
    for (std::string token = tokens.next(); !token.empty(); token = tokens.next()) {
      long long v;
      if (!parse_integer(token, &v) || v < 1 || v > g.n)
        return verdict(false, "negative-cycle",
                       "the cycle holds something that is not a node: " + token.substr(0, 40),
                       counts);
      if (on[v])
        return verdict(false, "negative-cycle",
                       "node " + std::to_string(v) + " is twice on the cycle", counts);
      on[v] = 1;
      cycle.push_back(static_cast<int>(v));
    }
    if (cycle.empty()) return verdict(false, "negative-cycle", "the cycle has no nodes", counts);
    if (!seen[cycle[0]])
      return verdict(false, "negative-cycle", "the source does not reach the cycle", counts);
    long long weight = 0;
    for (size_t i = 0; i < cycle.size(); i++) {
      int u = cycle[i], v = cycle[(i + 1) % cycle.size()];
      bool arc = false;
      long long best = LLONG_MAX;
      for (long long a = g.first[u]; a < g.first[u + 1LL]; a++)
        if (g.head[a] == v) {
          arc = true;
          best = std::min(best, g.length[a]);
        }
      if (!arc)
        return verdict(false, "negative-cycle",
                       "the graph has no arc " + std::to_string(u) + "->" + std::to_string(v),
                       counts);
      weight += best;
    }
    char extra[256];
    std::snprintf(extra, sizeof extra, "%s, \"cycle_nodes\": %zu, \"cycle_length\": %lld", counts,
                  cycle.size(), weight);
    if (weight >= 0)
      return verdict(false, "negative-cycle", "the cycle is not negative", extra);
    return verdict(true, "negative-cycle", "", extra);
  }

  return verdict(false, nullptr,
                 "the output starts neither with distances nor with negative-cycle", counts);
}
