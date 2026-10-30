// Single-source shortest paths with arbitrary (possibly negative) integer arc lengths.
//
//   solver INPUT OUTPUT
//
// INPUT is a graph in the shortest-paths format of jobs/README.md (p sp N M, n SOURCE, a U V W).
// OUTPUT gets "distances" and the N distances from the source (inf for a node it does not
// reach), or, when a negative cycle is reachable from the source, "negative-cycle" and the
// cycle's nodes in order.
//
// The algorithm is the Bellman-Ford-Moore labeling method with a FIFO queue. Every N
// relaxations it looks for a cycle in the parent graph (each labeled node points to the node
// that last lowered its label): any such cycle is a negative cycle, and while a negative cycle
// is reachable from the source the parent graph keeps getting one, so the method stops.
#include <climits>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <vector>

namespace {

struct Graph {
  long long n = 0, m = 0;
  int source = 0;
  std::vector<int> first;   // the arcs of node u are first[u] .. first[u + 1] - 1
  std::vector<int> head;
  std::vector<long long> length;
};

bool read_graph(const char* path, Graph& g) {
  FILE* in = std::fopen(path, "r");
  if (!in) return false;
  std::vector<int> tails, heads;
  std::vector<long long> lengths;
  char line[512];
  while (std::fgets(line, sizeof line, in)) {
    if (line[0] == 'p') {
      std::sscanf(line, "p sp %lld %lld", &g.n, &g.m);
      tails.reserve(g.m);
      heads.reserve(g.m);
      lengths.reserve(g.m);
    } else if (line[0] == 'n') {
      std::sscanf(line, "n %d", &g.source);
    } else if (line[0] == 'a') {
      int u, v;
      long long w;
      if (std::sscanf(line, "a %d %d %lld", &u, &v, &w) == 3) {
        tails.push_back(u);
        heads.push_back(v);
        lengths.push_back(w);
      }
    }
  }
  std::fclose(in);
  g.m = static_cast<long long>(tails.size());
  g.first.assign(g.n + 2, 0);
  for (int u : tails) g.first[u + 1]++;
  for (long long u = 1; u <= g.n + 1; u++) g.first[u] += g.first[u - 1];
  g.head.resize(g.m);
  g.length.resize(g.m);
  std::vector<int> next(g.first.begin(), g.first.end() - 1);
  for (long long i = 0; i < g.m; i++) {
    int at = next[tails[i]]++;
    g.head[at] = heads[i];
    g.length[at] = lengths[i];
  }
  return g.n > 0 && g.source >= 1 && g.source <= g.n;
}

// A cycle of the parent graph (parent[v] = 0: no parent), in arc order, or an empty list.
std::vector<int> parent_cycle(const std::vector<int>& parent, long long n) {
  std::vector<int> walk(n + 1, 0);  // the walk that first reached each node
  for (int start = 1; start <= n; start++) {
    if (walk[start] || !parent[start]) continue;
    int x = start;
    while (x && !walk[x]) {
      walk[x] = start;
      x = parent[x];
    }
    if (x && walk[x] == start) {
      // x is on a cycle: parent[x], parent[parent[x]], ... leads back to x against the arcs.
      std::vector<int> backwards;
      int y = x;
      do {
        backwards.push_back(y);
        y = parent[y];
      } while (y != x);
      return std::vector<int>(backwards.rbegin(), backwards.rend());
    }
  }
  return {};
}

}  // namespace

int main(int argc, char** argv) {
  if (argc != 3) {
    std::fprintf(stderr, "usage: solver INPUT OUTPUT\n");
    return 2;
  }
  Graph g;
  if (!read_graph(argv[1], g)) {
    std::fprintf(stderr, "cannot read the graph in %s\n", argv[1]);
    return 1;
  }
  const long long n = g.n;
  const long long INF = LLONG_MAX;
  std::vector<long long> dist(n + 1, INF);
  std::vector<int> parent(n + 1, 0);
  std::vector<char> queued(n + 1, 0);
  std::vector<int> queue(n + 1);  // a ring: at most n nodes are queued at once
  long long front = 0, size = 0;
  dist[g.source] = 0;
  queue[0] = g.source;
  size = 1;
  queued[g.source] = 1;
  long long relaxations = 0, next_check = n;
  std::vector<int> cycle;
  while (size > 0 && cycle.empty()) {
    int u = queue[front];
    front = (front + 1) % (n + 1);
    size--;
    queued[u] = 0;
    for (int a = g.first[u]; a < g.first[u + 1]; a++) {
      int v = g.head[a];
      long long d = dist[u] + g.length[a];
      if (d < dist[v]) {
        dist[v] = d;
        parent[v] = u;
        if (!queued[v]) {
          queue[(front + size) % (n + 1)] = v;
          size++;
          queued[v] = 1;
        }
        if (++relaxations >= next_check) {
          next_check += n;
          cycle = parent_cycle(parent, n);
          if (!cycle.empty()) break;
        }
      }
    }
  }
  FILE* out = std::fopen(argv[2], "w");
  if (!out) {
    std::fprintf(stderr, "cannot write %s\n", argv[2]);
    return 1;
  }
  if (!cycle.empty()) {
    std::fprintf(out, "negative-cycle\n");
    for (size_t i = 0; i < cycle.size(); i++) std::fprintf(out, i ? " %d" : "%d", cycle[i]);
    std::fprintf(out, "\n");
  } else {
    std::fprintf(out, "distances\n");
    for (long long v = 1; v <= n; v++) {
      if (dist[v] == INF) std::fprintf(out, "inf\n");
      else std::fprintf(out, "%lld\n", dist[v]);
    }
  }
  return std::fclose(out) == 0 ? 0 : 1;
}
