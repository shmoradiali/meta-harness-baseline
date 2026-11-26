#ifndef NEGSSSP_DAG_POTENTIAL_H
#define NEGSSSP_DAG_POTENTIAL_H

#include "graph_types.h"
#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <limits>
#include <vector>

// A certificate-producing sparse-structure fast path.  For a constant number
// of weight cutoffs, retain just the low-weight arcs.  If the retained graph
// is a DAG, shortest paths from an implicit zero super-source give a potential
// in linear time.  Accept it ONLY if every original arc is nonnegative after
// reweighting.  True returns either this checked potential (cycle empty) or
// a real, strictly negative cycle (cycle nonempty).  Discarded arcs are never
// assumed irrelevant; if no certificate is found the procedure returns false.
//
// Candidate cutoffs depend only on measured arc weights, not on vertex labels,
// graph size, an instance name, or a presumed graph family:
//   (1) strictly negative arcs, (2) nonpositive arcs,
//   (3) arcs at most half the largest positive weight, and
//   (4) all except maximum-weight arcs (when that maximum is positive).
// If the strictly negative graph is cyclic, its cycle is itself a checked
// negative-cycle certificate: every one of its actual arc lengths is <0.
// There are at most four O(m+n) attempts, including failed attempts.  Parallel
// arcs, zero arcs, self-loops, and source-unreachable vertices are supported.
// Graph needs .n, .first[u], and .arcs[j].{to,w}; reachable is forward-closed.
template<class Graph>
bool certified_dag_potential(const Graph& g, const std::vector<Vertex>& reachable,
                             std::vector<__int128>& phi, std::vector<Vertex>& cycle) {
    cycle.clear();
    int64_t maximum = std::numeric_limits<int64_t>::lowest();
    for (Vertex u : reachable)
        for (Vertex j = g.first[u]; j < g.first[u + 1]; ++j)
            maximum = std::max(maximum, int64_t(g.arcs[j].w));

    int64_t cutoff[4] = {-1, 0, 0, 0};
    int attempts = maximum >= 0 ? 2 : 1;
    if (maximum > 1) {
        cutoff[attempts++] = maximum / 2;
        if (cutoff[attempts - 1] != maximum - 1) cutoff[attempts++] = maximum - 1;
    }
    // If every arc is negative, <=0 and <0 are the same retained graph.

    std::vector<Vertex> indegree(g.n);
    std::vector<Vertex> order;
    order.reserve(reachable.size());
    for (int attempt = 0; attempt < attempts; ++attempt) {
        const int64_t keep_at_most = cutoff[attempt];
        std::fill(indegree.begin(), indegree.end(), Vertex(0));
        phi.assign(g.n, 0);
        order.clear();
        for (Vertex u : reachable)
            for (Vertex j = g.first[u]; j < g.first[u + 1]; ++j) {
                const auto& e = g.arcs[j];
                if (int64_t(e.w) <= keep_at_most) ++indegree[e.to];
            }
        for (Vertex u : reachable) if (indegree[u] == 0) order.push_back(u);
        for (Vertex at = 0; at < order.size(); ++at) {
            const Vertex u = order[at];
            for (Vertex j = g.first[u]; j < g.first[u + 1]; ++j) {
                const auto& e = g.arcs[j];
                if (int64_t(e.w) > keep_at_most) continue;
                // Each label is the weight of a simple retained-DAG path.
                // With signed32 arc weights and size_t-indexed n, this sum
                // has magnitude at most (n-1)*2^31 <2^95 on a64-bit machine.
                const __int128 candidate = phi[u] + __int128(e.w);
                if (candidate < phi[e.to]) phi[e.to] = candidate;
                if (--indegree[e.to] == 0) order.push_back(e.to);
            }
        }
        if (order.size() != reachable.size()) {
            if (attempt != 0) continue;
            // In the residual negative graph each surviving vertex has an
            // incoming residual negative arc. Following one such predecessor
            // per vertex must reach a directed cycle. Unlike a cycle in the
            // <=0 graph, this one has strictly negative total length.
            std::vector<Vertex> predecessor(g.n, NO_VERTEX);
            Vertex root = NO_VERTEX;
            for (Vertex u : reachable) {
                if (!indegree[u]) continue;
                root = u;
                for (Vertex j = g.first[u]; j < g.first[u + 1]; ++j) {
                    const auto& e = g.arcs[j];
                    if (e.w < 0 && indegree[e.to]) predecessor[e.to] = u;
                }
            }
            Vertex v = root;
            for (Vertex i = 0; i < reachable.size(); ++i) v = predecessor[v];
            const Vertex start = v;
            do { cycle.push_back(v); v = predecessor[v]; } while (v != start);
            std::reverse(cycle.begin(), cycle.end());
            return true;
        }
        bool feasible = true;
        for (Vertex u : reachable) {
            for (Vertex j = g.first[u]; j < g.first[u + 1]; ++j) {
                const auto& e = g.arcs[j];
                if (__int128(e.w) + phi[u] - phi[e.to] < 0) {
                    feasible = false; break;
                }
            }
            if (!feasible) break;
        }
        if (feasible) return true;
    }
    return false;
}

#endif
