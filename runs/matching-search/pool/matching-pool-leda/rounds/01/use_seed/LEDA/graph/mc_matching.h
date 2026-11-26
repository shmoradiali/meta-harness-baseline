// Stand-in for LEDA's <LEDA/graph/mc_matching.h>: the declarations of LEDA 7.0's maximum cardinality
// matching (_mc_matching.c), on leda_shim.h. heur 0 starts from the empty matching, heur 1 from a
// greedy one (the edges in creation order, each taken if both endpoints are free).
#pragma once
#include "../../leda_shim.h"

namespace leda {
list<edge> MAX_CARD_MATCHING(const graph& G, node_array<int>& OSC, int heur = 0);
list<edge> MAX_CARD_MATCHING(const graph& G, node_array<int>& OSC, const list<edge>& M0);
list<edge> MAX_CARD_MATCHING(const graph& G, int heur = 0);
bool CHECK_MAX_CARD_MATCHING(const graph& G, const list<edge>& M, const node_array<int>& OSC);
}  // namespace leda
