#ifndef NEGSSSP_GUARANTEED_H
#define NEGSSSP_GUARANTEED_H

// General, certificate-producing wrapper around the restricted BCF solver.
// This header deliberately has no Bellman--Ford/SPFA escape hatch.
#include "restricted.h"
#include <algorithm>
#include <cstdint>
#include <numeric>
#include <random>
#include <vector>

namespace guaranteed {

namespace wrapper_detail {

inline uint64_t mix_seed(uint64_t& x) {
    x += 0x9e3779b97f4a7c15ULL;
    uint64_t y = x;
    y = (y ^ (y >> 30)) * 0xbf58476d1ce4e5b9ULL;
    y = (y ^ (y >> 27)) * 0x94d049bb133111ebULL;
    return y ^ (y >> 31);
}

inline unsigned bit_length(Weight x) {
    unsigned b = 0;
    while (x > 0) { x >>= 1; ++b; }
    return b;
}

inline unsigned ceil_log2(uint64_t x) {
    unsigned b = 0;
    uint64_t p = 1;
    while (p < x) { p <<= 1; ++b; }
    return b;
}

inline Weight floor_div(const Weight& a, const Weight& positive_b) {
    Weight q = a / positive_b;
    if (a < 0 && a % positive_b != 0) --q;
    return q;
}

inline Weight ceil_div(const Weight& a, const Weight& positive_b) {
    Weight q = a / positive_b;
    if (a > 0 && a % positive_b != 0) ++q;
    return q;
}

inline bool feasible(const Graph& g, const std::vector<Weight>& p) {
    if (p.size() != static_cast<size_t>(g.n)) return false;
    for (const Edge& e : g.edges)
        if (e.w + p[e.u] - p[e.v] < 0) return false;
    return true;
}

// An indexed binary heap: even if the input has parallel arcs, its size is n,
// so Dijkstra's heap bound is log n, not log m.
struct NodeHeap {
    std::vector<Vertex> a, pos;
    const std::vector<Weight>& key;

    explicit NodeHeap(const std::vector<Weight>& d)
        : a(d.size()), pos(d.size()), key(d) {
        std::iota(a.begin(), a.end(), Vertex(0));
        std::iota(pos.begin(), pos.end(), Vertex(0));
        for (size_t i = a.size() / 2; i > 0; --i) down(i - 1);
    }
    bool less(Vertex x, Vertex y) const {
        return key[x] < key[y] || (key[x] == key[y] && x < y);
    }
    void swap_at(size_t i, size_t j) {
        std::swap(a[i], a[j]);
        pos[a[i]] = static_cast<Vertex>(i);
        pos[a[j]] = static_cast<Vertex>(j);
    }
    void down(size_t i) {
        for (;;) {
            if (i >= a.size() / 2) return;
            size_t c = 2 * i + 1;
            if (c + 1 < a.size() && less(a[c + 1], a[c])) ++c;
            if (!less(a[c], a[i])) return;
            swap_at(c, i); i = c;
        }
    }
    Vertex pop() {
        Vertex v = a.front();
        pos[v] = NO_VERTEX;
        if (a.size() == 1) { a.pop_back(); return v; }
        a[0] = a.back(); a.pop_back(); pos[a[0]] = 0; down(0);
        return v;
    }
    void decreased(Vertex v) {
        size_t i = static_cast<size_t>(pos[v]);
        while (i > 0) {
            size_t p = (i - 1) / 2;
            if (!less(a[i], a[p])) return;
            swap_at(i, p); i = p;
        }
    }
};

// A bounded one-sided oracle. True is accompanied by a feasible potential and
// is always correct. On a graph without negative cycles it returns true with
// probability at least 1/2; on a graph with a negative cycle it returns false.
// This is BCF Algorithms 3--4, with exact distance recovery by floor division.
inline bool no_negative_oracle(const Graph& g, std::vector<Weight>& answer,
                               uint64_t& random_state) {
    const Vertex n = g.n;
    if (n == 0) { answer.clear(); return true; }
    bool already_nonnegative = true;
    for (const Edge& e : g.edges)
        if (e.w < 0) { already_nonnegative = false; break; }
    if (already_nonnegative) { answer.assign(n, 0); return true; }

    Graph residual = g;
    const Weight factor = Weight(4) * n;
    Weight magnitude = 0;
    for (Edge& e : residual.edges) {
        e.w *= factor;
        if (-e.w > magnitude) magnitude = -e.w;
    }
    std::vector<Weight> accumulated(n, 0), h;
    const unsigned max_steps = 8 * (bit_length(magnitude) + 1) + 16;
    const unsigned retries = ceil_log2(uint64_t(16) * max_steps) + 1;
    Graph restricted; restricted.n = n;
    restricted.edges.resize(g.edges.size());

    unsigned steps = 0;
    while (magnitude > 3) {
        if (++steps > max_steps) return false;
        // All residual weights are strictly greater than -3*unit.
        const Weight unit = magnitude / 3 + 1;
        for (size_t j = 0; j < residual.edges.size(); ++j) {
            const Edge& e = residual.edges[j];
            restricted.edges[j] = {e.u, e.v, ceil_div(e.w, unit) + 1};
        }
        bool success = false;
        for (unsigned r = 0; r < retries; ++r) {
            if (restricted_potential(restricted, h, mix_seed(random_state)) &&
                feasible(restricted, h)) {
                success = true; break;
            }
        }
        if (!success) return false;

        // Normalize h <= 0. Thus accumulated <= 0, and the implicit zero
        // super-source's reduced arcs -accumulated[v] remain nonnegative.
        Weight largest = h[0];
        for (const Weight& x : h) if (x > largest) largest = x;
        for (Vertex v = 0; v < n; ++v) {
            h[v] -= largest;
            accumulated[v] += unit * h[v];
        }
        Weight next_magnitude = 0;
        for (Edge& e : residual.edges) {
            e.w += unit * (h[e.u] - h[e.v]);
            if (-e.w > next_magnitude) next_magnitude = -e.w;
        }
        // Feasibility of h implies this strict reduction; keep the test as
        // a certificate boundary rather than trusting an internal heuristic.
        if (next_magnitude >= magnitude) return false;
        magnitude = next_magnitude;
    }

    // Every negative residual edge has magnitude <= 3. A negative original
    // cycle would have residual total <= -4n, impossible on at most n arcs.
    // Dijkstra runs from a virtual zero-weight super-source. Its reweighted
    // arcs are -accumulated[v], hence these are the initial tentative labels.
    std::vector<size_t> first(static_cast<size_t>(n) + 1, 0);
    for (const Edge& e : residual.edges) ++first[static_cast<size_t>(e.u) + 1];
    for (Vertex v = 0; v < n; ++v) first[v + 1] += first[v];
    std::vector<size_t> at = first, arcs(g.edges.size());
    for (size_t j = 0; j < residual.edges.size(); ++j)
        arcs[at[residual.edges[j].u]++] = j;
    std::vector<Weight> dist(n);
    for (Vertex v = 0; v < n; ++v) dist[v] = -accumulated[v];
    NodeHeap heap(dist);
    while (!heap.a.empty()) {
        const Vertex u = heap.pop();
        for (size_t j = first[u]; j < first[u + 1]; ++j) {
            const Edge& e = residual.edges[arcs[j]];
            const Weight candidate = dist[u] + (e.w > 0 ? e.w : Weight(0));
            if (candidate < dist[e.v]) {
                if (heap.pos[e.v] == NO_VERTEX) return false;
                dist[e.v] = candidate;
                heap.decreased(e.v);
            }
        }
    }
    answer.resize(n);
    for (Vertex v = 0; v < n; ++v)
        answer[v] = floor_div(dist[v] + accumulated[v], factor);
    return feasible(g, answer);
}

// Extract one simple directed cycle of a subgraph described by edge indices.
inline std::vector<Vertex> extract_cycle(const Graph& g,
                                      const std::vector<size_t>& kept) {
    std::vector<size_t> first(static_cast<size_t>(g.n) + 1, 0);
    for (size_t j : kept) ++first[static_cast<size_t>(g.edges[j].u) + 1];
    for (Vertex v = 0; v < g.n; ++v) first[v + 1] += first[v];
    std::vector<size_t> at = first, arcs(kept.size());
    for (size_t j : kept) arcs[at[g.edges[j].u]++] = j;
    std::vector<unsigned char> color(g.n, 0);
    std::vector<size_t> next(g.n), incoming(g.n);
    std::vector<Vertex> stack;
    for (Vertex root = 0; root < g.n; ++root) {
        if (color[root]) continue;
        color[root] = 1; next[root] = first[root]; stack.push_back(root);
        while (!stack.empty()) {
            const Vertex u = stack.back();
            if (next[u] == first[u + 1]) {
                color[u] = 2; stack.pop_back(); continue;
            }
            const size_t j = arcs[next[u]++];
            const Vertex v = g.edges[j].v;
            if (!color[v]) {
                color[v] = 1; incoming[v] = j; next[v] = first[v];
                stack.push_back(v);
            } else if (color[v] == 1) {
                Weight total = g.edges[j].w;
                std::vector<Vertex> cycle;
                for (Vertex x = u; x != v; ) {
                    cycle.push_back(x);
                    const size_t p = incoming[x];
                    total += g.edges[p].w;
                    x = g.edges[p].u;
                }
                cycle.push_back(v);
                std::reverse(cycle.begin(), cycle.end());
                if (total < 0) return cycle;
                // The threshold algorithm should only produce negative
                // retained cycles; an unsuccessful randomized search is
                // rejected, never emitted as an answer.
                return {};
            }
        }
    }
    return {};
}

} // namespace wrapper_detail

// All vertices of g must be reachable from the requested original source;
// the caller removes unreachable vertices before entering this function.
// Return a feasible all-vertices potential, or set cycle to a reachable,
// original-negative simple directed cycle (0-based vertices, no repeated end).
inline std::vector<Weight> feasible_potential_or_cycle(const Graph& g,
                                                       std::vector<Vertex>& cycle) {
    using namespace wrapper_detail;
    cycle.clear();
    // Restricted calls draw fresh independent OS random words. The counter
    // below only supplies an XOR mask, not the entropy used by the algorithm.
    uint64_t random_state = 0x68d4e7f19421acb5ULL;
    std::vector<Weight> potential;
    for (;;) {
        if (no_negative_oracle(g, potential, random_state)) return potential;

        // BCF's threshold-to-cycle reduction, with a sharpened scaling:
        // q=n^2+1 suffices. The true threshold exceeds n, and after feasible
        // reweighting we keep edges <=n. A retained cycle C then satisfies
        // q*w(C) <= (n-threshold)*|C| <0.
        const Weight q = Weight(g.n) * g.n + 1;
        Graph base = g;
        Weight upper = 0;
        for (Edge& e : base.edges) {
            e.w *= q;
            if (-e.w > upper) upper = -e.w;
        }
        if (upper == 0) continue;
        Weight lower = -1;
        std::vector<Weight> upper_potential(g.n, 0);
        Graph shifted = base;
        const unsigned decisions = bit_length(upper) + 2;
        const unsigned attempts = ceil_log2(uint64_t(8) * decisions) + 1;
        while (upper - lower > 1) {
            const Weight middle = (upper + lower) / 2;
            for (size_t j = 0; j < base.edges.size(); ++j)
                shifted.edges[j].w = base.edges[j].w + middle;
            bool no_negative = false;
            for (unsigned a = 0; a < attempts; ++a) {
                if (no_negative_oracle(shifted, potential, random_state)) {
                    no_negative = true; break;
                }
            }
            if (no_negative) {
                upper = middle;
                upper_potential = potential;
            } else {
                lower = middle;
            }
        }
        std::vector<size_t> kept;
        kept.reserve(g.edges.size());
        for (size_t j = 0; j < g.edges.size(); ++j) {
            const Edge& e = base.edges[j];
            const Weight reduced = e.w + upper +
                                   upper_potential[e.u] - upper_potential[e.v];
            if (reduced >= 0 && reduced <= g.n) kept.push_back(j);
        }
        cycle = extract_cycle(g, kept);
        if (!cycle.empty()) return {};
        // With constant probability every binary-search decision was right;
        // then a retained negative cycle exists. Failed trials restart.
    }
}

} // namespace guaranteed

#endif
