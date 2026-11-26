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
#include <cstdint>
#include <limits>
#include <random>
#include <stdexcept>
#include <sys/random.h>
#include <utility>
#include <vector>
#include "weight.h"
#include "graph_types.h"

namespace guaranteed {

struct Edge { Vertex u, v; Weight w; };
struct Graph { Vertex n = 0; std::vector<Edge> edges; };

namespace restricted_detail {

struct Exhausted {};

struct Budget {
    unsigned __int128 left;
    explicit Budget(unsigned __int128 amount) : left(amount) {}
    inline void use(unsigned __int128 amount = 1) {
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

inline int log_bound(Vertex n) {
    Vertex x = std::max<Vertex>(n, 2);
    int l = 0;
    --x;
    do { ++l; x >>= 1; } while (x);
    return l;
}

// A genuine decrease-key heap: at most n keys, even with arbitrarily many
// parallel arcs.  Thus its logarithm is log n, not log m.  All heap loops,
// including comparisons and swaps, consume the shared budget.
class Heap {
    std::vector<Vertex> heap_, pos_;
    std::vector<Weight>& key_;
    Budget& budget_;
    inline bool less(Vertex a, Vertex b) {
        budget_.use();
        return key_[a] < key_[b] || (key_[a] == key_[b] && a < b);
    }
    inline void exchange(Vertex a, Vertex b) {
        budget_.use();
        std::swap(heap_[a], heap_[b]);
        pos_[heap_[a]] = a; pos_[heap_[b]] = b;
    }
public:
    Heap(Vertex n, std::vector<Weight>& key, Budget& budget)
        : pos_(n, NO_VERTEX), key_(key), budget_(budget) {
        budget_.use(static_cast<unsigned __int128>(n));
        heap_.reserve(n);
    }
    bool empty() const { return heap_.empty(); }
    void decrease(Vertex v) {
        budget_.use();
        Vertex i = pos_[v];
        if (i == NO_VERTEX) {
            i = static_cast<Vertex>(heap_.size());
            heap_.push_back(v); pos_[v] = i;
        }
        while (i) {
            budget_.use();
            Vertex p = (i - 1) >> 1;
            if (!less(heap_[i], heap_[p])) break;
            exchange(i, p); i = p;
        }
    }
    Vertex pop() {
        budget_.use();
        Vertex v = heap_[0], last = heap_.back();
        heap_.pop_back(); pos_[v] = NO_VERTEX;
        if (heap_.empty()) return v;
        heap_[0] = last; pos_[last] = 0;
        size_t i = 0;
        while (true) {
            budget_.use();
            if (i >= heap_.size() / 2) break;
            size_t a = i * 2 + 1;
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
        budget.use(static_cast<unsigned __int128>(g.n) * 4 + 2);
        for (const Edge& e : g.edges) {
            budget.use(); ++out_begin[e.u + 1]; ++in_begin[e.v + 1];
        }
        for (Vertex v = 0; v < g.n; ++v) {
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
            budget_.use(static_cast<unsigned __int128>(g.n) * 2);
        }
        void get(Vertex source, Vertex radius, bool reverse,
                 const std::vector<unsigned char>* active, std::vector<Vertex>& vertices) {
            budget_.use();
            ++epoch_;
            if (epoch_ == 0) {
                // Wide graphs may make more than 2^64 ball calls.  Resetting
                // on wrap preserves epochs and is charged to the same cap.
                budget_.use(g_.n);
                std::fill(seen_.begin(), seen_.end(), uint64_t(0));
                epoch_ = 1;
            }
            vertices.clear();
            dist_[source] = 0; seen_[source] = epoch_; heap_.decrease(source);
            const auto& begin = reverse ? a_.in_begin : a_.out_begin;
            const auto& ids = reverse ? a_.in_edges : a_.out_edges;
            while (!heap_.empty()) {
                budget_.use();
                Vertex u = heap_.pop(); vertices.push_back(u);
                for (size_t j = begin[u]; j < begin[u + 1]; ++j) {
                    budget_.use();
                    const Edge& e = g_.edges[ids[j]];
                    Vertex v = reverse ? e.u : e.v;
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
        const Weight& distance(Vertex v) const { return dist_[v]; }
    };

    // A measured diameter bound can be much smaller than the vertex count
    // in a restricted strongly connected graph.  For a pivot r, let A be
    // max_v dist(r,v) and B=max_v dist(v,r), in max(w,0). Each ordered pair
    // has a return walk through r of weight at most A+B. Closing a
    // nonpositive path with >A+B negative arcs gives cycle mean below 1.
    // Thus kappa <= A+B.  The two searches are truncated: if they cannot
    // certify an improvement, the inherited bound is left unchanged.
    Vertex certified_kappa(const Graph& g, const Adjacency& a, Vertex kappa) {
        Balls balls(g, a, budget_);
        std::vector<Vertex> visited; visited.reserve(g.n);
        budget_.use(g.n);
        balls.get(0, kappa - 1, false, nullptr, visited);
        if (visited.size() != static_cast<size_t>(g.n)) return kappa;
        const Vertex outward = balls.distance(visited.back()).convert_to<Vertex>();
        balls.get(0, kappa - outward - 1, true, nullptr, visited);
        if (visited.size() != static_cast<size_t>(g.n)) return kappa;
        const Vertex inward = balls.distance(visited.back()).convert_to<Vertex>();
        return outward + inward; // Strictly less than the inherited kappa.
    }

    // Exact integer analogue of geometric ball radii.  For q>0 let
    // G~Geom(1/2), J uniform on [0,q-1], and R=q*G+J.  The conditional
    // hazard at every integer radius is <=1/q.  Here q=floor(kappa/(20L)),
    // so it is <=40L/kappa.  Reject G>=5L before arithmetic on a large G:
    // that event has probability 2^(-5L), and every accepted R<5L*q<=kappa/4.
    // q=0 means kappa<=20L: radius zero then cuts at most kappa positive
    // arcs of any nonpositive shortest path.  No floating point is used.
    unsigned __int128 sample_radius(Vertex q, Vertex tail_limit) {
        budget_.use();
        if (q == 0) return 0;
        Vertex geometric = 0;
        for (;;) {
            budget_.use();
            const uint64_t word = rng_();
            const unsigned zeros = word == 0 ? 64 : __builtin_ctzll(word);
            if (static_cast<Vertex>(zeros) >= tail_limit - geometric)
                throw Exhausted();
            geometric += zeros;
            if (word != 0) break;
        }
        std::uniform_int_distribution<Vertex> offset(0, q - 1);
        return static_cast<unsigned __int128>(q) * geometric + offset(rng_);
    }

    std::vector<unsigned char> decompose(const Graph& g, const Adjacency& a, Vertex kappa) {
        const Vertex n = g.n;
        // Hoeffding at additive error 1/8: 2 exp(-k/32).  A single global
        // logarithm makes the union bound valid over the entire recursion.
        int sample_count = 320 * global_log_;
        bool exact = n <= static_cast<Vertex>(sample_count);
        if (exact) sample_count = static_cast<int>(n);
        std::vector<Vertex> out_count(n, 0), in_count(n, 0), ball;
        ball.reserve(n);
        budget_.use(static_cast<unsigned __int128>(n) * 3);
        Balls balls(g, a, budget_);
        std::uniform_int_distribution<Vertex> uniform(0, n - 1);
        for (int direction = 0; direction != 2; ++direction) {
            auto& count = direction == 0 ? out_count : in_count;
            for (int i = 0; i < sample_count; ++i) {
                budget_.use();
                Vertex root = exact ? static_cast<Vertex>(i) : uniform(rng_);
                // To estimate out-balls, grow reverse balls, and vice versa.
                balls.get(root, kappa / 4, direction == 0, nullptr, ball);
                for (Vertex v : ball) { budget_.use(); ++count[v]; }
            }
        }
        std::vector<unsigned char> cut(g.edges.size(), 0), active(n, 1);
        budget_.use(static_cast<unsigned __int128>(g.edges.size()) + n);
        const Vertex radius_scale = Vertex(20) * static_cast<Vertex>(global_log_);
        const Vertex block_width = kappa <= radius_scale ? 0 : kappa / radius_scale;
        const Vertex tail_limit = Vertex(5) * static_cast<Vertex>(global_log_);
        for (int direction = 0; direction != 2; ++direction) {
            auto& count = direction == 0 ? out_count : in_count;
            for (Vertex root = 0; root < n; ++root) {
                budget_.use();
                if (!active[root] || static_cast<unsigned __int128>(count[root]) * 8 >
                                         static_cast<unsigned __int128>(sample_count) * 5) continue;
                const unsigned __int128 radius = sample_radius(block_width, tail_limit);
                // This redundant certificate also precedes the conversion
                // back to a native vertex/radius word.
                if (radius > kappa / 4) throw Exhausted();
                bool reverse = direction != 0;
                balls.get(root, static_cast<Vertex>(radius), reverse, &active, ball);
                for (Vertex v : ball) { budget_.use(); active[v] = 0; }
                const auto& begin = reverse ? a.in_begin : a.out_begin;
                const auto& ids = reverse ? a.in_edges : a.out_edges;
                for (Vertex u : ball) {
                    budget_.use();
                    for (size_t j = begin[u]; j < begin[u + 1]; ++j) {
                        budget_.use();
                        size_t id = ids[j]; const Edge& e = g.edges[id];
                        Vertex v = reverse ? e.u : e.v;
                        if (active[v]) cut[id] = 1;
                    }
                }
            }
        }
        return cut;
    }

    // Kosaraju with explicit stacks.  IDs are in SOURCE-TO-SINK topological
    // order, which is also used by fix_dag below.
    Vertex components(const Graph& g, const Adjacency& a,
                   const std::vector<unsigned char>& cut, std::vector<Vertex>& component) {
        std::vector<unsigned char> seen(g.n, 0);
        std::vector<Vertex> order, stack;
        std::vector<size_t> cursor(g.n);
        order.reserve(g.n); stack.reserve(g.n);
        budget_.use(static_cast<unsigned __int128>(g.n) * 4);
        for (Vertex root = 0; root < g.n; ++root) {
            budget_.use();
            if (seen[root]) continue;
            stack.push_back(root); seen[root] = 1; cursor[root] = a.out_begin[root];
            while (!stack.empty()) {
                budget_.use(); Vertex u = stack.back();
                bool descended = false;
                while (cursor[u] < a.out_begin[u + 1]) {
                    budget_.use(); size_t id = a.out_edges[cursor[u]++];
                    Vertex v = g.edges[id].v;
                    if (!cut[id] && !seen[v]) {
                        seen[v] = 1; cursor[v] = a.out_begin[v];
                        stack.push_back(v); descended = true; break;
                    }
                }
                if (!descended) { order.push_back(u); stack.pop_back(); }
            }
        }
        component.assign(g.n, NO_VERTEX); budget_.use(g.n);
        Vertex count = 0;
        for (size_t j = order.size(); j > 0; --j) {
            budget_.use(); Vertex root = order[j - 1];
            if (component[root] != NO_VERTEX) continue;
            stack.push_back(root); component[root] = count;
            while (!stack.empty()) {
                budget_.use(); Vertex u = stack.back(); stack.pop_back();
                for (size_t i = a.in_begin[u]; i < a.in_begin[u + 1]; ++i) {
                    budget_.use(); size_t id = a.in_edges[i]; Vertex v = g.edges[id].u;
                    if (!cut[id] && component[v] == NO_VERTEX) {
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
        std::vector<Vertex> improved;
        improved.reserve(g.n);
        budget_.use(static_cast<unsigned __int128>(g.n) * 2 + g.edges.size());
        Weight min_edge = 0;
        for (size_t i = 0; i < g.edges.size(); ++i) {
            budget_.use(); const Edge& e = g.edges[i];
            reduced[i] = e.w + phi[e.u] - phi[e.v];
            if (e.w < min_edge) min_edge = e.w;
        }
        Weight simple_lower_bound = min_edge * (std::max<Vertex>(g.n, 1) - 1);
        Heap heap(g.n, d, budget_);
        for (Vertex v = 0; v < g.n; ++v) {
            budget_.use(); d[v] = -phi[v]; heap.decrease(v);
        }
        auto relax = [&](Vertex u, size_t id) {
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
                budget_.use(); Vertex u = heap.pop(); improved.push_back(u);
                for (size_t j = a.out_begin[u]; j < a.out_begin[u + 1]; ++j) {
                    budget_.use(); size_t id = a.out_edges[j];
                    if (reduced[id] >= 0) relax(u, id);
                }
            }
            for (Vertex u : improved) {
                budget_.use();
                for (size_t j = a.out_begin[u]; j < a.out_begin[u + 1]; ++j) {
                    budget_.use(); size_t id = a.out_edges[j];
                    if (reduced[id] < 0) relax(u, id);
                }
            }
        }
        for (Vertex v = 0; v < g.n; ++v) { budget_.use(); d[v] += phi[v]; }
        return d;
    }

    std::vector<Weight> solve(const Graph& g, Vertex kappa, bool known_strong = false) {
        budget_.use(static_cast<unsigned __int128>(g.n) + g.edges.size() + 1);
        bool has_negative = false;
        for (const Edge& e : g.edges) { budget_.use(); has_negative |= e.w < 0; }
        if (!has_negative) return std::vector<Weight>(g.n, 0);
        Adjacency a(g, budget_);
        std::vector<Weight> phi(g.n, 0); budget_.use(g.n);
        // A logarithmic kappa leaf costs O((m+n)log^2 n) with indexed heaps,
        // which is less than one classification level.  The shared cap still
        // protects every call on arbitrary/nonrestricted graphs.
        if (kappa <= Vertex(4) * static_cast<Vertex>(global_log_) || g.n <= 48)
            return lazy(g, a, phi);
        std::vector<unsigned char> cut;
        std::vector<Vertex> component;
        Vertex count = 1;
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
            if (kappa <= Vertex(4) * static_cast<Vertex>(global_log_))
                return lazy(g, a, phi);
            cut = decompose(g, a, kappa);
            count = components(g, a, cut, component);
        }
        std::vector<std::vector<Vertex>> members(count);
        std::vector<Graph> children(count);
        std::vector<Vertex> local(g.n);
        budget_.use(static_cast<unsigned __int128>(g.n) * 2 + static_cast<unsigned __int128>(count) * 2);
        for (Vertex v = 0; v < g.n; ++v) {
            budget_.use(); Vertex c = component[v];
            local[v] = static_cast<Vertex>(members[c].size()); members[c].push_back(v);
        }
        for (Vertex c = 0; c < count; ++c) {
            budget_.use(); children[c].n = static_cast<Vertex>(members[c].size());
        }
        for (const Edge& e : g.edges) {
            budget_.use();
            if (component[e.u] == component[e.v])
                children[component[e.u]].edges.push_back({local[e.u], local[e.v], e.w});
        }
        for (Vertex c = 0; c < count; ++c) {
            budget_.use(); Vertex n_child = children[c].n;
            Vertex next_kappa = initial_scc_split ||
                            static_cast<unsigned __int128>(n_child) * 4 <= static_cast<unsigned __int128>(g.n) * 3
                              ? kappa : kappa / 2;
            next_kappa = std::min(next_kappa, n_child);
            auto child_phi = solve(children[c], next_kappa, true);
            for (Vertex j = 0; j < n_child; ++j) {
                budget_.use(); phi[members[c][j]] = child_phi[j];
            }
        }
        // BCF's FixDAGEdges (Lemma 26).  Shortest paths in the condensation
        // DAG give smaller potentials than the equally valid rank*M formula.
        std::vector<Weight> shift(count, 0); budget_.use(count);
        for (Vertex c = 0; c < count; ++c) {
            budget_.use();
            for (Vertex u : members[c]) {
                budget_.use();
                for (size_t j = a.out_begin[u]; j < a.out_begin[u + 1]; ++j) {
                    budget_.use(); size_t id = a.out_edges[j];
                    if (cut[id]) continue;
                    const Edge& e = g.edges[id]; Vertex v_component = component[e.v];
                    if (v_component == c) continue;
                    if (v_component < c) throw Exhausted(); // protects the invariant
                    Weight candidate = shift[c] + e.w + phi[u] - phi[e.v];
                    if (candidate < shift[v_component]) shift[v_component] = candidate;
                }
            }
        }
        for (Vertex v = 0; v < g.n; ++v) { budget_.use(); phi[v] += shift[component[v]]; }
        return lazy(g, a, phi);
    }

public:
    Solver(const Graph& g, uint64_t seed, unsigned __int128 work_limit)
        : budget_(work_limit), rng_(budget_, seed), global_log_(log_bound(g.n)) {}

    Solver(const Graph& g, uint64_t seed)
        // With indexed binary heaps, classification uses O(L^2(m+n)) work
        // per recursion level. A good recursion has at most 6(L+1) levels.
        // Exact block radii give E eta <= 80L for final LazyDijkstra.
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
