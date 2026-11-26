// solver INPUT OUTPUT: reads a graph in the DIMACS edge format ("p edge N M", then "e U V" lines),
// computes a maximum cardinality matching with the companion page's class MATCHING_CLASS (in
// MATCHING_HEADER, compiled unchanged against leda_shim.h) and writes "matching K" and the K
// edges as node pairs. The graph is given to the class as LEDA would hold it: nodes 1..N as
// nodes 0..N-1, every edge line as an edge (source U, target V) in input order, loops and
// parallel edges included. solve() runs with its default arguments, as in the authors' timing
// programs (KurtTest.cpp, mc_timing_*.cpp). With a third argument, the odd-set cover that solve()
// returns is written there too (one label per node), for checking it as a certificate.
// The work runs on a thread with a large stack: the class's searches are recursive, and their
// depth can grow with the number of nodes.
#include <pthread.h>

#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <string>
#include <utility>
#include <vector>

#include "leda_shim.h"
using namespace leda;
using std::min;
using std::swap;
#include MATCHING_HEADER

namespace {

const char* input_path;
const char* output_path;
const char* cover_path;
int status = 0;

[[noreturn]] void fail(const char* what) {
  std::fprintf(stderr, "solver: %s\n", what);
  std::exit(1);
}

std::vector<char> read_all(const char* path) {
  FILE* f = std::fopen(path, "rb");
  if (!f) fail("cannot open the input");
  std::vector<char> data;
  char buffer[1 << 16];
  size_t got;
  while ((got = std::fread(buffer, 1, sizeof buffer, f)) > 0) data.insert(data.end(), buffer, buffer + got);
  std::fclose(f);
  data.push_back('\n');
  return data;
}

long long number(const char*& p, const char* end) {
  while (p < end && (*p == ' ' || *p == '\t' || *p == '\r')) p++;
  if (p >= end || *p < '0' || *p > '9') fail("a number was expected");
  long long v = 0;
  while (p < end && *p >= '0' && *p <= '9') v = v * 10 + (*p++ - '0');
  return v;
}

void* work(void*) {
  std::vector<char> text = read_all(input_path);
  const char* p = text.data();
  const char* end = p + text.size();
  long long n = -1, m = 0;
  std::vector<std::pair<int, int>> edges;
  while (p < end) {
    const char* line_end = static_cast<const char*>(std::memchr(p, '\n', end - p));
    if (*p == 'p') {
      const char* q = p + 1;
      while (q < line_end && (*q == ' ' || *q == '\t')) q++;
      if (line_end - q < 4 || std::strncmp(q, "edge", 4) != 0) fail("the p line is not 'p edge N M'");
      q += 4;
      n = number(q, line_end);
      m = number(q, line_end);
      edges.reserve(m);
    } else if (*p == 'e') {
      const char* q = p + 1;
      long long u = number(q, line_end), v = number(q, line_end);
      if (n < 0 || u < 1 || v < 1 || u > n || v > n) fail("a bad e line");
      edges.emplace_back(static_cast<int>(u - 1), static_cast<int>(v - 1));
    }
    p = line_end + 1;
  }
  if (n < 0) fail("no p line");
  std::vector<char>().swap(text);

  graph G(static_cast<int>(n), std::move(edges));
  node_array<int> OSC(G);
  int number_of_iterations = 0;
  list<edge> M;
  {
    MATCHING_CLASS P(G);
    M = P.solve(OSC, number_of_iterations);
  }

  FILE* out = std::fopen(output_path, "wb");
  if (!out) fail("cannot write the output");
  std::string buffer;
  buffer.reserve(1 << 20);
  buffer += "matching " + std::to_string(M.length()) + "\n";
  edge e;
  forall(e, M) {
    buffer += std::to_string(G.source(e).i + 1);
    buffer += ' ';
    buffer += std::to_string(G.target(e).i + 1);
    buffer += '\n';
    if (buffer.size() > (1 << 20)) {
      std::fwrite(buffer.data(), 1, buffer.size(), out);
      buffer.clear();
    }
  }
  std::fwrite(buffer.data(), 1, buffer.size(), out);
  if (std::fclose(out) != 0) fail("cannot write the output");
  std::fprintf(stderr, "solver: %d edges, %d iterations\n", M.length(), number_of_iterations);

  if (cover_path) {
    FILE* c = std::fopen(cover_path, "wb");
    if (!c) fail("cannot write the cover");
    node v;
    forall_nodes(v, G) std::fprintf(c, "%d\n", OSC[v]);
    std::fclose(c);
  }
  return nullptr;
}

}  // namespace

int main(int argc, char** argv) {
  if (argc != 3 && argc != 4) {
    std::fprintf(stderr, "usage: solver INPUT OUTPUT [COVER]\n");
    return 2;
  }
  input_path = argv[1];
  output_path = argv[2];
  cover_path = argc == 4 ? argv[3] : nullptr;
  pthread_attr_t attributes;
  pthread_attr_init(&attributes);
  pthread_attr_setstacksize(&attributes, static_cast<size_t>(16) << 30);  // 16 GiB, reserved lazily
  pthread_t thread;
  if (pthread_create(&thread, &attributes, work, nullptr) != 0) fail("cannot start the worker thread");
  pthread_join(thread, nullptr);
  return status;
}
