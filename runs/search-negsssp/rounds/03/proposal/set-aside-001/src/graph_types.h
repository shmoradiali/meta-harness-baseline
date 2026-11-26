#ifndef NEGSSSP_GRAPH_TYPES_H
#define NEGSSSP_GRAPH_TYPES_H
#include <cstddef>
#include <cstdint>
#include <limits>

// Vertex counts, vertex IDs, component IDs, heap positions and arc offsets
// use the native address-sized unsigned type throughout. No signed32 index
// or signed sentinel is used. External DIMACS counts/labels use Natural;
// these native indices refer only to range-checked stored/compressed vertices.
using Vertex = std::size_t;
static_assert(sizeof(Vertex) == sizeof(uint64_t), "solver requires a native 64-bit address space");
inline constexpr Vertex NO_VERTEX = std::numeric_limits<Vertex>::max();
using Cost = __int128;
using Work = unsigned __int128;
#endif
