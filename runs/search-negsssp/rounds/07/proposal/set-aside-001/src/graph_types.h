#ifndef NEGSSSP_GRAPH_TYPES_H
#define NEGSSSP_GRAPH_TYPES_H
#include <cstdint>
#include <limits>
// n,m<=INT32_MAX in the input domain; IDs/counts/offsets and unsigned sentinel fit.
using Vertex=uint32_t;
inline constexpr Vertex NO_VERTEX=std::numeric_limits<Vertex>::max();
using Cost=int64_t;
using Work=unsigned __int128;
#endif
