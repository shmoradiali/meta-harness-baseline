#ifndef NEGSSSP_RESTRICTED_H
#define NEGSSSP_RESTRICTED_H

// BCF'23, Algorithms 1, 2, and 10, with binary indexed heaps in place of
// Thorup queues.  The source is implicit and has a zero edge to every vertex.
//
// There are two deliberately different guarantees:
//   * On ANY input, true certifies a feasible potential (checked at the end).
//     Every invocation has a deterministic, polynomial-logarithmic work cap.
//   * On a restricted graph (w >= -1 and every cycle has mean >= 1), an
//     invocation succeeds with probability at least 1/2.  Repeating such an
//     invocation is therefore a Las Vegas near-linear algorithm.
// The general scaling/negative-cycle reduction is in guaranteed.h.

#include <algorithm>
#include <cerrno>
#include <cmath>
#include <cstdint>
#include <limits>
#include <random>
#include <stdexcept>
#include <sys/random.h>
#include <utility>
#include <vector>
#include "weight.h"

namespace guaranteed {

struct Edge { int u, v; Weight w; };
struct Graph { int n = 0; std::vector<Edge> edges; };

namespace restricted_detail {

struct Exhausted {};

struct Budget {
    unsigned __int128 left;
    explicit Budget(unsigned __int128 amount) : left(amount) {}
    inline void use(uint64_t amount = 1) {
        if (left < amount) throw Exhausted();
        left -= amount;
    }
};

// Independent random words, rather than expansion of a finite PRNG seed.
// Linux getrandom needs no readable device file and no network.  Buffering
// avoids one syscall per sample.  Even rejection-sampling draws and EINTR
// retries are charged, so the per-attempt work cap also covers randomness.
class RandomWords {
    uint64_t words_[256];
    size_t position_ = 256;
    Budget& budget_;
    uint64_t mask_;
public:
    using result_type = uint64_t;
    RandomWords(Budget& budget, uint64_t seed) : budget_(budget), mask_(seed) {}
    static constexpr uint64_t min() { return 0; }
    static constexpr uint64_t max() { return UINT64_MAX; }
    uint64_t operator()() {
        budget_.use();
        if (position_ == 256) {
            budget_.use(256);
            unsigned char* next = reinterpret_cast<unsigned char*>(words_);
            size_t remaining = sizeof(words_);
            while (remaining) {
                budget_.use();
                ssize_t got = getrandom(next, remaining, 0);
                if (got < 0) {
                    if (errno == EINTR) continue;
                    throw std::runtime_error("getrandom failed");
                }
                if (got == 0) throw std::runtime_error("getrandom returned no data");
                next += got; remaining -= static_cast<size_t>(got);
            }
            position_ = 0;
        }
        return words_[position_++] ^ mask_;
    }
};

inline int log_bound(int n) {
    unsigned x = static_cast<unsigned>(std::max(n, 2));
    int l = 0;
    --x;
    do { ++l; x >>= 1; } while (x);
    return l;
}

// A genuine decrease-key heap: at most n keys, even with arbitrarily many
// parallel arcs.  Thus its logarithm is log n, not log m.  All heap loops,
// including comparisons and swaps, consume the shared budget.
class Heap {
    std::vector<int> heap_, pos_;
    std::vector<Weight>& key_;
    Budget& budget_;
    inline bool less(int a, int b) {
        budget_.use();
        return key_[a] < key_[b] || (key_[a] == key_[b] && a < b);
    }
    inline void exchange(int a, int b) {
        budget_.use();
        std::swap(heap_[a], heap_[b]);
        pos_[heap_[a]] = a; pos_[heap_[b]] = b;
    }
public:
    Heap(int n, std::vector<Weight>& key, Budget& budget)
        : pos_(n, -1), key_(key), budget_(budget) {
        budget_.use(static_cast<uint64_t>(n));
        heap_.reserve(n);
    }
    bool empty() const { return heap_.empty(); }
    void decrease(int v) {
        budget_.use();
        int i = pos_[v];
        if (i < 0) {
            i = static_cast<int>(heap_.size());
            heap_.push_back(v); pos_[v] = i;
        }
        while (i) {
            budget_.use();
            int p = (i - 1) >> 1;
            if (!less(heap_[i], heap_[p])) break;
            exchange(i, p); i = p;
        }
    }
    int pop() {
        budget_.use();
        int v = heap_[0], last = heap_.back();
        heap_.pop_back(); pos_[v] = -1;
        if (heap_.empty()) return v;
        heap_[0] = last; pos_[last] = 0;
        size_t i = 0;
        while (true) {
            budget_.use();
            size_t a = i * 2 + 1;
            if (a >= heap_.size()) break;
            size_t b = a + 1;
            if (b < heap_.size() && less(heap_[b], heap_[a])) a = b;
            if (!less(heap_[a], heap_[i])) break;
            exchange(i, a); i = a;
        }
        return v;
    }
};

// Both CSR orientations refer to the same edge IDs.  No sorting is used.
struct Adjacency {
    std::vector<size_t> out_begin, in_begin, out_edges, in_edges;
    Adjacency(const Graph& g, Budget& budget)
        : out_begin(static_cast<size_t>(g.n) + 1, 0), in_begin(static_cast<size_t>(g.n) + 1, 0),
          out_edges(g.edges.size()), in_edges(g.edges.size()) {
        budget.use(static_cast<uint64_t>(g.n) * 4 + 2);
        for (const Edge& e : g.edges) {
            budget.use(); ++out_begin[e.u + 1]; ++in_begin[e.v + 1];
        }
        for (int v = 0; v < g.n; ++v) {
            budget.use(); out_begin[v + 1] += out_begin[v]; in_begin[v + 1] += in_begin[v];
        }
        std::vector<size_t> next_out = out_begin, next_in = in_begin;
        for (size_t i = 0; i < g.edges.size(); ++i) {
            budget.use(); const Edge& e = g.edges[i];
            out_edges[next_out[e.u]++] = i; in_edges[next_in[e.v]++] = i;
        }
    }
};

class Solver {
    Budget budget_;
    RandomWords rng_;
    int global_log_;

    // A truncated Dijkstra on max(w,0).  Epochs avoid an O(n) reset for every
    // carved ball; each carved vertex/arc is scanned only O(1) times in total.
    class Balls {
        const Graph& g_;
        const Adjacency& a_;
        Budget& budget_;
        std::vector<Weight> dist_;
        std::vector<uint64_t> seen_;
        uint64_t epoch_ = 0;
        Heap heap_;
    public:
        Balls(const Graph& g, const Adjacency& a, Budget& budget)
            : g_(g), a_(a), budget_(budget), dist_(g.n), seen_(g.n, 0),
              heap_(g.n, dist_, budget) {
            budget_.use(static_cast<uint64_t>(g.n) * 2);
        }
        void get(int source, int radius, bool reverse,
                 const std::vector<unsigned char>* active, std::vector<int>& vertices) {
            budget_.use();
            ++epoch_; // At most O(n log n) balls; uint64_t cannot wrap for int n.
            vertices.clear();
            dist_[source] = 0; seen_[source] = epoch_; heap_.decrease(source);
            const auto& begin = reverse ? a_.in_begin : a_.out_begin;
            const auto& ids = reverse ? a_.in_edges : a_.out_edges;
            while (!heap_.empty()) {
                budget_.use();
                int u = heap_.pop(); vertices.push_back(u);
                for (size_t j = begin[u]; j < begin[u + 1]; ++j) {
                    budget_.use();
                    const Edge& e = g_.edges[ids[j]];
                    int v = reverse ? e.u : e.v;
                    if (active && !(*active)[v]) continue;
                    Weight candidate = dist_[u];
                    if (e.w > 0) candidate += e.w;
                    if (candidate > radius) continue;
                    if (seen_[v] != epoch_ || candidate < dist_[v]) {
                        seen_[v] = epoch_; dist_[v] = candidate; heap_.decrease(v);
                    }
                }
            }
        }
        const Weight& distance(int v) const { return dist_[v]; }
    };

    // A measured diameter bound can be much smaller than the vertex count
    // in a restricted strongly connected graph.  For a pivot r, let A be
    // max_v dist(r,v) and B=max_v dist(v,r), in max(w,0).  Any return path has
    // weight at most A+B.  A nonpositive path with more than A+B negative
    // arcs, closed by such a return path, would have cycle mean below 1.
    // Thus kappa <= A+B.  The two searches are truncated: if they cannot
    // certify an improvement, the inherited bound is left unchanged.
    int certified_kappa(const Graph& g, const Adjacency& a, int kappa) {
        Balls balls(g, a, budget_);
        std::vector<int> visited; visited.reserve(g.n);
        budget_.use(g.n);
        balls.get(0, kappa - 1, false, nullptr, visited);
        if (visited.size() != static_cast<size_t>(g.n)) return kappa;
        const int outward = balls.distance(visited.back()).convert_to<int>();
        balls.get(0, kappa - outward - 1, true, nullptr, visited);
        if (visited.size() != static_cast<size_t>(g.n)) return kappa;
        const int inward = balls.distance(visited.back()).convert_to<int>();
        return outward + inward; // Strictly less than the inherited kappa.
    }

    std::vector<unsigned char> decompose(const Graph& g, const Adjacency& a, int kappa) {
        const int n = g.n;
        // Hoeffding at additive error 1/8: 2 exp(-k/32).  A single global
        // logarithm makes the union bound valid over the entire recursion.
        int sample_count = 320 * global_log_;
        bool exact = n <= sample_count;
        if (exact) sample_count = n;
        std::vector<int> out_count(n, 0), in_count(n, 0), ball;
        ball.reserve(n);
        budget_.use(static_cast<uint64_t>(n) * 3);
        Balls balls(g, a, budget_);
        std::uniform_int_distribution<int> uniform(0, n - 1);
        for (int direction = 0; direction != 2; ++direction) {
            auto& count = direction == 0 ? out_count : in_count;
            for (int i = 0; i < sample_count; ++i) {
                budget_.use();
                int root = exact ? i : uniform(rng_);
                // To estimate out-balls, grow reverse balls, and vice versa.
                balls.get(root, kappa / 4, direction == 0, nullptr, ball);
                for (int v : ball) { budget_.use(); ++count[v]; }
            }
        }
        std::vector<unsigned char> cut(g.edges.size(), 0), active(n, 1);
        budget_.use(static_cast<uint64_t>(g.edges.size()) + n);
        double p = std::min(1.0, (20.0 * global_log_) / static_cast<double>(kappa));
        std::geometric_distribution<uint64_t> geometric(p);
        for (int direction = 0; direction != 2; ++direction) {
            auto& count = direction == 0 ? out_count : in_count;
            for (int root = 0; root < n; ++root) {
                budget_.use();
                if (!active[root] || static_cast<int64_t>(count[root]) * 8 >
                                         static_cast<int64_t>(sample_count) * 5) continue;
                uint64_t radius = p == 1.0 ? 0 : geometric(rng_);
                // The original BCF proof permits a rare oversized radius.
                // Returning Fail instead has no correctness cost and makes
                // every successful carve small on correct classifications.
                if (radius > static_cast<uint64_t>(kappa / 4)) throw Exhausted();
                bool reverse = direction != 0;
                balls.get(root, static_cast<int>(radius), reverse, &active, ball);
                for (int v : ball) { budget_.use(); active[v] = 0; }
                const auto& begin = reverse ? a.in_begin : a.out_begin;
                const auto& ids = reverse ? a.in_edges : a.out_edges;
                for (int u : ball) {
                    budget_.use();
                    for (size_t j = begin[u]; j < begin[u + 1]; ++j) {
                        budget_.use();
                        size_t id = ids[j]; const Edge& e = g.edges[id];
                        int v = reverse ? e.u : e.v;
                        if (active[v]) cut[id] = 1;
                    }
                }
            }
        }
        return cut;
    }

    // Kosaraju with explicit stacks.  IDs are in SOURCE-TO-SINK topological
    // order, which is also used by fix_dag below.
    int components(const Graph& g, const Adjacency& a,
                   const std::vector<unsigned char>& cut, std::vector<int>& component) {
        std::vector<unsigned char> seen(g.n, 0);
        std::vector<int> order, stack;
        std::vector<size_t> cursor(g.n);
        order.reserve(g.n); stack.reserve(g.n);
        budget_.use(static_cast<uint64_t>(g.n) * 4);
        for (int root = 0; root < g.n; ++root) {
            budget_.use();
            if (seen[root]) continue;
            stack.push_back(root); seen[root] = 1; cursor[root] = a.out_begin[root];
            while (!stack.empty()) {
                budget_.use(); int u = stack.back();
                bool descended = false;
                while (cursor[u] < a.out_begin[u + 1]) {
                    budget_.use(); size_t id = a.out_edges[cursor[u]++];
                    int v = g.edges[id].v;
                    if (!cut[id] && !seen[v]) {
                        seen[v] = 1; cursor[v] = a.out_begin[v];
                        stack.push_back(v); descended = true; break;
                    }
                }
                if (!descended) { order.push_back(u); stack.pop_back(); }
            }
        }
        component.assign(g.n, -1); budget_.use(g.n);
        int count = 0;
        for (size_t j = order.size(); j > 0; --j) {
            budget_.use(); int root = order[j - 1];
            if (component[root] >= 0) continue;
            stack.push_back(root); component[root] = count;
            while (!stack.empty()) {
                budget_.use(); int u = stack.back(); stack.pop_back();
                for (size_t i = a.in_begin[u]; i < a.in_begin[u + 1]; ++i) {
                    budget_.use(); size_t id = a.in_edges[i]; int v = g.edges[id].u;
                    if (!cut[id] && component[v] < 0) {
                        component[v] = count; stack.push_back(v);
                    }
                }
            }
            ++count;
        }
        return count;
    }

    // BCF Algorithm 10.  phi+d is always the length of a real walk from the
    // all-zero super source.  A result is returned only when every relaxation
    // inequality holds.  The early lower-bound check is a sound negative-
    // cycle rejection, not a probabilistic decision.
    std::vector<Weight> lazy(const Graph& g, const Adjacency& a,
                             const std::vector<Weight>& phi) {
        std::vector<Weight> d(g.n), reduced(g.edges.size());
        std::vector<int> improved;
        improved.reserve(g.n);
        budget_.use(static_cast<uint64_t>(g.n) * 2 + g.edges.size());
        Weight min_edge = 0;
        for (size_t i = 0; i < g.edges.size(); ++i) {
            budget_.use(); const Edge& e = g.edges[i];
            reduced[i] = e.w + phi[e.u] - phi[e.v];
            if (e.w < min_edge) min_edge = e.w;
        }
        Weight simple_lower_bound = min_edge * std::max(0, g.n - 1);
        Heap heap(g.n, d, budget_);
        for (int v = 0; v < g.n; ++v) {
            budget_.use(); d[v] = -phi[v]; heap.decrease(v);
        }
        auto relax = [&](int u, size_t id) {
            budget_.use(); const Edge& e = g.edges[id];
            Weight candidate = d[u] + reduced[id];
            if (candidate < d[e.v]) {
                if (candidate + phi[e.v] < simple_lower_bound) throw Exhausted();
                d[e.v] = candidate; heap.decrease(e.v);
            }
        };
        while (!heap.empty()) {
            budget_.use(); improved.clear();
            while (!heap.empty()) {
                budget_.use(); int u = heap.pop(); improved.push_back(u);
                for (size_t j = a.out_begin[u]; j < a.out_begin[u + 1]; ++j) {
                    budget_.use(); size_t id = a.out_edges[j];
                    if (reduced[id] >= 0) relax(u, id);
                }
            }
            for (int u : improved) {
                budget_.use();
                for (size_t j = a.out_begin[u]; j < a.out_begin[u + 1]; ++j) {
                    budget_.use(); size_t id = a.out_edges[j];
                    if (reduced[id] < 0) relax(u, id);
                }
            }
        }
        for (int v = 0; v < g.n; ++v) { budget_.use(); d[v] += phi[v]; }
        return d;
    }

    std::vector<Weight> solve(const Graph& g, int kappa, bool known_strong = false) {
        budget_.use(static_cast<uint64_t>(g.n) + g.edges.size() + 1);
        bool has_negative = false;
        for (const Edge& e : g.edges) { budget_.use(); has_negative |= e.w < 0; }
        if (!has_negative) return std::vector<Weight>(g.n, 0);
        Adjacency a(g, budget_);
        std::vector<Weight> phi(g.n, 0); budget_.use(g.n);
        // A logarithmic kappa leaf costs O((m+n)log^2 n) with indexed heaps,
        // which is less than one classification level.  The shared cap still
        // protects every call on arbitrary/nonrestricted graphs.
        if (kappa <= 4 * global_log_ || g.n <= 48) return lazy(g, a, phi);
        std::vector<unsigned char> cut;
        std::vector<int> component;
        int count = 1;
        bool initial_scc_split = false;
        if (!known_strong) {
            // Split independent SCCs before sampling metric balls.  This
            // deterministic extra level occurs only at the root: every
            // later child is an SCC of an uncut subgraph, so its induced
            // original graph is already strongly connected.
            cut.assign(g.edges.size(), 0); budget_.use(g.edges.size());
            count = components(g, a, cut, component);
            initial_scc_split = count > 1;
        }
        if (!initial_scc_split) {
            kappa = certified_kappa(g, a, kappa);
            if (kappa <= 4 * global_log_) return lazy(g, a, phi);
            cut = decompose(g, a, kappa);
            count = components(g, a, cut, component);
        }
        std::vector<std::vector<int>> members(count);
        std::vector<Graph> children(count);
        std::vector<int> local(g.n);
        budget_.use(static_cast<uint64_t>(g.n) * 2 + static_cast<uint64_t>(count) * 2);
        for (int v = 0; v < g.n; ++v) {
            budget_.use(); int c = component[v];
            local[v] = static_cast<int>(members[c].size()); members[c].push_back(v);
        }
        for (int c = 0; c < count; ++c) {
            budget_.use(); children[c].n = static_cast<int>(members[c].size());
        }
        for (const Edge& e : g.edges) {
            budget_.use();
            if (component[e.u] == component[e.v])
                children[component[e.u]].edges.push_back({local[e.u], local[e.v], e.w});
        }
        for (int c = 0; c < count; ++c) {
            budget_.use(); int n_child = children[c].n;
            int next_kappa = initial_scc_split ||
                            static_cast<int64_t>(n_child) * 4 <= static_cast<int64_t>(g.n) * 3
                              ? kappa : kappa / 2;
            next_kappa = std::min(next_kappa, n_child);
            auto child_phi = solve(children[c], next_kappa, true);
            for (int j = 0; j < n_child; ++j) {
                budget_.use(); phi[members[c][j]] = child_phi[j];
            }
        }
        // BCF's FixDAGEdges (Lemma 26).  Shortest paths in the condensation
        // DAG give smaller potentials than the equally valid rank*M formula.
        std::vector<Weight> shift(count, 0); budget_.use(count);
        for (int c = 0; c < count; ++c) {
            budget_.use();
            for (int u : members[c]) {
                budget_.use();
                for (size_t j = a.out_begin[u]; j < a.out_begin[u + 1]; ++j) {
                    budget_.use(); size_t id = a.out_edges[j];
                    if (cut[id]) continue;
                    const Edge& e = g.edges[id]; int v_component = component[e.v];
                    if (v_component == c) continue;
                    if (v_component < c) throw Exhausted(); // protects the invariant
                    Weight candidate = shift[c] + e.w + phi[u] - phi[e.v];
                    if (candidate < shift[v_component]) shift[v_component] = candidate;
                }
            }
        }
        for (int v = 0; v < g.n; ++v) { budget_.use(); phi[v] += shift[component[v]]; }
        return lazy(g, a, phi);
    }

public:
    Solver(const Graph& g, uint64_t seed, unsigned __int128 work_limit)
        : budget_(work_limit), rng_(budget_, seed), global_log_(log_bound(g.n)) {}

    Solver(const Graph& g, uint64_t seed)
        // With indexed binary heaps, classification uses O(L^2(m+n)) work
        // per recursion level.  A good recursion has at most 6L levels.
        // Sparse hitting gives E eta <= 40L for each final LazyDijkstra.
        // Directly counting the loops above bounds the good-event expected
        // work by 2^18 (m+n+1)(L+1)^3.  Four times that bound, together with
        // the classification/radius union bound, gives success > 1/2.
        : budget_(static_cast<unsigned __int128>(1048576) *
                  (static_cast<unsigned __int128>(g.edges.size()) + g.n + 1) *
                  (log_bound(g.n) + 1) * (log_bound(g.n) + 1) * (log_bound(g.n) + 1)),
          rng_(budget_, seed), global_log_(log_bound(g.n)) {}

    bool run_quick(const Graph& g, std::vector<Weight>& answer) {
        try {
            Adjacency a(g, budget_);
            std::vector<Weight> zero(g.n, 0); budget_.use(g.n);
            auto phi = lazy(g, a, zero);
            for (const Edge& e : g.edges) {
                budget_.use(); if (e.w + phi[e.u] - phi[e.v] < 0) return false;
            }
            answer = std::move(phi); return true;
        } catch (const Exhausted&) {
            return false;
        }
    }

    bool run(const Graph& g, std::vector<Weight>& answer) {
        try {
            auto phi = solve(g, g.n);
            // This is the only accepting exit.  It is a deterministic
            // certificate, so unlucky random choices cannot affect answers.
            for (const Edge& e : g.edges) {
                budget_.use(); if (e.w + phi[e.u] - phi[e.v] < 0) return false;
            }
            answer = std::move(phi); return true;
        } catch (const Exhausted&) {
            return false;
        }
    }
};

} // namespace restricted_detail

inline bool restricted_potential(const Graph& g, std::vector<Weight>& phi, uint64_t seed) {
    if (g.n == 0) { phi.clear(); return true; }
    // Bounded speculation: derived scaling graphs very often need only a
    // few Dijkstra/Bellman--Ford phases.  This is NOT an unbounded SPFA escape
    // hatch.  On exhaustion it is discarded and the complete BCF attempt
    // starts with a fresh, independent budget and random stream.
    const unsigned __int128 l = restricted_detail::log_bound(g.n) + 1;
    const unsigned __int128 quick_work = static_cast<unsigned __int128>(4) *
        (static_cast<unsigned __int128>(g.edges.size()) + g.n + 1) * l;
    restricted_detail::Solver quick(g, seed, quick_work);
    if (quick.run_quick(g, phi)) return true;
    restricted_detail::Solver solver(g, seed);
    return solver.run(g, phi);
}

} // namespace guaranteed

#endif
