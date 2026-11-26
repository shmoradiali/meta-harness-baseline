// Implementation of the matching algorithm of Mehlhorn and Nobahari,
// "Gabow's O(sqrt(n) m) Maximum Cardinality Matching Algorithm, Revisited".
// Section, figure and lemma numbers in the comments refer to that paper.

#include "matching.hpp"

#include <climits>
#include <cstdio>
#include <cstdlib>

#ifdef MCM_CHECK
#define MCM_ASSERT(cond)                                                  \
  do {                                                                    \
    if (!(cond)) {                                                        \
      std::fprintf(stderr, "MCM_ASSERT failed: %s (%s:%d)\n", #cond,      \
                   __FILE__, __LINE__);                                   \
      std::abort();                                                       \
    }                                                                     \
  } while (0)
#define MCM_COUNT(counter) (++coverage.counter)
#define MCM_COUNTER_LIMIT counterLimitForTest
#else
#define MCM_ASSERT(cond) ((void)0)
#define MCM_COUNT(counter) ((void)0)
#define MCM_COUNTER_LIMIT INT_MAX
#endif

namespace mcm {

Matcher::Matcher(int n, const uint32_t* off, const int* adj)
    : n_(n), adj_(adj), matched_(0) {
  hotStore_.resize(n);
  coldStore_.resize(n);
  hot_ = hotStore_.data();
  cold_ = coldStore_.data();
  for (int v = 0; v < n; ++v) {
    HotRecord& h = hot_[v];
    h.adjBegin = off[v];
    h.adjEnd = off[v + 1];
    h.mate = kNil;
    h.par = kNil;
    h.link = kNil;
    h.dParent = -1;
    h.dBase = v;
    h.evt = 0;
    ColdRecord& c = cold_[v];
    c.setParent = -1;
    c.setBase = v;
    c.dNext = v;
    c.lcpodd = 0;
    c.brx = kNil;
    c.bry = kNil;
    c.mark = 0;
    c.b3u = kNil;
  }
  base_ = Sets(cold_);
  b3_ = Sets(cold_);
  dbase_ = DSets(hot_);

  free_.resize(n);
  for (int i = 0; i < n; ++i) free_[i] = i;

  labStore_.assign(n, kUnlabeled);
  lab_ = labStore_.data();
  peV_.assign(n, kNil);
  b3v_.assign(n, kNil);

  // "If one is only interested in computing a maximum matching, the for-loop
  // can be stopped once 2 Delta > n" (Section 2.3).
  maxDelta_ = n / 2;
  delta_ = 0;
  freeFreeEdges_ = true;
  stamp_ = 0;

  growHead_.assign(static_cast<size_t>(maxDelta_) + 1, kNil);
  bridgeHead_.assign(static_cast<size_t>(maxDelta_) + 1, kNil);
  // every edge enters the queue at most once per iteration
  events_.reserve(n > 0 ? off[n] / 2 + 1 : 1);
  pending_ = 0;
  maxBucket_ = 0;
  phaseStart_ = 0;

  bridgeSum_ = 0;
  growLevel_ = 0;
  time_ = 0;
  timeBase_ = 0;
  notEven_ = -1;

  edgeAccesses_ = 0;

  heurMaxSize_ = -1;
  heurFactor_ = 1;
  startSize_ = 0;
  switchIteration_ = 0;
  singleSearches_ = 0;
  singleAugmentations_ = 0;
  heurTime_ = 0;
}

#ifdef MCM_CHECK
void Matcher::setMatchingForTest(const std::vector<int>& mate) {
  matched_ = 0;
  size_t k = 0;
  for (size_t i = 0; i < free_.size(); ++i) {
    const int v = free_[i];
    hot_[v].mate = mate[v];
    if (mate[v] == kNil) {
      free_[k++] = v;
    } else {
      MCM_ASSERT(mate[mate[v]] == v);
      if (v < mate[v]) ++matched_;
    }
  }
  free_.resize(k);
}
#endif

void Matcher::snapshot(Snapshot& s) const {
  s.mate.resize(n_);
  for (int v = 0; v < n_; ++v) s.mate[v] = hot_[v].mate;
  s.free = free_;
  s.matched = matched_;
  s.freeFreeEdges = freeFreeEdges_;
  s.iterations = iterations_;
  s.edgeAccesses = edgeAccesses_;
  s.heurMaxSize = heurMaxSize_;
  s.heurFactor = heurFactor_;
  s.startSize = startSize_;
}

void Matcher::restore(const Snapshot& s, const int* position) {
  for (int v = 0; v < n_; ++v) {
    const int m = s.mate[v];
    hot_[position ? position[v] : v].mate =
        m == kNil ? kNil : (position ? position[m] : m);
  }
  free_.resize(s.free.size());
  for (size_t i = 0; i < s.free.size(); ++i)
    free_[i] = position ? position[s.free[i]] : s.free[i];
  matched_ = s.matched;
  freeFreeEdges_ = s.freeFreeEdges;
  iterations_ = s.iterations;
  edgeAccesses_ = s.edgeAccesses;
  heurMaxSize_ = s.heurMaxSize;
  heurFactor_ = s.heurFactor;
  startSize_ = s.startSize;
}

// The algorithm: iterate Parts I, II and III until no augmenting path is
// left (Section 1).
bool Matcher::run(long long maxIterations) {
  for (long long done = 0;; ++done) {
    if (maxIterations >= 0 && done >= maxIterations) return false;
    // The authors' heuristic (useAuthorsHeuristics): finish with single
    // searches when few augmenting paths are left.
    if (switchToSingleSearches()) {
      finishWithSingleSearches();
      return true;
    }
    const bool breakthrough = part1();
    if (!breakthrough) {
      cleanup();
      return true;
    }
    // The length of the saps grows strictly from iteration to iteration
    // because a maximal set of saps is augmented [HK73].
    MCM_ASSERT(iterations_.empty() || iterations_.back().delta < delta_);
    if (hookAfterPart1) hookAfterPart1(*this, hookArg);
    part2();
    if (hookAfterPart2) hookAfterPart2(*this, hookArg);
    part3();
    IterationInfo info;
    info.delta = delta_;
    info.paths = static_cast<long long>(pathSizes_.size());
    MCM_ASSERT(info.paths >= 1);
    if (info.paths == 0) {
      // Cannot happen: after a breakthrough H contains an augmenting path
      // (Lemma 9) and Part III finds a maximal set of them (Lemma 14).
      cleanup();
      return true;
    }
    iterations_.push_back(info);
    augment();
    if (hookAfterIteration) hookAfterIteration(*this, hookArg);
    cleanup();
  }
}

// ===========================================================================
// Part I: finding a shortest augmenting path (Section 2)
// ===========================================================================

// The even vertex v is put into the bucket of phase lcp(v) + 2, the phase
// with the growth-steps out of v (Section 2.3).
inline void Matcher::scheduleGrowth(int v) {
  const int d = lab_[v] + 2;
  MCM_ASSERT(d > delta_);
  if (d > maxDelta_) return;  // beyond the last phase with a breakthrough
  hot_[v].link = growHead_[d];
  growHead_[d] = v;
  ++pending_;
  if (d > maxBucket_) maxBucket_ = d;
}

// z has just become even.  Every non-matching edge zw to a vertex w that is
// already even is an even-even edge with lcp-sum lcp(z) + lcp(w); it is put
// into the bucket of the phase with 2 Delta - 2 = lcp(z) + lcp(w).  By
// Lemmas 3 and 6 this is the current phase or a later one.  Whether the
// edge still connects different blossoms is checked when its phase comes.
// Since every vertex scans its edges at the moment it becomes even, every
// even-even edge enters the queue exactly once.
//
// Returns true if z has an unlabeled neighbour.
inline bool Matcher::scanForBridges(int z) {
  const int lz = lab_[z];
  const int mz = hot_[z].mate;
  const uint32_t begin = hot_[z].adjBegin;
  const uint32_t end = hot_[z].adjEnd;
  bool unlabeledNeighbour = false;
  edgeAccesses_ += end - begin;
  for (uint32_t e = begin; e < end; ++e) {
    const int w = adj_[e];
    const int lw = lab_[w];
    if (lw < 0) {  // w is not even
      if (lw == kUnlabeled) unlabeledNeighbour = true;
      continue;
    }
    if (w == mz) continue;  // a matching edge is never a bridge
    const int d = ((lz + lw) >> 1) + 1;
    MCM_ASSERT(d >= delta_);
    if (d > maxDelta_) continue;
    BridgeEvent ev;
    ev.x = z;
    ev.y = w;
    ev.next = bridgeHead_[d];
    bridgeHead_[d] = static_cast<int>(events_.size());
    events_.push_back(ev);
    ++pending_;
    if (d > maxBucket_) maxBucket_ = d;
  }
  return unlabeledNeighbour;
}

// z has just become even (by a growth-step or a bridge-step): its events are
// put into the priority queue.  A vertex without unlabeled neighbour will
// not have one later either, so its growth-steps need not be scheduled.
inline void Matcher::becomeEven(int z) {
  if (scanForBridges(z)) scheduleGrowth(z);
}

// Function PART 1 of Figure 4.  Returns true if an augmenting path exists;
// delta_ is then the breakthrough phase.
bool Matcher::part1() {
  // Phase 0: every free vertex becomes the root of a search structure and
  // gets lcp-value zero.
  delta_ = 0;
  for (size_t i = 0; i < free_.size(); ++i) {
    const int f = free_[i];
    lab_[f] = 0;
    labeled_.push_back(f);
    // Even-even edges between two roots exist only as long as there are
    // saps of length one.
    if (freeFreeEdges_) scanForBridges(f);
    scheduleGrowth(f);
  }
  endPhase();

  for (delta_ = 1; delta_ <= maxDelta_; ++delta_) {
    if (pending_ == 0) break;  // the priority queue is empty
    if ((delta_ & 1) == 0) growthSteps();
    if (bridgeSteps()) return true;  // sap found
    endPhase();
    // Phase 1 ended without a sap: no edge joins two free vertices, in this
    // iteration or in a later one.
    freeFreeEdges_ = false;
  }
  freeFreeEdges_ = false;
  return false;
}

// Growth-steps of the even phase Delta (Section 2.1, Figure 4): grow out of
// all vertices v with lcp(v) = Delta - 2.
void Matcher::growthSteps() {
  int v = growHead_[delta_];
  growHead_[delta_] = kNil;
  const int oddLab = oddLabel(delta_ - 1);
  while (v != kNil) {
    --pending_;
    MCM_ASSERT(lab_[v] == delta_ - 2);
    const int next = hot_[v].link;
    const uint32_t begin = hot_[v].adjBegin;
    const uint32_t end = hot_[v].adjEnd;
    edgeAccesses_ += end - begin;
    for (uint32_t e = begin; e < end; ++e) {
      const int x = adj_[e];
      if (lab_[x] != kUnlabeled) continue;
      // x becomes a child of v and mate(x) a child of x:
      // lcp_odd(x) = Delta - 1 and lcp(mate(x)) = Delta.
      HotRecord& hx = hot_[x];
      const int xm = hx.mate;
      MCM_ASSERT(xm != kNil && lab_[xm] == kUnlabeled);
      lab_[x] = oddLab;
      hx.par = v;
      lab_[xm] = delta_;
      labeled_.push_back(x);
      labeled_.push_back(xm);
      becomeEven(xm);
    }
    v = next;
  }
}

// Bridge-steps of phase Delta (Section 2.1, Figure 4): process the even-even
// edges xy with lcp(x) + lcp(y) = 2 Delta - 2 that connect different maximal
// blossoms.  Returns true if an edge connects two search structures.
bool Matcher::bridgeSteps() {
  int& head = bridgeHead_[delta_];
  while (head != kNil) {
    const BridgeEvent ev = events_[head];
    head = ev.next;
    --pending_;
    MCM_ASSERT(lab_[ev.x] + lab_[ev.y] == 2 * delta_ - 2);
    const int bx = base_.base(ev.x);
    const int by = base_.base(ev.y);
    if (bx == by) continue;  // both endpoints in the same maximal blossom
    const int b = lockStep(bx, by);
    if (b == kNil) return true;  // different search structures: a sap
    formBlossom(ev.x, ev.y, bx, by, b);
  }
  return false;
}

// Walk "in lock-step fashion" from the blossoms with bases bx and by towards
// the roots of their search structures "until either the same node is
// encountered (the base of the newly formed blossom) on both paths or
// distinct roots are reached" (Section 4).  Returns the base of the lowest
// common ancestor, or kNil if the two blossoms lie in different search
// structures.
int Matcher::lockStep(int bx, int by) {
  if (stamp_ >= MCM_COUNTER_LIMIT) {  // the marks are never erased otherwise
    for (int v = 0; v < n_; ++v) cold_[v].mark = 0;
    stamp_ = 0;
  }
  ++stamp_;
  int a = bx, c = by;
  cold_[a].mark = stamp_;
  cold_[c].mark = stamp_;
  bool aMoves = true, cMoves = true;
  for (;;) {
    if (aMoves) {
      const int m = hot_[a].mate;  // the odd parent of the blossom of a
      if (m == kNil) {
        aMoves = false;  // a is the root of its search structure
      } else {
        a = base_.base(hot_[m].par);
        if (cold_[a].mark == stamp_) return a;
        cold_[a].mark = stamp_;
      }
    }
    if (cMoves) {
      const int m = hot_[c].mate;
      if (m == kNil) {
        cMoves = false;
      } else {
        c = base_.base(hot_[m].par);
        if (cold_[c].mark == stamp_) return c;
        cold_[c].mark = stamp_;
      }
    }
    if (!aMoves && !cMoves) return kNil;
  }
}

// The bridge xy closes a blossom with base b (Section 2.1): all blossoms and
// odd nodes on the paths from the blossoms of x and y (bases bx, by) to the
// blossom with base b are united.  An odd node z on the paths becomes even
// with lcp(z) = lcp(x) + 1 + lcp(y) - lcp_odd(z) (Figure 2) and remembers
// the bridge and its own side of the bridge for the lifting of paths.
void Matcher::formBlossom(int x, int y, int bx, int by, int b) {
  const int lsum = lab_[x] + lab_[y] + 1;
  int rb = base_.find(b);
  dirty_.push_back(b);
  MCM_COUNT(part1Blossoms);
#ifdef MCM_CHECK
  if (cold_[x].brx != kNil || cold_[y].brx != kNil)
    MCM_COUNT(part1NestedBlossoms);
#endif
  for (int side = 0; side < 2; ++side) {
    const int s = side == 0 ? x : y;  // bridge endpoint on this side
    const int t = side == 0 ? y : x;  // bridge endpoint on the other side
    int cur = side == 0 ? bx : by;
    while (cur != b) {
      const int z = hot_[cur].mate;  // odd node below the blossom of cur
      MCM_ASSERT(z != kNil && lab_[z] < kUnlabeled);
      const int nxt = base_.base(hot_[z].par);
      const int lcpOddZ = lcpOddOfLabel(lab_[z]);
      lab_[z] = lsum - lcpOddZ;
      MCM_ASSERT(lab_[z] >= delta_);  // Lemma 4
      ColdRecord& cz = cold_[z];
      cz.lcpodd = lcpOddZ;
      cz.brx = s;
      cz.bry = t;
      rb = base_.link(rb, base_.find(cur));
      rb = base_.link(rb, z);
      base_.setBaseOfRoot(rb, b);
      unionLog_.push_back(std::make_pair(cur, b));
      unionLog_.push_back(std::make_pair(z, b));
      evenLog_.push_back(z);
      dirty_.push_back(cur);
      dirty_.push_back(z);
      becomeEven(z);
      cur = nxt;
    }
  }
}

// End of a phase that is not the breakthrough phase: "we use the log to
// perform the unions also on dbase" (Section 3.1).
void Matcher::endPhase() {
  for (size_t i = 0; i < unionLog_.size(); ++i) {
    const int v = unionLog_[i].first;
    const int b = unionLog_[i].second;
    const int r = dbase_.link(dbase_.find(v), dbase_.find(b));
    dbase_.setBaseOfRoot(r, b);
    const int tmp = cold_[v].dNext;  // join the two circular lists
    cold_[v].dNext = cold_[b].dNext;
    cold_[b].dNext = tmp;
  }
  unionLog_.clear();
  evenLog_.clear();
  phaseStart_ = labeled_.size();
}

// ===========================================================================
// Part II: the graph H (Section 3.1)
// ===========================================================================

// "In the breakthrough phase, [we] use this log to revert the lcp-values to
// their values at the beginning of the phase."  The unions of the
// breakthrough phase were never performed on dbase, so the blocks of dbase
// are the blossoms that existed before the breakthrough phase: the maximal
// blossoms, i.e., the nodes of H.  H is not constructed explicitly; the
// rules for its edges are applied when Part III scans the edges of G.
void Matcher::part2() {
  // Bridge-steps of the breakthrough phase: the vertices are odd again.
  for (size_t i = 0; i < evenLog_.size(); ++i) {
    const int z = evenLog_[i];
    lab_[z] = oddLabel(cold_[z].lcpodd);
    MCM_COUNT(part1Reverted);
  }
  // Growth-steps of the breakthrough phase: the vertices are unlabeled again.
  for (size_t i = phaseStart_; i < labeled_.size(); ++i) {
    lab_[labeled_[i]] = kUnlabeled;
    MCM_COUNT(part1Ungrown);
  }
  bridgeSum_ = 2 * delta_ - 2;
  growLevel_ = delta_ - 2;

  // "base" is not needed any more.  Its fields are emptied for b(.), the
  // blossoms of Part III.
  for (size_t i = 0; i < dirty_.size(); ++i) base_.makeSet(dirty_[i]);
}

namespace {

// The edges of H (Section 3.1).  Let uv be a non-matching edge of G whose
// endpoints lie in different maximal blossoms, and let lu be the label of u
// (see Matcher::lab_).  The edge belongs to H iff the label of v is one of
// the at most three values computed here:
//
//   u even:      v even and lcp(u) + lcp(v) = 2 Delta - 2  (bridge condition),
//                v odd and lcp_odd(v) = lcp(u) + 1,
//                v unlabeled, provided that lcp(u) = Delta - 2;
//   u odd:       v even and lcp_odd(u) = lcp(v) + 1;
//   u unlabeled: v even and lcp(v) = Delta - 2.
//
// Odd-odd, odd-unlabeled and unlabeled-unlabeled non-matching edges are not
// in H.  The matching edges of H are the matching edges of G between
// different maximal blossoms; Part III follows them through mate.
struct LabelsInH {
  int a, b, c;

  LabelsInH(int lu, int bridgeSum, int growLevel) {
    const int none = INT_MIN;  // not a label
    a = b = c = none;
    if (lu >= 0) {                                  // u is even
      if (bridgeSum - lu >= 0) a = bridgeSum - lu;  // even v
      b = -2 - (lu + 1);                            // odd v, lcp_odd = lu + 1
      if (lu == growLevel) c = -1;                  // unlabeled v
    } else if (lu < -1) {                           // u is odd
      a = (-2 - lu) - 1;                            // even v
    } else if (growLevel >= 0) {                    // u is unlabeled
      a = growLevel;                                // even v
    }
  }
  bool contains(int lv) const { return lv == a || lv == b || lv == c; }
};

}  // namespace

// ===========================================================================
// Part III: a maximal set of saps (Section 3.2)
// ===========================================================================

// Function find_ap_set of Figure 7.
void Matcher::part3() {
  if (time_ > MCM_COUNTER_LIMIT - n_ - 2) {
    // the eventimes are never erased otherwise
    for (int v = 0; v < n_; ++v) hot_[v].evt = 0;
    time_ = 0;
  }
  timeBase_ = time_;
  notEven_ = -timeBase_ - 1;
  for (size_t i = 0; i < free_.size(); ++i) {
    const int f = free_[i];
    const int root = dbase_.find(f);  // the node of H with base f
    MCM_ASSERT(dbase_.baseOfRoot(root) == f);
    HotRecord& hr = hot_[root];
    if (hr.evt > timeBase_ || hr.evt == notEven_) continue;  // f is in V(CP)
    // add f to S as the root of a new search tree
    hr.evt = ++time_;
    Frame fr;
    fr.node = root;
    fr.u = root;
    fr.e = hr.adjBegin;
    stack_.push_back(fr);
    findAp();
  }
}

// Function find_ap of Figure 7.  The recursion is simulated with the
// explicit stack stack_; an entry is an invocation find_ap(x) together with
// the position of its scan of the edges out of x.  The invocations
// find_ap(u_1), ..., find_ap(u_k) of a blossom step are pushed with u_k
// first and u_1 last, so that u_1 is explored first (Section 3.2).
void Matcher::findAp() {
  unsigned long long scanned = 0;
  const int timeBase = timeBase_;
  const int notEven = notEven_;
  while (!stack_.empty()) {
    const size_t top = stack_.size() - 1;
    const int x = stack_[top].node;
    int u = stack_[top].u;
    uint32_t e = stack_[top].e;
    uint32_t end = hot_[u].adjEnd;
    int mu = hot_[u].mate;
    LabelsInH inH(lab_[u], bridgeSum_, growLevel_);
    const bool xIsOneVertex = dbase_.isSingleton(x);
    // b(x) does not change while find_ap(x) is executing; it is looked up
    // when it is needed for the first time.
    bool haveBx = false;
    int rx = kNil, bx = kNil, tbx = 0;
    bool descended = false;
#ifdef MCM_CHECK
    if (u == x && e == hot_[x].adjBegin && !xIsOneVertex)
      MCM_COUNT(part3BigNodes);
#endif

    for (;;) {  // for each non-matching edge xy of H: scan xy from x
      if (e == end) {
        if (xIsOneVertex) break;
        u = cold_[u].dNext;  // next vertex of the maximal blossom x
        if (u == x) break;
        e = hot_[u].adjBegin;
        end = hot_[u].adjEnd;
        mu = hot_[u].mate;
        inH = LabelsInH(lab_[u], bridgeSum_, growLevel_);
        continue;
      }
      const int v = adj_[e++];
      ++scanned;
      if (!inH.contains(lab_[v])) continue;  // not an edge of H
      if (v == mu) continue;                 // matching edge
      const int y = dbase_.find(v);
      if (y == x) continue;                  // self-loop of H
      HotRecord& hy = hot_[y];
      const int ty = hy.evt;

      if (ty > timeBase) {  // y is in S and even
        if (!haveBx) {
          rx = b3_.find(x);
          bx = b3_.baseOfRoot(rx);
          tbx = hot_[bx].evt;
          haveBx = true;
        }
        const int by = b3_.base(y);
        if (hot_[by].evt > tbx) {
          // blossom step: b(y) became even strictly after b(x), i.e., b(y)
          // is a proper descendant of b(x).  Trace the path from b(y) up to
          // b(x); it visits the odd nodes u_k, ..., u_1.  They become even,
          // and all blossoms on the path are combined into a blossom with
          // base b(x).
          MCM_COUNT(part3BlossomSteps);
          stack_[top].u = u;
          stack_[top].e = e;
          dirty_.push_back(bx);
          int cur = by;
          do {
            MCM_COUNT(part3BlossomNodes);
            // the odd node below the blossom with base cur
            const int cm = hot_[dbase_.baseOfRoot(cur)].mate;
            MCM_ASSERT(cm != kNil);
            const int uk = dbase_.find(cm);
            HotRecord& hk = hot_[uk];
            MCM_ASSERT(hk.evt == notEven);
            // the blossom containing the parent of uk
            const int nxt = b3_.base(dbase_.find(hk.link));
            hk.evt = ++time_;
            cold_[uk].b3u = u;
            b3v_[uk] = v;
            rx = b3_.link(rx, b3_.find(cur));
            rx = b3_.link(rx, uk);
            b3_.setBaseOfRoot(rx, bx);
            dirty_.push_back(cur);
            dirty_.push_back(uk);
            Frame fr;
            fr.node = uk;
            fr.u = uk;
            fr.e = hk.adjBegin;
            stack_.push_back(fr);
            cur = nxt;
          } while (cur != bx);
          descended = true;
          break;
        }
        // b(y) is b(x) or an ancestor of b(x), or y belongs to CP: nothing
        // to do (blossoms are closed on forward edges)
        continue;
      }
      if (ty == notEven) continue;  // y is odd, or the end of a path in CP

      // y is not in S
      const int ym = hot_[hy.dBase].mate;
      if (ym == kNil) {
        // y is free: y completes an augmenting path.  Add xy to S, add the
        // path P(x)y to CP and terminate every currently executing
        // invocation of find_ap.
        hy.evt = notEven;
        addPath(x, u, v);
        stack_.clear();
        edgeAccesses_ += scanned;
        return;
      }
      // grow step: add xy and yy' to S and call find_ap(y')
      MCM_COUNT(part3GrowSteps);
      hy.evt = notEven;
      hy.link = u;
      if (!dbase_.isSingleton(y)) peV_[y] = v;
      const int y2 = dbase_.find(ym);
      HotRecord& h2 = hot_[y2];
      MCM_ASSERT(h2.evt <= timeBase && h2.evt != notEven);
      h2.evt = ++time_;
      stack_[top].u = u;
      stack_[top].e = e;
      Frame fr;
      fr.node = y2;
      fr.u = y2;
      fr.e = h2.adjBegin;
      stack_.push_back(fr);
      descended = true;
      break;
    }
    if (!descended) stack_.pop_back();  // find_ap(x) returns unsuccessfully
  }
  edgeAccesses_ += scanned;
}

// Collect the non-matching edges of the even-length alternating path from w
// to the base of the maximal blossom containing w (Lemma 1): the canonical
// path of w, traversed backwards.  "If z was born even, we can walk straight
// down.  If z was born odd, we need to go through the bridge of the
// blossom": for the bridge (x, y) with x on the side of z, the path consists
// of the walk down from x to z, the bridge, and the walk down from y.  A
// pending task (a, t) stands for the walk down from a to t.
void Matcher::liftInBlossom(int w) {
  int a = w;
  int t = dbase_.base(w);
  for (;;) {
    while (a != t) {
      const ColdRecord& ca = cold_[a];
      if (ca.brx == kNil) {
        // a was born even: its canonical path ends with par(o) - o - a,
        // where o = mate(a)
        const int o = hot_[a].mate;
        MCM_ASSERT(o != kNil);
        if (o == t) break;
        MCM_COUNT(liftBornEven);
        const int p = hot_[o].par;
        aug_.push_back(std::make_pair(o, p));
        a = p;
      } else {
        // a was born odd and became even by the bridge (brx, bry)
        MCM_COUNT(liftBornOdd);
        aug_.push_back(std::make_pair(ca.brx, ca.bry));
        tasksG_.push_back(std::make_pair(ca.brx, a));
        a = ca.bry;
      }
    }
    if (tasksG_.empty()) break;
    a = tasksG_.back().first;
    t = tasksG_.back().second;
    tasksG_.pop_back();
  }
}

// The non-matching edge uv of H lies on an augmenting path.  In G the path
// continues inside the maximal blossoms of u and v from u and v to the bases
// (Lemma 9).
inline void Matcher::addEdgeOfH(int u, int v) {
  aug_.push_back(std::make_pair(u, v));
  liftInBlossom(u);
  liftInBlossom(v);
}

// The invocation find_ap(x) found the free node y over the edge uv of G
// (u in x, v in y).  The augmenting path P(x)y of H is lifted to G; only its
// non-matching edges are collected (Section 3.2, last paragraphs).
//
// P(.) is the canonical path of the depth-first search: P(y') = P(x) y y'
// for a grow step and P(u_i) = P(x) followed by the reversal of the part of
// P(y) from u_i on for a blossom step.  The path is traversed backwards from
// x; a pending task (a, t) stands for the part of P(a) between t and a.
void Matcher::addPath(int x, int u, int v) {
#ifdef MCM_CHECK
  const size_t firstEdge = aug_.size();
#endif
  addEdgeOfH(u, v);
  int a = x;
  int t = kNil;
  for (;;) {
    while (a != t) {
      const int bu = cold_[a].b3u;
      if (bu == kNil) {
        // a became even in a grow step, or a is the root of the search tree
        const int m = hot_[dbase_.baseOfRoot(a)].mate;
        if (m == kNil) break;          // the root: P(a) = a
        const int y = dbase_.find(m);  // the odd node before a on P(a)
        if (y == t) break;
        const int pu = hot_[y].link;
        const int pv = dbase_.isSingleton(y) ? y : peV_[y];
        addEdgeOfH(pu, pv);
        a = dbase_.find(pu);
      } else {
        // a became even in a blossom step closed by the edge (bu, bv)
        MCM_COUNT(pathBlossomEdges);
        const int bv = b3v_[a];
        addEdgeOfH(bu, bv);
        tasksH_.push_back(std::make_pair(dbase_.find(bv), a));
        a = dbase_.find(bu);
      }
    }
    if (tasksH_.empty()) break;
    a = tasksH_.back().first;
    t = tasksH_.back().second;
    tasksH_.pop_back();
  }
  // every sap has length 2 Delta - 1, i.e., Delta non-matching edges
  MCM_ASSERT(aug_.size() - firstEdge == static_cast<size_t>(delta_));
  pathSizes_.push_back(static_cast<long long>(aug_.size()));
}

// "Once we have lifted all augmenting paths to G, augmenting them is easy.
// We simply mate the endpoints of each non-matching edge in an augmenting
// path.  This automatically breaks the old partnerships."
void Matcher::augment() {
#ifdef MCM_CHECK
  // the paths are vertex-disjoint: no vertex occurs in two collected edges
  // (peV_ is free for use as a scratch array here)
  for (size_t i = 0; i < aug_.size(); ++i) {
    MCM_ASSERT(peV_[aug_[i].first] != -2);
    peV_[aug_[i].first] = -2;
    MCM_ASSERT(peV_[aug_[i].second] != -2);
    peV_[aug_[i].second] = -2;
  }
  for (size_t i = 0; i < aug_.size(); ++i) {
    peV_[aug_[i].first] = kNil;
    peV_[aug_[i].second] = kNil;
  }
#endif
  for (size_t i = 0; i < aug_.size(); ++i) {
    const int a = aug_[i].first;
    const int b = aug_[i].second;
    hot_[a].mate = b;
    hot_[b].mate = a;
  }
  matched_ += static_cast<long long>(pathSizes_.size());
  // the free vertices that are left, in the same order as before
  size_t k = 0;
  for (size_t i = 0; i < free_.size(); ++i) {
    if (hot_[free_[i]].mate == kNil) free_[k++] = free_[i];
  }
  free_.resize(k);
}

// Empty the structures of the iteration.  Only entries that were used are
// touched, so that an iteration costs time proportional to the part of the
// graph it explored: the labels of the labeled vertices, the blossom fields
// of the members of non-trivial blossoms, and the buckets.  (Marks and
// eventimes are not erased; old values are recognized as such.)
void Matcher::cleanup() {
  for (size_t i = 0; i < labeled_.size(); ++i) lab_[labeled_[i]] = kUnlabeled;
  labeled_.clear();
  phaseStart_ = 0;
  evenLog_.clear();
  unionLog_.clear();

  for (size_t i = 0; i < dirty_.size(); ++i) {
    const int v = dirty_[i];
    base_.makeSet(v);
    dbase_.makeSet(v);
    ColdRecord& c = cold_[v];
    c.dNext = v;
    c.brx = kNil;
    c.b3u = kNil;
  }
  dirty_.clear();

  for (int d = 0; d <= maxBucket_; ++d) {
    growHead_[d] = kNil;
    bridgeHead_[d] = kNil;
  }
  maxBucket_ = 0;
  events_.clear();
  pending_ = 0;

  aug_.clear();
  pathSizes_.clear();
}

// ===========================================================================
// The heuristics of the authors' implementations (not part of the paper)
// ===========================================================================
//
// They follow solve(), find_aug_path() and find_path() of GabowRevised.h on
// the paper's companion page (GabowBeautified.h has the same code), called
// with the default arguments heur = true and heur_factor = 1, as the authors'
// timing programs call it.  See useAuthorsHeuristics in matching.hpp.
//
// The single searches use fields that Parts I-III no longer need once the
// run has switched (Parts I-III never run again in this Matcher):
//   lab_       kUnlabeled, kEvenSearch or kOddSearch ("label");
//   par        odd vertex: the vertex it was reached from ("parent");
//   dbase_     the blossoms, each with its base ("dbase");
//   evt        even vertex: its even-time ("even_time");
//   brx, bry   odd vertex inside a blossom: the edge that closed the blossom,
//              brx on the side of the vertex ("source_bridge",
//              "target_bridge").
// cleanup() at the end of the last iteration left every vertex unlabeled and
// every block of dbase a singleton, as "dbase.split(G.all_nodes())" and the
// unlabeling at the switch in solve() do.

namespace {
const int kEvenSearch = 0;  // the value of lab_ for "even"
const int kOddSearch = -2;  // the value of lab_ for "odd"
}  // namespace

void Matcher::useAuthorsHeuristics(const std::vector<int>& mate,
                                   long long nodes, double factor) {
  MCM_ASSERT(iterations_.empty() && matched_ == 0);
  // init(): the run starts from the given matching
  size_t k = 0;
  for (size_t i = 0; i < free_.size(); ++i) {
    const int v = free_[i];
    hot_[v].mate = mate[v];
    if (mate[v] == kNil) {
      free_[k++] = v;
    } else {
      MCM_ASSERT(mate[mate[v]] == v);
      if (v < mate[v]) ++matched_;
    }
  }
  free_.resize(k);
  startSize_ = matched_;
  // "max_size_of_M = min(G.number_of_nodes() / 2, 2 * init()); the size of a
  // greedy matching is at least half of the maximum matching."
  heurMaxSize_ = nodes / 2 < 2 * startSize_ ? nodes / 2 : 2 * startSize_;
  heurFactor_ = factor;
}

// "number_of_iterations > 0.5 * heur_factor * (max_size_of_M - size_of_M)",
// tested before every iteration; number_of_iterations counts this one.
bool Matcher::switchToSingleSearches() const {
  if (heurMaxSize_ < 0) return false;
  const double iteration = static_cast<double>(iterations_.size()) + 1.0;
  return iteration >
         0.5 * heurFactor_ * static_cast<double>(heurMaxSize_ - matched_);
}

// The end of solve() after the switch: a search from every free vertex in
// turn (in the order of free_, that is, of the names).  A search that finds
// an augmenting path augments it and unlabels its vertices; the search
// structure of a search that fails stays labeled, and later searches do not
// enter it.  After the one pass the matching is maximum.
void Matcher::finishWithSingleSearches() {
  switchIteration_ = static_cast<long long>(iterations_.size()) + 1;
  for (size_t i = 0; i < free_.size(); ++i) {
    const int v0 = free_[i];
    if (hot_[v0].mate != kNil) continue;  // matched by an earlier search
    ++singleSearches_;
    if (singleSearch(v0)) ++singleAugmentations_;
  }
  size_t k = 0;
  for (size_t i = 0; i < free_.size(); ++i) {
    if (hot_[free_[i]].mate == kNil) free_[k++] = free_[i];
  }
  free_.resize(k);
}

// "dbase.union_blocks(a, b)".  The base of the united block is set when the
// whole blossom has been formed.
void Matcher::unite(int a, int b) {
  const int ra = dbase_.find(a);
  const int rb = dbase_.find(b);
  if (ra != rb) dbase_.link(ra, rb);
}

// find_aug_path(v0, v0, T) of GabowRevised.h, followed by the augmentation of
// solve().  The recursion is simulated with the stack search_: one frame per
// invocation find_aug_path(v).  The invocations of a blossom step are pushed
// so that they run in the authors' order.  Returns true if it augmented.
bool Matcher::singleSearch(int v0) {
  if (heurTime_ > MCM_COUNTER_LIMIT - n_ - 2) {
    // The even-times are never erased otherwise.  The even vertices of the
    // earlier searches get even-time 0, which is still smaller than every
    // even-time of the searches to come; only that is ever compared.
    for (int v = 0; v < n_; ++v) hot_[v].evt = 0;
    heurTime_ = 0;
  }
  MCM_ASSERT(lab_[v0] == kUnlabeled);
  tree_.clear();
  lab_[v0] = kEvenSearch;
  tree_.push_back(v0);
  hot_[v0].evt = ++heurTime_;
  search_.clear();
  SearchFrame root;
  root.v = v0;
  root.e = 0;
  root.started = false;
  search_.push_back(root);
  int freeEnd = kNil;  // the free vertex that ends the augmenting path
  int freePar = kNil;  // the vertex it was reached from
  unsigned long long scanned = 0;
  while (!search_.empty()) {
    const size_t top = search_.size() - 1;
    const int v = search_[top].v;
    const uint32_t end = hot_[v].adjEnd;
    if (!search_[top].started) {
      // First loop: an unlabeled free neighbour completes an augmenting path.
      search_[top].started = true;
      const uint32_t begin = hot_[v].adjBegin;
      scanned += end - begin;
      for (uint32_t e = begin; e < end; ++e) {
        const int w = adj_[e];
        if (hot_[w].mate == kNil && lab_[w] == kUnlabeled) {
          freeEnd = w;
          freePar = v;
          break;
        }
      }
      if (freeEnd != kNil) break;
      search_[top].e = begin;
    }
    // Second loop ("no immediate break-through").
    uint32_t e = search_[top].e;
    bool descended = false;
    while (e < end) {
      const int w = adj_[e++];
      ++scanned;
      const int bw = dbase_.base(w);
      const int lbw = lab_[bw];
      if (lbw == kOddSearch) continue;
      if (lbw == kUnlabeled) {
        // w becomes odd with parent v, mate(w) becomes even, and
        // find_aug_path(mate(w)) is called.
        const int mw = hot_[w].mate;
        if (mw == kNil) {
          // Cannot happen: the first loop of this invocation would have
          // found w (a search never removes labels).  It would complete an
          // augmenting path all the same.
          freeEnd = w;
          freePar = v;
          break;
        }
        lab_[w] = kOddSearch;
        hot_[w].par = v;
        tree_.push_back(w);
        lab_[mw] = kEvenSearch;
        tree_.push_back(mw);
        hot_[mw].evt = ++heurTime_;
        search_[top].e = e;
        SearchFrame f;
        f.v = mw;
        f.e = 0;
        f.started = false;
        search_.push_back(f);
        descended = true;
        break;
      }
      // w lies in an even blossom
      const int bv = dbase_.base(v);
      if (hot_[bv].evt < hot_[bw].evt) {
        // Blossom step along a forward edge: walk from the blossom of w up
        // to the blossom of v and unite the blossoms and odd vertices on the
        // way.  The odd vertices remember the edge (w, v) that closed the
        // blossom.
        MCM_COUNT(singleBlossomSteps);
        blossom_.clear();
        int cur = bw;
        while (cur != bv) {
          const int m = hot_[cur].mate;
          MCM_ASSERT(m != kNil && lab_[m] == kOddSearch);
          unite(cur, m);
          cur = dbase_.base(hot_[m].par);
          unite(m, cur);
          blossom_.push_back(m);
          cold_[m].brx = w;
          cold_[m].bry = v;
        }
        dbase_.setBaseOfRoot(dbase_.find(bv), bv);
        // find_aug_path(u) for the odd vertices u of the walk, the one
        // nearest to the blossom of v first (it is pushed last), as the
        // authors' list tmp orders them
        search_[top].e = e;
        for (size_t i = 0; i < blossom_.size(); ++i) {
          SearchFrame f;
          f.v = blossom_[i];
          f.e = 0;
          f.started = false;
          search_.push_back(f);
        }
        descended = true;
        break;
      }
    }
    if (freeEnd != kNil) break;
    if (!descended) search_.pop_back();  // find_aug_path(v) returns nil
  }
  edgeAccesses_ += scanned;
  if (freeEnd == kNil) {
    MCM_COUNT(singleFailedSearches);
    return false;  // the search structure stays labeled
  }

  // solve(): collect the non-matching edges of the augmenting path and mate
  // their endpoints; unlabel the vertices of the search and dissolve its
  // blossoms ("dbase.split(T)").
  aug_.clear();
  aug_.push_back(std::make_pair(freeEnd, freePar));
  collectPath(freePar, v0);
  for (size_t i = 0; i < aug_.size(); ++i) {
    hot_[aug_[i].first].mate = aug_[i].second;
    hot_[aug_[i].second].mate = aug_[i].first;
  }
  aug_.clear();
  ++matched_;
  for (size_t i = 0; i < tree_.size(); ++i) {
    lab_[tree_[i]] = kUnlabeled;
    dbase_.makeSet(tree_[i]);
  }
  return true;
}

// find_path(x, y) of GabowRevised.h: collects in aug_ the non-matching edges
// of the even-length alternating path from x down to y.  The recursion is
// simulated with tasksG_: a task (a, t) stands for the path from a down to t.
void Matcher::collectPath(int x, int y) {
  int a = x;
  int t = y;
  for (;;) {
    while (a != t) {
      if (lab_[a] == kEvenSearch) {
        // the path continues with the matching edge to mate(a) and the edge
        // from mate(a) to its parent
        const int o = hot_[a].mate;
        MCM_ASSERT(o != kNil);
        const int p = hot_[o].par;
        aug_.push_back(std::make_pair(o, p));
        a = p;
      } else {
        // a is odd and lies in a blossom closed by the edge (brx, bry): the
        // path goes from a to mate(a), on from there to brx (the task), over
        // the edge to bry, and from bry on to t
        MCM_ASSERT(lab_[a] == kOddSearch);
        MCM_COUNT(singlePathBlossoms);
        const int s = cold_[a].brx;
        const int r = cold_[a].bry;
        aug_.push_back(std::make_pair(s, r));
        tasksG_.push_back(std::make_pair(s, hot_[a].mate));
        a = r;
      }
    }
    if (tasksG_.empty()) break;
    a = tasksG_.back().first;
    t = tasksG_.back().second;
    tasksG_.pop_back();
  }
}

}  // namespace mcm
