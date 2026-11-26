// core.h -- maximum cardinality matching in a general graph: the two matching stages.
//
//   ks_init     Reduction and greedy.  Phase 1 applies the degree-1 rule (match a vertex that
//               has one neighbour left with that neighbour) until it no longer applies; the
//               rule is exact, so what is left (the "kernel") can be solved on its own.
//               Phase 2 builds a maximal matching of the kernel by a min-degree greedy: take a
//               vertex of the smallest current degree and match it with its neighbour of the
//               smallest current degree; a vertex that is left without a partner is, if
//               possible, rescued at once by a short augmenting path.  Phase 2 is a heuristic:
//               it only decides where the exact stage starts.
//   forest_run  The exact stage, on the kernel.  All free vertices are roots of alternating
//               trees that grow at the same time (one FIFO queue of even vertices) with
//               Edmonds' blossom shrinking.  An edge between even vertices of two different
//               trees is an augmenting path: it is augmented at once and the two trees die.
//               Their vertices stay blocked until the queue runs empty; then they are put back
//               ("revived"): each one that has an even neighbour in a living tree is grafted
//               onto that tree (or, if far more died than lives, the even vertices of the
//               living trees are scanned once more), and the search goes on.  The search ends when the queue is
//               empty and nothing is blocked: then the forest is Hungarian (no edge between two
//               even vertices of different blossoms, no edge from an even vertex to a vertex
//               outside the forest), so the matching is maximum.  It also ends when at most one
//               free vertex is left.  Trees of vertices that stay free are never rebuilt.
//
// Vertices are 1..n; 0 means "none".  The neighbours of v are adj[R[v-1].end .. R[v].end - 1].
// Parallel edges are allowed, self-loops are not.
//
// No library is needed: the same file is compiled into the solver (which runs without a C
// library) and into the tests.
#pragma once
#include <stddef.h>
#include <stdint.h>

typedef uint8_t u8;
typedef uint32_t u32;
typedef uint64_t u64;

// Labels of a vertex in the forest (low two bits of st[]); "even" is bit 0.
//   L_UN     not in the forest (then it is matched, or it has no edges)
//   L_EVEN   even since it entered the forest (a root, or the mate of an odd vertex)
//   L_ODD    odd: pred is the even vertex it was reached from.  Also: blocked (its tree died),
//            and, for good, every vertex outside the kernel.
//   L_BEVEN  entered as odd, made even by a blossom: (bs, bt) is the bridge of that blossom,
//            bs on the side of this vertex
// F_BLOS: the vertex is in a non-trivial blossom and uf[v] is valid.
enum { L_UN = 0, L_EVEN = 1, L_ODD = 2, L_BEVEN = 3, LMASK = 3, F_BLOS = 4 };

#ifndef KS_WALK
#define KS_WALK 64  // longest piece of a degree-2 path that is walked to find its parity
#endif
#ifndef KS_RESCUE_DEPTH
#define KS_RESCUE_DEPTH 3  // matched pairs on the path that rescues a stranded vertex (0: none)
#endif
#ifndef FOREST_SIDE
#define FOREST_SIDE 16  // forest_revive works from the living side if the dead are this many times more
#endif
#ifndef FOREST_AHEAD
#define FOREST_AHEAD 8  // forest_revive fetches the record of the dead vertex this many places ahead
#endif
#ifndef KS_RESCUE_BUDGET
#define KS_RESCUE_BUDGET 48  // matched pairs one rescue may look at
#endif

// Per vertex: where its adjacency list ends (it starts where the list of v-1 ends), and during
// ks_init its degree: > 0 (as a signed number) for an alive vertex, 0 for a dead unmatched
// one, and KS_MATCHED | mate once it is matched.
struct KRec {
  u32 end;
  u32 deg;
};
static const u32 KS_MATCHED = 0x80000000u;

struct VRec {
  u32 pred;  // odd vertex: the even vertex it hangs from; root: the last vertex of its tree's list
  u32 tree;  // root of the tree the vertex is in (valid while it is labelled)
  u32 next;  // next vertex in the list of its tree
  u32 mark;  // stamp of the last lca walk that passed
};
struct BRec {
  u32 bs, bt;  // bridge (valid if L_BEVEN)
};

struct Core {
  u32 n = 0;
  KRec* R = nullptr;         // n + 2 entries (0 .. n+1)
  const u32* adj = nullptr;
  u32* M = nullptr;    // n + 1: mate, 0 = free (written by ks_init, kept by forest_run)
  VRec* V = nullptr;   // n + 1, zero
  BRec* B = nullptr;   // n + 1
  u32* uf = nullptr;   // n + 1: union-find parent of a vertex in a blossom (valid if F_BLOS).  An
                       // array of its own: a scan asks for the blossom of every even neighbour,
                       // and four bytes per vertex stay in the cache where sixteen do not.
  u8* st = nullptr;    // n + 1, zero
  // The lists of ks_init, n + 1 entries each: [0] the queue of degree-1 vertices, [1] and [2]
  // the stacks for degrees 2 and 3, [3] the stranded vertices, [4] the degree-2 vertices that
  // wait.  Like q, dead, P and tk they are written front to back and need no initial content.
  u32* ksl[5] = {nullptr, nullptr, nullptr, nullptr, nullptr};
  u32* q = nullptr;    // n + 1
  u32* dead = nullptr;  // n + 1
  u32* P = nullptr;    // n + 2
  u32* tk = nullptr;   // 4 n + 16
  bool big = false;    // the arrays do not fit into the cache: fetch ahead
  // "far" graphs (lists and records out of the cache, names without order): cidx[i] is where
  // the list of vertex i << KS_CS starts (cidx[0] = 0), so that the place of any list can be
  // estimated without reading the record before it.  Null: no early fetches.
  const u32* cidx = nullptr;
  bool rootsUnknown = false;  // forest_run is not called after ks_init (tests): look for the roots
  bool matesInR = false;      // (set by ks_init) M was not written: the mates are in R[].deg

  u32 qh = 0, qt = 0, ndead = 0, plen = 0, stamp = 0;
  u64 nfree = 0;
  u64 nLab = 0;    // labelled vertices in living trees
  u64 nGuard = 0;  // (ks_init: vertices dropped by a guard that should never act)
  // statistics
  u64 nAug = 0, nBlossom = 0, nGraft = 0, nRounds = 0, nKilled = 0, nScan = 0, nGreedy = 0;
  u64 nRule1 = 0, nKernel = 0, nRoots = 0, nStranded = 0, nRescued = 0, nRescueLooks = 0;
  u64 nRescan = 0;  // even vertices scanned again by forest_revive
  u64 kdeg[5] = {0, 0, 0, 0, 0};  // [2], [3], [4]: kernel vertices of degree 2, 3, 4 and more
};

#define PREFETCH(p) __builtin_prefetch((p))

// The stages of the program are functions of their own that start on a cache line.  When they
// were all inlined into one function, a change anywhere moved every loop of the program, and
// where a loop came to lie changed its speed by up to 10 % from one build to the next (the
// output loop, the greedy).  build.sh also asks the assembler to keep jumps from crossing
// 32-byte boundaries, which processors with the microcode fix for the jump erratum of 2019
// decode slowly.
#ifndef STAGE
#define STAGE __attribute__((noinline, aligned(64)))
#endif

// ------------------------------------------------------------------------------------------
// Stage 1: reduction by the degree-1 rule, then a min-degree greedy.
//
// The degree of a vertex is the number of its edges to "alive" vertices: unmatched vertices
// that still have such an edge themselves.  A vertex whose degree drops to 0, 1, 2 or 3 is put
// on the list of that degree; an entry is valid while the degree still is that.  Degrees only
// fall, so a vertex is put at most once on each list.
//
// Phase 1 applies only the degree-1 rule: a vertex with one alive neighbour is matched with
// it.  The rule is exact (some maximum matching of the remaining graph contains that edge), and
// a vertex whose degree drops to 0 is unmatched in that maximum matching.  So the vertices
// that are alive after phase 1 induce a "kernel" K with
//      maximum matching of G  =  matches of phase 1  +  maximum matching of K,
// and everything after phase 1 (the greedy of phase 2 and the exact search) only has to deal
// with K: the other vertices get the label L_ODD for good, which makes the search ignore them.
// The degree-1 vertices wait in a first-in first-out queue, so that what the turn of a vertex
// needs can be fetched while those before it are handled.
//
// Phase 2 is a heuristic on K: take a vertex of the smallest degree and match it with its
// alive neighbour of the smallest degree.  Degree-1 vertices come first (the queue: the exact
// rule again), then degree 2, then degree 3 (a list each for the vertices whose degree dropped
// to it, and a cursor over all vertices for those that have it from the start), then any alive
// vertex in the order of the names.  The two lists are served first in, first out on kernels of
// low degree (grids, road maps): the vertices around a match are then dealt with evenly instead
// of one branch to its end, and a third fewer vertices are left without a partner.  On other
// kernels they are served last in, first out: there the order makes no difference to that
// number, and the search after it happened to do less work with this order on most graphs.
// For a vertex of degree 2: those with a degree-2 neighbour
// go first (the ends of chains: starting a chain at its end leaves no gap in it), and on a
// path of degree-2 vertices the neighbour is chosen so that the path is cut into even pieces.
//
// A vertex whose degree drops to 0 in phase 2 is "stranded": it is unmatched and all its
// neighbours are matched.  A short search (at most KS_RESCUE_DEPTH matched edges deep, looking
// at KS_RESCUE_BUDGET matched edges at most) looks for an alternating path from it to an alive
// vertex and augments it.  At this moment alive vertices are still near; left for the exact
// search, the vertex would need a long path to another stranded one.  The search follows
// alternating paths without shrinking blossoms: what it finds is a simple path and so a valid
// augmentation; what it misses is left to the exact search.
//
// On entry R[v].deg is the degree of v in the graph (the number of entries of its list).
// ------------------------------------------------------------------------------------------
struct KsLists {
  // L[0]: stranded vertices (a stack); L[1]: degree-1 vertices, a queue L[1][qh .. top[1]);
  // L[2], L[3]: the vertices whose degree dropped to 2 and to 3 (queues, their heads are kept
  // by ks_init); L[4]: a sink
  u32* L[5];
  u32 top[5];
  u32 qh;
  u32 sink[2];
};

// ---- early fetches for graphs whose records and lists lie far apart (c.cidx) ----
// A pick of the greedy reads, one after the other: the list of u; the records of the vertices
// in it; the list of the partner; the records of the vertices in that.  Each of the four is
// known only when the one before has arrived, and on a graph that is out of the cache and has
// no order each wait is a trip to memory.  Two of them can be had early: a list lies where the
// record *before* its vertex says (R[x - 1].end), which costs a wait of its own, but with the
// starts of the lists of every 16th vertex in a small table (cidx, n / 4 bytes, in the cache)
// the place can be estimated from the name alone, within a few entries.  So when a list
// arrives, the records of its vertices and their probable lists are asked for at once.
#ifndef KS_CS
#define KS_CS 4          // one table entry per 1 << KS_CS vertices
#endif
#ifndef KS_EARLY_MAXLEN
#define KS_EARLY_MAXLEN 4  // lists longer than this are not fetched early (too many would be wasted)
#endif
#ifndef KS_EA
#define KS_EA 2          // the fetched lines: the ones of the estimated place minus KS_EA ...
#endif
#ifndef KS_EB
#define KS_EB 5          // ... and plus KS_EB entries
#endif
static inline void ks_fetch_list(const u32* cidx, const u32* adj, u32 x) {
  const u32 i = x >> KS_CS;
  const u32 b = cidx[i];
  // between the start of its block and of the next, in proportion to its place in the block
  const u32 est = b + (((cidx[i + 1] - b) * (x & ((1u << KS_CS) - 1))) >> KS_CS);
  PREFETCH(adj + est - KS_EA);
  PREFETCH(adj + est + KS_EB);
}
static inline void ks_fetch_early(const KRec* R, const u32* adj, const u32* cidx, u32 e0, u32 e1) {
  if (e1 - e0 > KS_EARLY_MAXLEN) return;
  for (u32 e = e0; e < e1; ++e) {
    const u32 x = adj[e];
    PREFETCH(&R[x]);
    PREFETCH(&R[x - 1]);  // (where the list of x really starts; nearly always the same line)
    ks_fetch_list(cidx, adj, x);
  }
}
static inline bool ks_alive(u32 d) { return (int32_t)d > 0; }
static inline u32 ks_mate(u32 d) { return d & ~KS_MATCHED; }  // of a matched vertex

// x lost an alive neighbour.  (The test is a branch on purpose: in the long lists of dense
// graphs nearly every x is dead or still large, and writing to a list and its counter without
// a branch would chain every step to the one before through memory.)
static inline void ks_dec(KRec* R, const u32* adj, KsLists& ks, u32 x) {
  const u32 dx = R[x].deg;
  R[x].deg = dx - (u32)ks_alive(dx);
  const u32 k = dx - 1;  // its new degree, if it was alive
  if (k < 4) {           // 0: stranded; 1, 2, 3: onto the list of that degree
    ks.L[k][ks.top[k]++] = x;
    if (k) PREFETCH(adj + R[x - 1].end);  // its list will be looked at soon
  }
}

// The same in phase 1, where only degree 1 matters: qt is the end of the queue Q.
static inline void ks_dec1(KRec* R, u32* Q, u32& qt, u32 x) {
  const u32 dx = R[x].deg;
  R[x].deg = dx - (u32)ks_alive(dx);
  Q[qt] = x;
  qt += dx == 2;
}

static inline void ks_match(KRec* R, u32 u, u32 w) {
  R[u].deg = KS_MATCHED | w;
  R[w].deg = KS_MATCHED | u;
}

// The first alive vertex in the list of u (0: none).
static inline u32 ks_first_alive(const KRec* R, const u32* adj, u32 u) {
  for (u32 e = R[u - 1].end, ee = R[u].end; e < ee; ++e) {
    const u32 x = adj[e];
    if (ks_alive(R[x].deg)) return x;
  }
  return 0;
}

// u is stranded (unmatched, every neighbour matched).  Looks for an alternating path
// u - a1 = b1 - a2 = b2 - ... - x to an alive vertex x (= : matching edges, all inside the
// kernel), depth first, never with a vertex twice on the path.  If there is one, it is
// augmented, x is taken out of the graph of alive vertices, and true is returned.
// (inlined into both copies of ks_init_body, as it was when there was one)
__attribute__((always_inline)) static inline bool ks_rescue(Core& c, KsLists& ks, u32 u) {
  KRec* R = c.R;
  const u32* adj = c.adj;
  const u8* st = c.st;
  u32 pa[KS_RESCUE_DEPTH + 1], pb[KS_RESCUE_DEPTH + 1], pe[KS_RESCUE_DEPTH + 1];
  u32 depth = 0;  // pairs on the current path: (pa[i], pb[i]), i < depth
  u32 looked = 0;
  u32 tip = u;    // the vertex whose list is being walked: u, or pb[depth - 1]
  u32 e = R[u - 1].end;
  for (;;) {
    const u32 ee = R[tip].end;
    bool down = false;
    for (; e < ee; ++e) {
      const u32 a = adj[e];
      const u32 da = R[a].deg;
      if (ks_alive(da)) {
        // found: u - pa[0], pb[0] - pa[1], ..., pb[depth-1] - a become the matching edges
        u32 from = u;
        for (u32 i = 0; i < depth; ++i) {
          ks_match(R, from, pa[i]);
          from = pb[i];
        }
        ks_match(R, from, a);
        for (u32 f = R[a - 1].end, ff = R[a].end; f < ff; ++f) ks_dec(R, adj, ks, adj[f]);
        c.nRescueLooks += looked;
        return true;
      }
      if (depth == KS_RESCUE_DEPTH || looked == KS_RESCUE_BUDGET) continue;
      if (!(da & KS_MATCHED) || st[a] != L_UN) continue;  // unmatched, or matched in phase 1
      const u32 b = ks_mate(da);
      bool on_path = false;  // (a on the path means its mate b is, and the other way round)
      for (u32 i = 0; i < depth; ++i) on_path |= pa[i] == a || pb[i] == a;
      if (on_path) continue;
      ++looked;
      pa[depth] = a;
      pb[depth] = b;
      pe[depth] = e + 1;  // where to go on in the list of tip
      ++depth;
      tip = b;
      e = R[b - 1].end;
      down = true;
      break;
    }
    if (down) continue;
    if (depth == 0) break;
    --depth;
    e = pe[depth];
    tip = depth ? pb[depth - 1] : u;
  }
  c.nRescueLooks += looked;
  return false;
}

// early: with the early fetches (the graph has c.cidx).  The function is compiled twice, so
// that the picks of a graph without them are not burdened by the tests for them.
__attribute__((always_inline)) static inline void ks_init_body(Core& c, const bool early) {
  const u32 n = c.n;
  KRec* R = c.R;
  const u32* adj = c.adj;
  const bool big = c.big;
  const u32* const cidx = c.cidx;
  KsLists ks;
  ks.L[1] = c.ksl[0];
  ks.L[2] = c.ksl[1];
  ks.L[3] = c.ksl[2];
  ks.L[0] = c.ksl[3];
  ks.L[4] = ks.sink;
  for (int i = 0; i < 5; ++i) ks.top[i] = 0;
  ks.qh = 0;
  u32* const Q = ks.L[1];
  u64 matched = 0;

  // ---- phase 1: the degree-1 rule ----
  {
    u32 qh = 0, qt = 0;
    for (u32 v = 1; v <= n; ++v) {
      Q[qt] = v;
      qt += R[v].deg == 1;
    }
    while (qh < qt) {
      if (big && qh + 16 < qt) {
        // The vertices whose turn comes soon: their record; their list; the records of the
        // first vertices in it; the list of the first alive one of those, which will be the
        // partner; the records of the first vertices in that.
        PREFETCH(&R[Q[qh + 16] - 1]);
        PREFETCH(adj + R[Q[qh + 12] - 1].end);
        const u32* a8 = adj + R[Q[qh + 8] - 1].end;
        PREFETCH(&R[a8[0]]);
        PREFETCH(&R[a8[1]]);
        const u32* a4 = adj + R[Q[qh + 4] - 1].end;
        const u32 w4 = ks_alive(R[a4[0]].deg) ? a4[0] : a4[1];
        PREFETCH(adj + R[w4 - (w4 != 0)].end);
        const u32* a2 = adj + R[Q[qh + 2] - 1].end;
        const u32 w2 = ks_alive(R[a2[0]].deg) ? a2[0] : a2[1];
        const u32* b2 = adj + R[w2 - (w2 != 0)].end;
        PREFETCH(&R[b2[0]]);
        PREFETCH(&R[b2[1]]);
        PREFETCH(&R[b2[2]]);
      }
      const u32 u = Q[qh++];
      if (R[u].deg != 1) continue;  // it lost its neighbour in the meantime
      const u32 w = ks_first_alive(R, adj, u);
      if (!w) {  // cannot happen while the degrees are exact; kept as a guard
        R[u].deg = 0;
        ++c.nGuard;
        continue;
      }
      ks_match(R, u, w);
      ++matched;
      for (u32 e = R[w - 1].end, ee = R[w].end; e < ee; ++e) ks_dec1(R, Q, qt, adj[e]);
    }
    ks.qh = ks.top[1] = qt;  // the queue is empty; phase 2 goes on behind it
  }
  c.nRule1 = matched;
  u8* st = c.st;
  {
    u32 k2 = 0, k3 = 0, kernel = 0;  // (counted in registers: this loop runs over all vertices)
    for (u32 v = 1; v <= n; ++v) {
      const u32 d = R[v].deg;
      const u32 alive = (u32)ks_alive(d);
      st[v] = alive ? L_UN : L_ODD;
      kernel += alive;
      k2 += d == 2;
      k3 += d == 3;
    }
    c.nKernel = kernel;
    c.kdeg[2] = k2;
    c.kdeg[3] = k3;
    c.kdeg[4] = kernel - k2 - k3;
  }

  // ---- phase 2: min-degree greedy on the kernel ----
  u32* later = c.ksl[4];  // degree-2 vertices without a degree-2 neighbour
  u32 nlater = 0, hlater = 0;
  u32 cur2 = 1, cur3 = 1, nextv = 1;
  // The lists for degrees 2 and 3 are served first in, first out on kernels of low degree
  // (fewer than a third of the vertices with degree 4 or more: grids, road maps), where that
  // leaves a third fewer vertices without a partner; on the others last in, first out, as they
  // were at first (h2 and h3 stay 0 then).
  const bool fifo = c.kdeg[4] * 3 < c.nKernel;
  u32 h2 = 0, h3 = 0;
  for (;;) {
    while (ks.top[0]) {  // stranded vertices first
      const u32 u = ks.L[0][--ks.top[0]];
      ++c.nStranded;
      if (KS_RESCUE_DEPTH && ks_rescue(c, ks, u)) {
        ++matched;
        ++c.nRescued;
      }
    }
    u32 u, d;
    bool may_wait = false;
    // (An entry whose vertex no longer has the degree of its list is stale: such entries are
    // passed over here, in a loop of their own, without going round the whole selection.)
    if (ks.qh < ks.top[1]) {  // a vertex of degree 1: the exact rule again
      do u = Q[ks.qh++];
      while (R[u].deg != 1 && ks.qh < ks.top[1]);
      d = 1;
    } else if (h2 < ks.top[2]) {
      const u32* const L2 = ks.L[2];
      if (fifo) {
        do u = L2[h2++];
        while (R[u].deg != 2 && h2 < ks.top[2]);
      } else {
        u32 t = ks.top[2];
        do u = L2[--t];
        while (R[u].deg != 2 && h2 < t);
        ks.top[2] = t;
      }
      d = 2;
    } else if (cur2 <= n || hlater < nlater) {
      while (cur2 <= n && R[cur2].deg != 2) ++cur2;
      if (cur2 <= n) {
        u = cur2++;
        may_wait = true;
      } else {
        while (hlater < nlater && R[later[hlater]].deg != 2) ++hlater;
        if (hlater == nlater) continue;
        u = later[hlater++];
      }
      d = 2;
    } else if (h3 < ks.top[3]) {
      const u32* const L3 = ks.L[3];
      if (fifo) {
        do u = L3[h3++];
        while (R[u].deg != 3 && h3 < ks.top[3]);
      } else {
        u32 t = ks.top[3];
        do u = L3[--t];
        while (R[u].deg != 3 && h3 < t);
        ks.top[3] = t;
      }
      d = 3;
    } else {
      while (cur3 <= n && R[cur3].deg != 3) ++cur3;
      if (cur3 <= n) {
        u = cur3++;
        d = 3;
      } else {
        while (nextv <= n && !ks_alive(R[nextv].deg)) ++nextv;
        if (nextv > n) break;
        u = nextv;
        d = R[u].deg;
      }
    }
    if (R[u].deg != d) continue;  // stale entry
    const u32 e0 = R[u - 1].end, e1 = R[u].end;
    if (early) ks_fetch_early(R, adj, cidx, e0, e1);
    u32 best = 0;
    if (d == 1) {
      best = ks_first_alive(R, adj, u);
    } else if (d == 2) {
      // the two alive neighbours (one, if both edges go to the same vertex)
      u32 a = 0, b = 0;
      for (u32 e = e0; e < e1; ++e) {
        const u32 x = adj[e];
        if (!ks_alive(R[x].deg) || x == a) continue;
        if (!a) {
          a = x;
        } else {
          b = x;
          break;
        }
      }
      best = a;
      if (b) {
        const u32 da = R[a].deg, db = R[b].deg;
        if (may_wait && da > 2 && db > 2) {
          later[nlater++] = u;
          continue;
        }
        PREFETCH(adj + R[a - 1].end);
        PREFETCH(adj + R[b - 1].end);
        if (db < da) {
          best = b;
        } else if (da == 2 && db == 2) {
          // u lies on a path of degree-2 vertices: .. - a - u - b - ..  Count the degree-2
          // vertices on the side of a; if their number is even, u goes with b.
          u32 prev = u, cur = a, len = 1;
          while (len < KS_WALK) {
            u32 nxt = 0;
            for (u32 e = R[cur - 1].end, ee = R[cur].end; e < ee; ++e) {
              const u32 x = adj[e];
              if (ks_alive(R[x].deg) && x != prev) {
                nxt = x;
                break;
              }
            }
            if (!nxt || nxt == u || R[nxt].deg != 2) break;
            prev = cur;
            cur = nxt;
            ++len;
          }
          if (!(len & 1)) best = b;
        }
      }
    } else {
      u32 bd = 0x7FFFFFFFu;
      for (u32 e = e0; e < e1; ++e) {
        const u32 x = adj[e];
        const u32 dx = R[x].deg;
        if (dx - 1 < bd - 1) {  // alive (not 0, not matched) and smaller
          bd = dx;
          best = x;
        }
      }
    }
    if (!best) {  // cannot happen while the degrees are exact; kept as a guard
      R[u].deg = 0;
      ++c.nGuard;
      continue;
    }
    ks_match(R, u, best);
    ++matched;
    if (early) ks_fetch_early(R, adj, cidx, R[best - 1].end, R[best].end);
    if (d != 1)
      for (u32 e = e0; e < e1; ++e) ks_dec(R, adj, ks, adj[e]);
    for (u32 e = R[best - 1].end, ee = R[best].end; e < ee; ++e) ks_dec(R, adj, ks, adj[e]);
  }
  c.nGreedy = matched;
  // The search reads and writes the mates in M.  If it will not run (see forest_run: at most
  // one free vertex with edges), the pass that copies them there is saved, and the answer is
  // written from R[].deg.
  c.matesInR = !c.rootsUnknown && c.nStranded - c.nRescued + c.nGuard <= 1;
  if (!c.matesInR) {
    u32* M = c.M;
    for (u32 v = 1; v <= n; ++v) {
      const u32 d = R[v].deg;
      M[v] = d & KS_MATCHED ? d & ~KS_MATCHED : 0;
    }
  }
}
STAGE static void ks_init_near(Core& c) { ks_init_body(c, false); }
STAGE static void ks_init_far(Core& c) { ks_init_body(c, true); }
static inline void ks_init(Core& c) {
  if (c.cidx)
    ks_init_far(c);
  else
    ks_init_near(c);
}

// ------------------------------------------------------------------------------------------
// Stage 2: the forest.
// ------------------------------------------------------------------------------------------
static inline u32 uf_find(Core& c, u32 v) {
  if (!(c.st[v] & F_BLOS)) return v;
  u32* uf = c.uf;
  u32 p = uf[v];
  while (p != v) {  // path halving
    u32 g = uf[p];
    uf[v] = g;
    v = g;
    p = uf[v];
  }
  return v;
}

// The lowest common ancestor of the blossoms with bases a and b (same tree).
static u32 forest_lca(Core& c, u32 a, u32 b) {
  VRec* V = c.V;
  const u32* M = c.M;
  if (++c.stamp == 0) {  // the stamps wrapped around: forget all marks
    for (u32 v = 0; v <= c.n; ++v) V[v].mark = 0;
    c.stamp = 1;
  }
  const u32 stamp = c.stamp;
  for (;;) {
    if (a) {
      if (V[a].mark == stamp) return a;
      V[a].mark = stamp;
      u32 m = M[a];
      a = m ? uf_find(c, V[m].pred) : 0;
    }
    u32 t = a;
    a = b;
    b = t;
  }
}

// The bridge (v, other) closes a blossom with base l: every odd vertex between the blossom of v
// and l becomes even.
static void forest_shrink(Core& c, u32 v, u32 other, u32 l) {
  BRec* B = c.B;
  VRec* V = c.V;
  const u32* M = c.M;
  u8* st = c.st;
  u32 b = uf_find(c, v);
  while (b != l) {
    u32 u = M[b];
    u32 nb = uf_find(c, V[u].pred);
    st[u] = L_BEVEN | F_BLOS;
    B[u].bs = v;
    B[u].bt = other;
    c.uf[u] = l;
    st[b] |= F_BLOS;
    c.uf[b] = l;
    c.q[c.qt++] = u;
    b = nb;
  }
}

// Appends to P the vertices of the even alternating path from the even vertex x to target, an
// even vertex on the way from x to the root of its tree (the root itself, or the vertex below
// an odd vertex whose blossom path is being expanded).
static void forest_path(Core& c, u32 x, u32 target) {
  const u32 REV = 0xFFFFFFFFu;
  VRec* V = c.V;
  BRec* B = c.B;
  const u32* M = c.M;
  const u8* st = c.st;
  u32* P = c.P;
  u32* tk = c.tk;
  u32 plen = c.plen;
  u32 sp = 0;
  tk[sp++] = x;
  tk[sp++] = target;
  while (sp) {
    u32 b = tk[--sp];
    u32 a = tk[--sp];
    if (a == REV) {  // reverse P[b .. plen)
      u32 i = b, j = plen - 1;
      while (i < j) {
        u32 t = P[i];
        P[i] = P[j];
        P[j] = t;
        ++i;
        --j;
      }
      continue;
    }
    for (;;) {
      if (a == b) {
        P[plen++] = a;
        break;
      }
      if ((st[a] & LMASK) == L_EVEN) {
        u32 u = M[a];
        P[plen++] = a;
        P[plen++] = u;
        a = V[u].pred;
      } else {  // L_BEVEN: a, then the path from mate(a) down to bs(a), the bridge, bt(a) ... b
        P[plen++] = a;
        tk[sp++] = B[a].bt;
        tk[sp++] = b;
        tk[sp++] = REV;
        tk[sp++] = plen;
        tk[sp++] = B[a].bs;
        tk[sp++] = M[a];
        break;
      }
    }
  }
  c.plen = plen;
}

static inline void forest_kill(Core& c, u32 r) {
  VRec* V = c.V;
  u8* st = c.st;
  u32 nd = c.ndead;
  for (u32 v = r; v; v = V[v].next) {
    st[v] = L_ODD;
    c.dead[nd++] = v;
  }
  c.nKilled += nd - c.ndead;
  c.nLab -= nd - c.ndead;
  c.ndead = nd;
}

// The edge (y, z) joins even vertices of two trees: augment along root(y) .. y - z .. root(z).
static void forest_augment(Core& c, u32 y, u32 z) {
  VRec* V = c.V;
  u32* M = c.M;
  const u32 ry = V[y].tree, rz = V[z].tree;
  c.plen = 0;
  forest_path(c, y, ry);
  const u32 k1 = c.plen;
  forest_path(c, z, rz);
  const u32 k2 = c.plen;
  const u32* P = c.P;
  for (u32 i = 1; i + 1 < k1; i += 2) {
    u32 a = P[i], b = P[i + 1];
    M[a] = b;
    M[b] = a;
  }
  for (u32 i = k1 + 1; i + 1 < k2; i += 2) {
    u32 a = P[i], b = P[i + 1];
    M[a] = b;
    M[b] = a;
  }
  M[y] = z;
  M[z] = y;
  forest_kill(c, ry);
  forest_kill(c, rz);
  c.nfree -= 2;
  ++c.nAug;
}

// Adds the matched pair (z, w) to the tree of the even vertex y: z odd below y, w even below z.
static inline void forest_grow(Core& c, u32 y, u32 t, u32 z) {
  VRec* V = c.V;
  u8* st = c.st;
  const u32 w = c.M[z];
  st[z] = L_ODD;
  V[z].pred = y;
  V[z].tree = t;
  st[w] = L_EVEN;
  V[w].tree = t;
  V[V[t].pred].next = z;
  V[z].next = w;
  V[w].next = 0;
  V[t].pred = w;
  c.q[c.qt++] = w;
  c.nLab += 2;
}

static void forest_scan(Core& c, u32 y) {
  VRec* V = c.V;
  u8* st = c.st;
  const u32* adj = c.adj;
  const u32 ty = V[y].tree;
  u32 by = uf_find(c, y);
  for (u32 e = c.R[y - 1].end, ee = c.R[y].end; e < ee; ++e) {
    const u32 z = adj[e];
    const u8 s = st[z];
    if ((s & LMASK) == L_ODD) continue;
    if ((s & LMASK) == L_UN) {
      forest_grow(c, y, ty, z);
    } else {
      const u32 bz = uf_find(c, z);
      if (bz == by) continue;
      if (V[z].tree != ty) {
        forest_augment(c, y, z);
        return;
      }
      const u32 l = forest_lca(c, by, bz);
      forest_shrink(c, y, z, l);
      forest_shrink(c, z, y, l);
      st[l] |= F_BLOS;
      c.uf[l] = l;
      by = l;
      ++c.nBlossom;
    }
  }
}

// The queue is empty: the vertices of the trees that died leave the forest, and those next to
// an even vertex of a living tree are grafted onto it.
static void forest_revive(Core& c) {
  VRec* V = c.V;
  u8* st = c.st;
  const u32* adj = c.adj;
  const KRec* R = c.R;
  const u32 nd = c.ndead;
  const u32* dead = c.dead;
  c.ndead = 0;
  c.qh = c.qt = 0;
  for (u32 i = 0; i < nd; ++i) st[dead[i]] = L_UN;
  if (c.nLab * FOREST_SIDE < nd) {
    // Far more died than lives (late in a search two trees can hold most of the kernel when
    // they meet).  Then it is cheaper to ask from the other side: the even vertices of the
    // living trees go back on the queue and are scanned once more, which grows them onto
    // whatever is unlabelled next to them.  (A scan costs several times what the question
    // "have you an even neighbour" costs a dead vertex: hence the factor.)  roots: the free vertices the search began with;
    // those that are still free are the roots of the living trees.
    const u32* roots = c.ksl[0];
    const u32* M = c.M;
    for (u64 k = 0; k < c.nRoots; ++k) {
      const u32 r = roots[k];
      if (M[r]) continue;
      for (u32 v = r; v; v = V[v].next) {
        if (st[v] & 1) {
          c.q[c.qt++] = v;
          ++c.nRescan;
        }
      }
    }
  } else {
    for (u32 i = 0; i < nd; ++i) {
      if (c.big && i + FOREST_AHEAD < nd) {  // the records and lists of the dead vertices to come
        PREFETCH(&R[dead[i + FOREST_AHEAD] - 1]);
        PREFETCH(adj + R[dead[i + FOREST_AHEAD / 2] - 1].end);
      }
      const u32 v = dead[i];
      if (st[v] != L_UN) continue;
      for (u32 e = R[v - 1].end, ee = R[v].end; e < ee; ++e) {
        const u32 y = adj[e];
        if (st[y] & 1) {
          forest_grow(c, y, V[y].tree, v);
          ++c.nGraft;
          break;
        }
      }
    }
  }
  ++c.nRounds;
}

// On entry: M is a matching; st[v] is L_UN for the vertices that take part and L_ODD for the
// others, which must be matched among themselves or unmatched for good (see ks_init); V[].mark
// is zero.
STAGE static void forest_run(Core& c) {
  VRec* V = c.V;
  u8* st = c.st;
  const u32 n = c.n;
  const KRec* R = c.R;
  const u32* M = c.M;
  c.qh = c.qt = 0;
  c.ndead = 0;
  c.nfree = 0;
  // The free vertices of the kernel are the stranded ones that were not rescued (ks_init).  An
  // augmenting path needs two free vertices that have edges: with fewer there is nothing to do,
  // not even to look for them.
  c.nRoots = c.nStranded - c.nRescued + c.nGuard;
  if (c.nRoots <= 1 && !c.rootsUnknown) return;
  u32* roots = c.ksl[0];
  for (u32 v = 1; v <= n; ++v) {
    // roots: the free vertices that take part and have edges
    if (M[v] || st[v] != L_UN || R[v].end == R[v - 1].end) continue;
    st[v] = L_EVEN;
    V[v].tree = v;
    V[v].next = 0;
    V[v].pred = v;
    c.q[c.qt++] = v;
    roots[c.nfree++] = v;
  }
  c.nRoots = c.nfree;
  c.nLab = c.nfree;
  if (c.nfree <= 1) return;
  const u32* adj = c.adj;
  for (;;) {
    while (c.qh < c.qt) {
      const u32 y = c.q[c.qh++];
      if (c.big && c.qh + 4 < c.qt) {  // the vertices whose turn comes soon: fetch what it will need
        PREFETCH(&R[c.q[c.qh + 4] - 1]);
        PREFETCH(adj + R[c.q[c.qh + 1] - 1].end);
      }
      if (!(st[y] & 1)) continue;  // its tree died
      ++c.nScan;
      forest_scan(c, y);
      if (c.nfree <= 1) return;
    }
    if (!c.ndead) break;
    forest_revive(c);
  }
}
