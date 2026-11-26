// Maximum cardinality matching in general graphs.
//
// Implementation of the algorithm of
//
//   K. Mehlhorn, R. Nobahari:
//   "Gabow's O(sqrt(n) m) Maximum Cardinality Matching Algorithm, Revisited".
//
// The matching starts empty.  Every iteration consists of
//
//   Part I   (Section 2, Figure 4)  -- grow the search structures phase by
//            phase (growth-steps and bridge-steps scheduled by lcp-values)
//            until a bridge connects two different search structures; this
//            happens in the breakthrough phase Delta and the shortest
//            augmenting paths (saps) have length 2*Delta - 1;
//   Part II  (Section 3.1)          -- go back to the beginning of the
//            breakthrough phase: this defines the graph H (maximal blossoms
//            contracted, only the edges that "could have been added");
//   Part III (Section 3.2, Figure 7) -- depth-first search in H for a maximal
//            set of disjoint augmenting paths, lifting of the paths to G and
//            augmentation.
//
// The iterations stop when Part I finds no augmenting path.
//
// See NOTES.md for the map from the code to the paper.
//
// This copy adds the two heuristics of the authors' implementations on the
// paper's companion page (useAuthorsHeuristics below): a greedy initial
// matching, and a switch from the iterations to one augmenting-path search
// per free vertex near the end.  Without useAuthorsHeuristics the Matcher
// runs exactly the paper's algorithm.

#ifndef MCM_MATCHING_HPP
#define MCM_MATCHING_HPP

#include <cstdint>
#include <utility>
#include <vector>

#include "blossom_sets.hpp"
#include "huge_pages.hpp"

namespace mcm {

class Matcher {
 public:
  // The graph is given in compressed adjacency form: the neighbours of vertex
  // v (0 <= v < n) are adj[off[v]] .. adj[off[v+1]-1].  Every edge appears in
  // the lists of both endpoints; parallel edges are allowed, self-loops are
  // not.  adj must outlive the Matcher.  Wherever the paper says "for each
  // free vertex", the vertices are taken in the order 0, 1, ..., n-1.
  Matcher(int n, const uint32_t* off, const int* adj);
  Matcher(const Matcher&) = delete;
  Matcher& operator=(const Matcher&) = delete;

  struct IterationInfo {
    int delta;        // breakthrough phase; the saps have length 2*delta-1
    long long paths;  // number of augmenting paths found by Part III
  };

  // Compute a maximum matching.  With maxIterations >= 0 at most that many
  // iterations are executed; the function returns true if the matching is
  // maximum and false if there may be more to do (run can then be called
  // again).
  bool run(long long maxIterations = -1);

  // ---- the heuristics of the authors' implementations ----------------------
  // Not part of the paper's algorithm.  They are those of solve() in
  // GabowRevised.h on the paper's companion page, with its default arguments
  // heur = true and heur_factor = 1:
  //   1. the run starts from the matching given by mate (main.cpp passes a
  //      greedy matching: the edges in the order of the input, each taken if
  //      both endpoints are still free);
  //   2. before every iteration the run tests
  //        iteration > 0.5 * factor * (maxSize - size()),
  //      where iteration counts the iterations from 1, this one included, and
  //      maxSize = min(nodes / 2, 2 * size of the start matching) (nodes: the
  //      number of nodes of the graph, isolated ones included).  When the
  //      test holds, the run leaves the iterations: from every free vertex in
  //      turn, one depth-first search with blossom shrinking looks for an
  //      augmenting path and augments it (finishWithSingleSearches).
  // Call it before run(), on a Matcher that has not run yet.
  void useAuthorsHeuristics(const std::vector<int>& mate, long long nodes,
                            double factor);
  // Size of the start matching (0 without the heuristics).
  long long startSize() const { return startSize_; }
  // The iteration before which the run switched to the single searches
  // (0: it did not switch), the searches made and the paths they augmented.
  long long switchIteration() const { return switchIteration_; }
  long long singleSearches() const { return singleSearches_; }
  long long singleAugmentations() const { return singleAugmentations_; }

  // The state of the algorithm between two iterations.  It allows to
  // continue a run in a Matcher that stores the same graph with the vertices
  // in other positions (main.cpp uses this to improve the memory layout
  // after the first iterations).  Vertex v of the Matcher that took the
  // snapshot is vertex position[v] of the Matcher that restores it (the same
  // vertex if position is null); the order of the free vertices is kept.
  struct Snapshot {
    std::vector<int> mate;
    std::vector<int> free;
    long long matched;
    bool freeFreeEdges;
    std::vector<IterationInfo> iterations;
    unsigned long long edgeAccesses;
    // the heuristics (useAuthorsHeuristics)
    long long heurMaxSize;
    double heurFactor;
    long long startSize;
  };
  void snapshot(Snapshot& s) const;
  void restore(const Snapshot& s, const int* position);

  // mate(v) = matching partner of v, or -1 if v is free.
  int mate(int v) const { return hot_[v].mate; }
  // Number of edges of the matching.
  long long size() const { return matched_; }

  // ---- information about the run -----------------------------------------
  const std::vector<IterationInfo>& iterations() const { return iterations_; }
  // Number of adjacency entries looked at.
  unsigned long long edgeAccesses() const { return edgeAccesses_; }

#ifdef MCM_CHECK
  // ---- test builds only (-DMCM_CHECK) --------------------------------------
  // Start from the given matching instead of the empty one, so that the
  // tests can put Parts I-III into situations with long augmenting paths.
  // The solver never does this: it is not compiled into it.
  void setMatchingForTest(const std::vector<int>& mate);
  // How often the interesting branches of the algorithm were taken.
  struct Coverage {
    long long part1Blossoms = 0;        // bridge-steps that formed a blossom
    long long part1NestedBlossoms = 0;  // ... around an older blossom
    long long part1Reverted = 0;        // vertices made odd again by Part II
    long long part1Ungrown = 0;         // vertices made unlabeled by Part II
    long long part3GrowSteps = 0;
    long long part3BlossomSteps = 0;
    long long part3BlossomNodes = 0;  // nodes that became even in them
    long long part3BigNodes = 0;      // non-trivial maximal blossoms scanned
    long long liftBornOdd = 0;        // liftInBlossom through a bridge
    long long liftBornEven = 0;
    long long pathBlossomEdges = 0;  // addPath through a blossom of Part III
    // the single searches of the authors' heuristic
    long long singleBlossomSteps = 0;   // blossom steps
    long long singlePathBlossoms = 0;   // collectPath through a blossom
    long long singleFailedSearches = 0;
  };
  Coverage coverage;
  // The counters for the marks of the lock-step walks and for the eventimes
  // start again from zero when they reach this value (the largest int in the
  // solver).  The tests use small values to exercise that.
  int counterLimitForTest = 2147483647;
#endif

  // ---- hooks and accessors for the tests -----------------------------------
  // The hooks are called (if set) at the breakthrough before Part II, after
  // Part II, and after the augmentation of an iteration.
  void (*hookAfterPart1)(const Matcher&, void*) = nullptr;
  void (*hookAfterPart2)(const Matcher&, void*) = nullptr;
  void (*hookAfterIteration)(const Matcher&, void*) = nullptr;
  void* hookArg = nullptr;

  int n() const { return n_; }
  int delta() const { return delta_; }
  bool isUnlabeled(int v) const { return lab_[v] == kUnlabeled; }
  bool isOdd(int v) const { return lab_[v] < kUnlabeled; }
  bool isEven(int v) const { return lab_[v] >= 0; }
  // lcp(v), valid if isEven(v)
  int lcp(int v) const { return lab_[v]; }
  // v is odd, or was odd before it became even in a bridge-step
  bool bornOdd(int v) const {
    return isOdd(v) || (isEven(v) && cold_[v].brx != kNil);
  }
  // lcp_odd(v), valid if bornOdd(v)
  int lcpOdd(int v) const {
    return isOdd(v) ? lcpOddOfLabel(lab_[v]) : cold_[v].lcpodd;
  }
  // base of the blossom that contained v at the beginning of the current
  // phase ("dbase")
  int delayedBase(int v) const { return dbase_.base(v); }
  const std::vector<std::pair<int, int>>& augmentingEdges() const {
    return aug_;
  }
  const std::vector<long long>& pathEdgeCounts() const { return pathSizes_; }

 private:
  static constexpr int kNil = -1;

  // ---- the graph and the matching ------------------------------------------
  int n_;
  const int* adj_;
  // The records of the vertices (blossom_sets.hpp).  They are reached
  // through plain pointers into the arrays, so that the debug information
  // attributes the accesses to the lines of the algorithm (and not to the
  // access function of std::vector) when the solver is profiled.
  std::vector<HotRecord, HugePageAllocator<HotRecord>> hotStore_;
  std::vector<ColdRecord, HugePageAllocator<ColdRecord>> coldStore_;
  HotRecord* hot_;    // adjacency ranges, mates, and more
  ColdRecord* cold_;  // see blossom_sets.hpp
  long long matched_;
  std::vector<int> free_;  // the free vertices, in increasing order (or in
                           // the order of a restored snapshot)

  // ---- labels --------------------------------------------------------------
  // lab_[v] is the label of v together with its lcp-value:
  //   kUnlabeled       v belongs to no search structure,
  //   l >= 0           v is even and lcp(v) = l,
  //   oddLabel(l)      v is odd and lcp_odd(v) = l  (a value below -1).
  static constexpr int kUnlabeled = -1;
  static int oddLabel(int lcpodd) { return -2 - lcpodd; }
  static int lcpOddOfLabel(int label) { return -2 - label; }
  std::vector<int, HugePageAllocator<int>> labStore_;
  int* lab_;

  // ---- Part I --------------------------------------------------------------
  bool part1();
  void becomeEven(int z);
  void scheduleGrowth(int v);
  bool scanForBridges(int z);
  void growthSteps();
  bool bridgeSteps();
  int lockStep(int bx, int by);
  void formBlossom(int x, int y, int bx, int by, int b);
  void endPhase();

  int delta_;     // number of the current phase
  int maxDelta_;  // last phase that can contain a breakthrough: floor(n/2)
  // Can there be an edge between two free vertices?  Only until Part I has
  // passed phase 1 once without finding a sap of length one.
  bool freeFreeEdges_;

  // The maximal blossoms right now ("base") and at the beginning of the
  // current phase ("dbase", delayed base), Section 3.1.  The members of every
  // block of dbase also form a circular list (dNext).
  typedef BlossomSets<ColdRecord, &ColdRecord::setParent, &ColdRecord::setBase>
      Sets;
  typedef BlossomSets<HotRecord, &HotRecord::dParent, &HotRecord::dBase> DSets;
  Sets base_;
  DSets dbase_;
  // The vertices whose blossom fields (of base, dbase, b(.), the bridges)
  // were changed in this iteration: the members of non-trivial blossoms.
  std::vector<int> dirty_;
  int stamp_;  // current mark of the lock-step walks

  // The priority queue: an array of buckets (Section 2.3).  Bucket d holds
  // the events of phase d: the even vertices with lcp-value d-2 (a list
  // linked through HotRecord::link) and the even-even edges with lcp-sum
  // 2d-2.
  struct BridgeEvent {
    int x, y;
    int next;
  };
  std::vector<int> growHead_;
  std::vector<int> bridgeHead_;
  std::vector<BridgeEvent, HugePageAllocator<BridgeEvent>> events_;
  long long pending_;  // number of events in the queue
  int maxBucket_;      // largest index of a bucket used in this iteration

  // Logs (Section 3.1).
  std::vector<int> labeled_;  // all vertices labeled in this iteration
  size_t phaseStart_;         // labeled_[phaseStart_..] were labeled in the
                              // current phase
  std::vector<int> evenLog_;  // vertices that became even in a bridge-step
                              // of the current phase
  std::vector<std::pair<int, int>> unionLog_;  // unions of the current phase

  // ---- Part II -------------------------------------------------------------
  void part2();
  int bridgeSum_;  // 2*delta_ - 2
  int growLevel_;  // delta_ - 2

  // ---- Part III ------------------------------------------------------------
  void part3();
  void findAp();
  void addPath(int x, int u, int v);
  void addEdgeOfH(int u, int v);
  void liftInBlossom(int w);
  void augment();
  void cleanup();

  // A node of H is a block of dbase and is named by the representative of
  // the block.  The fields evt, link, b3u of the records and the arrays
  // below are indexed by node names.
  //
  // evt of a node y:  > timeBase_      y is even, evt is its eventime,
  //                   == notEven_      y is in S and odd, or y is the free
  //                                    end of a path of CP,
  //                   anything else    y is not in S.
  // Values left over from earlier iterations are at most timeBase_ and
  // different from notEven_; they need not be erased.
  int time_;      // the counter for the eventimes
  int timeBase_;  // value of time_ at the beginning of this Part III
  int notEven_;
  // An odd node y was added to S by the edge (link, peV) of G; peV lies in
  // y.  peV_[y] is stored only if y has more than one vertex.
  std::vector<int> peV_;
  // A node that became even in a blossom step: the edge (b3u, b3v_) of G
  // closed the blossom; b3v_ lies on the side of the node.
  std::vector<int> b3v_;
  // The blossoms of the depth-first search, b(.) in Figure 7.  They use the
  // same fields of the records as base_, which is not needed any more when
  // Part III runs.
  Sets b3_;
  struct Frame {
    int node;    // the node x of an invocation find_ap(x)
    int u;       // vertex of the maximal blossom x that is scanned
    uint32_t e;  // next adjacency entry of u
  };
  std::vector<Frame> stack_;  // the recursion stack of find_ap

  std::vector<std::pair<int, int>> aug_;  // non-matching edges of the lifted
                                          // paths of this iteration
  std::vector<long long> pathSizes_;      // aug_.size() after every path
  std::vector<std::pair<int, int>> tasksG_, tasksH_;

  std::vector<IterationInfo> iterations_;
  unsigned long long edgeAccesses_;

  // ---- the heuristics of the authors' implementations ----------------------
  bool switchToSingleSearches() const;
  void finishWithSingleSearches();
  bool singleSearch(int v0);
  void collectPath(int x, int y);
  void unite(int a, int b);

  long long heurMaxSize_;  // maxSize of the switch test; -1: no heuristics
  double heurFactor_;
  long long startSize_;
  long long switchIteration_;
  long long singleSearches_;
  long long singleAugmentations_;
  int heurTime_;  // the counter for the even-times of the single searches
  // A frame of the depth-first search find_aug_path(v): started is false
  // until the scan for a free neighbour (the first loop) has been made; e is
  // the next adjacency entry of the second loop.
  struct SearchFrame {
    int v;
    uint32_t e;
    bool started;
  };
  std::vector<SearchFrame> search_;
  std::vector<int> tree_;     // the vertices labeled by the current search
  std::vector<int> blossom_;  // the odd vertices of a new blossom
};

}  // namespace mcm

#endif  // MCM_MATCHING_HPP
