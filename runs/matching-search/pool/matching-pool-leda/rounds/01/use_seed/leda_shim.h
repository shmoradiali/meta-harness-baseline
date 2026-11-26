// A small stand-in for the parts of LEDA (Library of Efficient Data Types and Algorithms) that the
// matching code of the companion page of Mehlhorn and Nobahari uses, so that their file compiles
// unchanged without LEDA: graph (directed, nodes 0..n-1 and edges in creation order), node and
// edge with nil, node_array, edge_array, node_partition (union-find with make_rep and split),
// list, stack, array, and the forall macros. LEDA's forall_inout_edges(e, v) visits v's
// out-edges, then its in-edges, each in creation order; so does this one.
// This copy (seeds/matching-leda) adds what LEDA 7.0's own _mc_matching.c needs besides: node_slist
// (a queue of nodes), string, leda_max, cerr, the global source(e) and target(e), a node or edge
// made from NULL or 0 (nil), graph::is_directed, the LEDA_BEGIN_NAMESPACE macros, and GRAPH<N, E>
// for its overload for undirected graphs, which a graph here (directed, as LEDA's by default)
// never takes: that GRAPH compiles and stops the program if it were ever used.
#pragma once
#include <algorithm>
#include <cassert>
#include <cstddef>
#include <cstdio>
#include <cstdlib>
#include <iostream>
#include <string>
#include <list>
#include <type_traits>
#include <utility>
#include <vector>

namespace leda {

struct nil_t {};
constexpr nil_t nil{};

struct node {
  int i = -1;
  node() = default;
  constexpr node(nil_t) : i(-1) {}
  constexpr node(std::nullptr_t) : i(-1) {}  // NULL and 0 (LEDA: a node pointer)
  explicit constexpr node(int index) : i(index) {}
  friend bool operator==(node a, node b) { return a.i == b.i; }
  friend bool operator!=(node a, node b) { return a.i != b.i; }
  friend bool operator==(node a, nil_t) { return a.i < 0; }
  friend bool operator!=(node a, nil_t) { return a.i >= 0; }
};

struct edge {
  int i = -1;
  edge() = default;
  constexpr edge(nil_t) : i(-1) {}
  constexpr edge(std::nullptr_t) : i(-1) {}  // NULL and 0 (LEDA: an edge pointer)
  explicit constexpr edge(int index) : i(index) {}
  friend bool operator==(edge a, edge b) { return a.i == b.i; }
  friend bool operator!=(edge a, edge b) { return a.i != b.i; }
  friend bool operator==(edge a, nil_t) { return a.i < 0; }
  friend bool operator!=(edge a, nil_t) { return a.i >= 0; }
};

// A free list of cells of `Size` bytes, filled from blocks that are never freed.
template <size_t Size, size_t Align>
class cell_pool {
  struct cell {
    cell* next;
  };
  static constexpr size_t align = Align > alignof(cell) ? Align : alignof(cell);
  static constexpr size_t size = ((Size > sizeof(cell) ? Size : sizeof(cell)) + align - 1) / align * align;
  static inline cell* free_ = nullptr;
  static inline size_t next_block_ = 1024;

 public:
  static void* get() {
    if (!free_) {
      char* block = static_cast<char*>(::operator new(next_block_ * size, std::align_val_t(align)));
      for (size_t i = next_block_; i-- > 0;) put(block + i * size);
      if (next_block_ < (size_t(1) << 20)) next_block_ *= 2;
    }
    cell* c = free_;
    free_ = c->next;
    return c;
  }
  static void put(void* p) {
    cell* c = static_cast<cell*>(p);
    c->next = free_;
    free_ = c;
  }
};

template <class T>
struct pool_allocator {
  using value_type = T;
  pool_allocator() = default;
  template <class U>
  pool_allocator(const pool_allocator<U>&) {}
  T* allocate(size_t n) {
    if (n != 1) return static_cast<T*>(::operator new(n * sizeof(T)));
    return static_cast<T*>(cell_pool<sizeof(T), alignof(T)>::get());
  }
  void deallocate(T* p, size_t n) {
    if (n != 1) {
      ::operator delete(p);
      return;
    }
    cell_pool<sizeof(T), alignof(T)>::put(p);
  }
  template <class U>
  bool operator==(const pool_allocator<U>&) const { return true; }
  template <class U>
  bool operator!=(const pool_allocator<U>&) const { return false; }
};

template <class T>
class list {
 public:
  using container = std::list<T, pool_allocator<T>>;
  list() = default;
  void append(const T& x) { items_.push_back(x); }
  void push(const T& x) { items_.push_front(x); }
  void push_front(const T& x) { items_.push_front(x); }
  T pop() {
    T x = items_.front();
    items_.pop_front();
    return x;
  }
  void clear() { items_.clear(); }
  bool empty() const { return items_.empty(); }
  int length() const { return static_cast<int>(items_.size()); }
  int size() const { return length(); }
  typename container::iterator begin() { return items_.begin(); }
  typename container::iterator end() { return items_.end(); }
  typename container::const_iterator begin() const { return items_.begin(); }
  typename container::const_iterator end() const { return items_.end(); }
  T& operator[](typename container::iterator it) { return *it; }
  void del_item(typename container::iterator it) { items_.erase(it); }
  void reverse_items() { items_.reverse(); }
  void conc(list& other) { items_.splice(items_.end(), other.items_); }  // appends other, which becomes empty

 private:
  container items_;
};

using list_item = list<node>::container::iterator;

template <class T>
class stack {
 public:
  void push(const T& x) { items_.push_back(x); }
  T pop() {
    T x = items_.back();
    items_.pop_back();
    return x;
  }
  bool empty() const { return items_.empty(); }
  void clear() { items_.clear(); }
  int size() const { return static_cast<int>(items_.size()); }

 private:
  std::vector<T> items_;
};

template <class T>
class array {
 public:
  array() = default;
  explicit array(int n) : items_(n) {}
  T& operator[](int i) { return items_[i]; }
  const T& operator[](int i) const { return items_[i]; }
  int size() const { return static_cast<int>(items_.size()); }

 private:
  std::vector<T> items_;
};

class graph {
 public:
  graph() : n_(0), out_begin_(1, 0), inout_begin_(1, 0) {}  // an empty graph (not the current one)
  // n nodes, edges (source, target) in creation order.
  graph(int n, std::vector<std::pair<int, int>> edges) : n_(n), ends_(std::move(edges)) {
    const int m = static_cast<int>(ends_.size());
    std::vector<int> out_count(n_ + 1, 0), in_count(n_ + 1, 0);
    for (const auto& e : ends_) {
      out_count[e.first]++;
      in_count[e.second]++;
    }
    out_begin_.assign(n_ + 1, 0);
    inout_begin_.assign(n_ + 1, 0);
    for (int v = 0; v < n_; v++) {
      out_begin_[v + 1] = out_begin_[v] + out_count[v];
      inout_begin_[v + 1] = inout_begin_[v] + out_count[v] + in_count[v];
    }
    out_.assign(m, 0);
    inout_.assign(2 * static_cast<size_t>(m), 0);
    std::vector<int> out_at(out_begin_.begin(), out_begin_.end() - 1);
    std::vector<int> inout_at(inout_begin_.begin(), inout_begin_.end() - 1);
    for (int e = 0; e < m; e++) out_[out_at[ends_[e].first]++] = e;
    // out-edges first, then in-edges, each in creation order
    for (int e = 0; e < m; e++) inout_[inout_at[ends_[e].first]++] = e;
    for (int e = 0; e < m; e++) inout_[inout_at[ends_[e].second]++] = e;
    current_ = this;
  }
  int number_of_nodes() const { return n_; }
  int number_of_edges() const { return static_cast<int>(ends_.size()); }
  bool is_directed() const { return true; }  // as LEDA's graph by default
  node source(edge e) const { return node(ends_[e.i].first); }
  node target(edge e) const { return node(ends_[e.i].second); }
  node opposite(edge e, node v) const {
    const auto& p = ends_[e.i];
    return node(p.first == v.i ? p.second : p.first);
  }
  node opposite(node v, edge e) const { return opposite(e, v); }
  list<node> all_nodes() const {
    list<node> nodes;
    for (int v = 0; v < n_; v++) nodes.append(node(v));
    return nodes;
  }
  const int* out_begin(node v) const { return out_.data() + out_begin_[v.i]; }
  const int* out_end(node v) const { return out_.data() + out_begin_[v.i + 1]; }
  const int* inout_begin(node v) const { return inout_.data() + inout_begin_[v.i]; }
  const int* inout_end(node v) const { return inout_.data() + inout_begin_[v.i + 1]; }
  static const graph* current() { return current_; }

 private:
  int n_;
  std::vector<std::pair<int, int>> ends_;
  std::vector<int> out_begin_, out_;
  std::vector<int> inout_begin_, inout_;
  static inline const graph* current_ = nullptr;
};

template <class T>
class node_array {
 public:
  using S = std::conditional_t<std::is_same_v<T, bool>, unsigned char, T>;
  node_array() = default;
  explicit node_array(const graph& G) : items_(G.number_of_nodes()) {}
  node_array(const graph& G, const T& x) : items_(G.number_of_nodes(), x) {}
  void init(const graph& G, const T& x) { items_.assign(G.number_of_nodes(), x); }
  S& operator[](node v) { return items_[v.i]; }
  const S& operator[](node v) const { return items_[v.i]; }

 private:
  std::vector<S> items_;
};

template <class T>
class edge_array {
 public:
  using S = std::conditional_t<std::is_same_v<T, bool>, unsigned char, T>;
  edge_array() = default;
  explicit edge_array(const graph& G) : items_(G.number_of_edges()) {}
  edge_array(const graph& G, const T& x) : items_(G.number_of_edges(), x) {}
  void init(const graph& G, const T& x) { items_.assign(G.number_of_edges(), x); }
  S& operator[](edge e) { return items_[e.i]; }
  const S& operator[](edge e) const { return items_[e.i]; }

 private:
  std::vector<S> items_;
};

// LEDA's node_partition: P(v) is the canonical node of v's block; union_blocks joins two blocks;
// make_rep(v) makes v its block's canonical node; split(L) makes every node of L (a union of
// blocks) a block of its own. Union by size, path compression.
class node_partition {
 public:
  node_partition() = default;
  explicit node_partition(const graph& G)
      : up_(G.number_of_nodes()), size_(G.number_of_nodes(), 1), canon_(G.number_of_nodes()) {
    for (int v = 0; v < G.number_of_nodes(); v++) up_[v] = canon_[v] = v;
  }
  node operator()(node v) { return node(canon_[root(v.i)]); }
  node find(node v) { return (*this)(v); }
  bool same_block(node v, node w) { return root(v.i) == root(w.i); }
  void union_blocks(node v, node w) {
    int a = root(v.i), b = root(w.i);
    if (a == b) return;
    if (size_[a] < size_[b]) std::swap(a, b);
    up_[b] = a;
    size_[a] += size_[b];
    // the canonical node of the joined block is the bigger block's (LEDA's choice is unspecified;
    // the matching code calls make_rep where it matters)
  }
  void make_rep(node v) { canon_[root(v.i)] = v.i; }
  template <class L>
  void split(const L& nodes) {
    for (node v : nodes) {
      up_[v.i] = canon_[v.i] = v.i;
      size_[v.i] = 1;
    }
  }

 private:
  int root(int v) {
    int r = v;
    while (up_[r] != r) r = up_[r];
    while (up_[v] != r) {
      const int next = up_[v];
      up_[v] = r;
      v = next;
    }
    return r;
  }
  std::vector<int> up_, size_, canon_;
};

using std::cerr;
using string = std::string;
template <class T>
inline T leda_max(const T& a, const T& b) { return a < b ? b : a; }

// LEDA's global source(e) and target(e): of the graph the edge belongs to (here: the one graph).
inline node source(edge e) { return graph::current()->source(e); }
inline node target(edge e) { return graph::current()->target(e); }

// LEDA's node_slist: a list of nodes used as a queue (append, pop, empty).
class node_slist {
 public:
  explicit node_slist(const graph&) {}
  void append(node v) { items_.push_back(v.i); }
  node pop() { return node(items_[head_++]); }
  bool empty() const { return head_ == items_.size(); }

 private:
  std::vector<int> items_;
  size_t head_ = 0;
};

// LEDA's parameterized graph, for MAX_CARD_MATCHING(G, heur)'s branch for undirected graphs, which a
// graph here never takes (is_directed): it compiles, and stops the program if it were ever used.
template <class N, class E>
class GRAPH : public graph {
 public:
  [[noreturn]] static void unsupported() {
    std::fprintf(stderr, "leda_shim: GRAPH<N, E> is not supported by this stand-in\n");
    std::abort();
  }
  node new_node(const N&) { unsupported(); }
  edge new_edge(node, node, const E&) { unsupported(); }
  const E& operator[](edge) const { unsupported(); }
};

}  // namespace leda

#define LEDA_BEGIN_NAMESPACE namespace leda {
#define LEDA_END_NAMESPACE }

// forall(x, L): x takes each element of L in turn.
#define forall(x, L) \
  for (auto _leda_it = (L).begin(), _leda_end = (L).end(); \
       _leda_it != _leda_end && ((x = *_leda_it), true); ++_leda_it)
// forall_items(it, L): it takes each item of L; the current item may be deleted.
#define forall_items(it, L) \
  for (auto _leda_next = (L).begin(), _leda_end = (L).end(); \
       _leda_next != _leda_end && ((it = _leda_next++), true);)
#define forall_nodes(v, G) \
  for (int _leda_v = 0, _leda_n = (G).number_of_nodes(); \
       _leda_v < _leda_n && ((v = leda::node(_leda_v)), true); _leda_v++)
#define forall_edges(e, G) \
  for (int _leda_e = 0, _leda_m = (G).number_of_edges(); \
       _leda_e < _leda_m && ((e = leda::edge(_leda_e)), true); _leda_e++)
#define forall_out_edges(e, v) \
  for (const int *_leda_p = leda::graph::current()->out_begin(v), \
                 *_leda_q = leda::graph::current()->out_end(v); \
       _leda_p != _leda_q && ((e = leda::edge(*_leda_p)), true); _leda_p++)
#define forall_inout_edges(e, v) \
  for (const int *_leda_p = leda::graph::current()->inout_begin(v), \
                 *_leda_q = leda::graph::current()->inout_end(v); \
       _leda_p != _leda_q && ((e = leda::edge(*_leda_p)), true); _leda_p++)
