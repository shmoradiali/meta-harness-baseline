#ifndef NEGSSSP_ZERO_PARTITION_H
#define NEGSSSP_ZERO_PARTITION_H
#include "graph_types.h"
#include <vector>
// A complete exact-zero SCC partition of the source-reached graph under its
// fixed discovery-tree labels. Empty component means it was not materialized.
struct ZeroQuotientPartition {
    Vertex components=0;
    std::vector<Vertex> component,first,members;
};
#endif
