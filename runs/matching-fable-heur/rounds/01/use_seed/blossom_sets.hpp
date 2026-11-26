// The per-vertex records of the matching algorithm and the union-find
// structure for the blossoms.
//
// The paper keeps "a union-find data structure for maintaining blossoms"
// (Section 4) and represents every blossom by its base (Section 3.1).  The
// structure below is the classical one with union by rank and path
// compression; in addition every block stores one distinguished element, the
// base of the blossom the block stands for.  Its parent and base fields live
// inside the vertex records.
//
// The data of a vertex is split into two records of half a cache line each:
// the fields that are needed whenever a vertex is added to a search structure
// or scanned ("hot"), and the fields that are needed only for vertices inside
// non-trivial blossoms ("cold").  See matching.hpp for the meaning of the
// fields.

#ifndef MCM_BLOSSOM_SETS_HPP
#define MCM_BLOSSOM_SETS_HPP

#include <cstdint>
#include <utility>

namespace mcm {

struct alignas(32) HotRecord {
  uint32_t adjBegin, adjEnd;  // the adjacency entries of the vertex
  int mate;                   // matching partner, or -1
  int par;   // Part I: born-odd vertex: the even vertex it was grown from
  int link;  // Part I: next vertex in the same bucket of the priority queue;
             // Part III: odd node: endpoint, outside the node, of the edge
             // that added the node to S
  int dParent, dBase;  // union-find fields of "dbase"
  int evt;             // Part III: eventime of a node of H
};

struct alignas(32) ColdRecord {
  int setParent, setBase;  // union-find fields of "base" during Part I and
                           // of b(.) during Part III
  int dNext;               // circular list of the block of dbase
  // a vertex that became even in a bridge-step of Part I:
  int lcpodd;    // its lcp_odd-value
  int brx, bry;  // the bridge; brx is the endpoint on the side of the vertex
                 // (brx is -1 for all other vertices)
  int mark;      // mark of the lock-step walks
  int b3u;       // Part III: node that became even in a blossom step: the
                 // endpoint, on the far side, of the edge that closed the
                 // blossom; -1 for all other nodes
};

// Union-find over the fields Parent and Base of an array of records.
template <class Record, int Record::*Parent, int Record::*Base>
class BlossomSets {
 public:
  explicit BlossomSets(Record* records = nullptr) : r_(records) {}

  // v becomes a block of its own with base v.
  void makeSet(int v) const {
    r_[v].*Parent = -1;
    r_[v].*Base = v;
  }

  // Is v a block of its own?  (A representative of rank zero has no other
  // members.)
  bool isSingleton(int v) const { return r_[v].*Parent == -1; }

  // Representative of the block of v, with path compression.
  int find(int v) const {
    int root = v;
    while (r_[root].*Parent >= 0) root = r_[root].*Parent;
    while (v != root) {
      const int p = r_[v].*Parent;
      r_[v].*Parent = root;
      v = p;
    }
    return root;
  }

  // Base of the block of v.
  int base(int v) const { return r_[find(v)].*Base; }

  // Base of the block with representative root.
  int baseOfRoot(int root) const { return r_[root].*Base; }
  void setBaseOfRoot(int root, int b) const { r_[root].*Base = b; }

  // Unite the blocks with the two distinct representatives ra and rb (union
  // by rank).  Returns the representative of the united block; its base has
  // to be set by the caller.
  int link(int ra, int rb) const {
    // The parent field of a representative holds -(rank + 1).
    const int ka = r_[ra].*Parent;
    const int kb = r_[rb].*Parent;
    if (ka > kb) {
      std::swap(ra, rb);  // ra is now the representative of larger rank
    } else if (ka == kb) {
      r_[ra].*Parent = ka - 1;
    }
    r_[rb].*Parent = ra;
    return ra;
  }

 private:
  Record* r_;
};

}  // namespace mcm

#endif  // MCM_BLOSSOM_SETS_HPP
