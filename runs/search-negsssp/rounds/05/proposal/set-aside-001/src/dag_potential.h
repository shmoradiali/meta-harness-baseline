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
// Counterexample-guided monotone cutoffs: begin with all negative arcs.
// After a DAG potential fails a full all-arc feasibility scan, retain arcs up
// to the maximum original weight among violated constraints. Such a violating
// arc was not retained, so every new cutoff strictly increases. Each step
// incorporates all currently violated inequalities, not just the lightest. Once a retained
// candidate has a directed cycle, every later monotone candidate also cycles:
// return failure immediately except that an all-negative cycle is an answer.
// Four attempts are charged unconditionally as O(m+n), including full scans.
template<class Graph>
bool certified_dag_potential(const Graph& g, const std::vector<Vertex>& reachable,
                             std::vector<Cost>& phi, std::vector<Vertex>& cycle) {
    cycle.clear();
    int64_t keep_at_most=-1;
    std::vector<Vertex> indegree(g.n);
    std::vector<Vertex> order;
    order.reserve(reachable.size());
    for (int attempt = 0; attempt < 4; ++attempt) {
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
                // With n<=INT32_MAX this sum has magnitude below 2^62.
                const Cost candidate = phi[u] + Cost(e.w);
                if (candidate < phi[e.to]) phi[e.to] = candidate;
                if (--indegree[e.to] == 0) order.push_back(e.to);
            }
        }
        if (order.size() != reachable.size()) {
            if (attempt != 0) return false;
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
        int64_t next_cutoff=std::numeric_limits<int64_t>::lowest();
        for (Vertex u : reachable) {
            for (Vertex j = g.first[u]; j < g.first[u + 1]; ++j) {
                const auto& e = g.arcs[j];
                if (__int128(e.w) + phi[u] - phi[e.to] < 0) {
                    feasible=false;
                    next_cutoff=std::max(next_cutoff,int64_t(e.w));
                }
            }
        }
        if (feasible) return true;
        keep_at_most=next_cutoff;
    }
    return false;
}

#endif
