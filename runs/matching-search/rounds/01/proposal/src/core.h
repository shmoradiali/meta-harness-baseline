// core.h -- maximum cardinality matching in a general graph: the two matching stages.
//
//   ks_init     Reduction and greedy.  Phase 1 applies the degree-1 rule (match a vertex that
//               has one neighbour left with that neighbour) until it no longer applies; the
//               rule is exact, so what is left (the "kernel") can be solved on its own.
//               Phase 2 builds a maximal matching of the kernel by a min-degree greedy: take a
//               vertex of the smallest current degree and match it with its neighbour of the
//               smallest current degree.  Phase 2 is a heuristic: it only decides where the
//               exact stage starts.
//   forest_run  The exact stage, on the kernel.  All free vertices are roots of alternating
//               trees that grow at the same time (one FIFO queue of even vertices) with
//               Edmonds' blossom shrinking.  An edge between even vertices of two different
//               trees is an augmenting path: it is augmented at once and the two trees die.
//               Their vertices stay blocked until the queue runs empty; then they are put back
//               ("revived"): each one that has an even neighbour in a living tree is grafted
//               onto that tree, and the search goes on.  The search ends when the queue is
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
// F_BLOS: the vertex is in a non-trivial blossom and B[v].uf is valid.
enum { L_UN = 0, L_EVEN = 1, L_ODD = 2, L_BEVEN = 3, LMASK = 3, F_BLOS = 4 };

#ifndef KS_DCAP
#define KS_DCAP 3  // degrees 1..KS_DCAP have a stack; larger ones are taken in vertex order
#endif
#ifndef KS_WALK
#define KS_WALK 64  // longest piece of a degree-2 path that is walked to find its parity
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
  u32 uf;      // union-find parent (valid if F_BLOS)
  u32 bs, bt;  // bridge (valid if L_BEVEN)
  u32 spare;
};

struct Core {
  u32 n = 0;
  KRec* R = nullptr;         // n + 2 entries (0 .. n+1)
  const u32* adj = nullptr;
  u32* M = nullptr;    // n + 1: mate, 0 = free (written by ks_init, kept by forest_run)
  VRec* V = nullptr;   // n + 1, zero
  BRec* B = nullptr;   // n + 1
  u8* st = nullptr;    // n + 1, zero
  u32* stk = nullptr;  // KS_DCAP * (n + 1) (ks_init)
  u32* q = nullptr;    // n + 1
  u32* dead = nullptr;  // n + 1
  u32* P = nullptr;    // n + 2
  u32* tk = nullptr;   // 4 n + 16

  u32 qh = 0, qt = 0, ndead = 0, plen = 0, stamp = 0;
  u64 nfree = 0;
  // statistics
  u64 nAug = 0, nBlossom = 0, nGraft = 0, nRounds = 0, nKilled = 0, nScan = 0, nGreedy = 0;
  u64 nRule1 = 0, nKernel = 0, nRoots = 0;
};

#define PREFETCH(p) __builtin_prefetch((p))

// ------------------------------------------------------------------------------------------
// Stage 1: reduction by the degree-1 rule, then a min-degree greedy.
//
// The degree of a vertex is the number of its edges to "alive" vertices: unmatched vertices
// that still have such an edge themselves.  A vertex whose degree drops to d <= KS_DCAP is
// pushed on the stack of d; an entry is valid while the degree still is d.  Degrees only fall,
// so a vertex is pushed at most once per stack.
//
// Phase 1 applies only the degree-1 rule: a vertex with one alive neighbour is matched with
// it.  The rule is exact (some maximum matching of the remaining graph contains that edge), and
// a vertex whose degree drops to 0 is unmatched in that maximum matching.  So the vertices
// that are alive after phase 1 induce a "kernel" K with
//      maximum matching of G  =  matches of phase 1  +  maximum matching of K,
// and everything after phase 1 (the greedy of phase 2 and the exact search) only has to deal
// with K: the other vertices get the label L_ODD for good, which makes the search ignore them.
//
// Phase 2 is a heuristic on K: take a vertex of the smallest degree (the smallest among those
// of degree <= KS_DCAP; if there is none, the next alive vertex in the order of the names) and
// match it with its alive neighbour of the smallest degree.  For a vertex of degree 2 on a
// path of degree-2 vertices the neighbour is chosen so that the path is cut into even pieces.
//
// On entry R[v].deg is the degree of v in the graph (the number of entries of its list).
// ------------------------------------------------------------------------------------------
struct KsStacks {
  u32* S[KS_DCAP + 1];
  u32 top[KS_DCAP + 1];
  u32 sink[2];
};

static inline bool ks_alive(u32 d) { return (int32_t)d > 0; }

// x lost an alive neighbour.
static inline void ks_dec(KRec* R, const u32* adj, KsStacks& ks, u32 x) {
  u32 dx = R[x].deg;
  dx -= (u32)ks_alive(dx);
  R[x].deg = dx;
  const u32 cls = dx - 1 < KS_DCAP ? dx : 0;  // 0: no stack (dead, matched, or a large degree)
  ks.S[cls][ks.top[cls]] = x;
  ks.top[cls] += cls != 0;
  PREFETCH(adj + (cls ? R[x - 1].end : 0));  // it will be looked at soon
}

static inline void ks_match(KRec* R, u32 u, u32 w) {
  R[u].deg = KS_MATCHED | w;
  R[w].deg = KS_MATCHED | u;
}

static void ks_init(Core& c) {
  const u32 n = c.n;
  KRec* R = c.R;
  const u32* adj = c.adj;
  KsStacks ks;
  ks.S[0] = ks.sink;
  ks.top[0] = 0;
  for (u32 d = 1; d <= KS_DCAP; ++d) {
    ks.S[d] = c.stk + (size_t)(d - 1) * ((size_t)n + 1);
    ks.top[d] = 0;
  }
  // The stacks only get the vertices whose degree drops to d.  Those that have degree d from
  // the start are found by a cursor per d that runs over all vertices once.
  u32 cur[KS_DCAP + 1];
  for (u32 d = 0; d <= KS_DCAP; ++d) cur[d] = 1;
  u64 matched = 0;

  // ---- phase 1: the degree-1 rule ----
  {
    // The vertices that the cursor finds wait in a small ring, so that what their turn needs
    // can be fetched ahead: their list, then the record of their neighbour, then its list.
    enum { RING = 16 };
    u32 ring[RING];
    u32 rh = 0, rt = 0;
    u32 c1 = 1;
    for (;;) {
      u32 u;
      if (ks.top[1]) {
        u = ks.S[1][--ks.top[1]];
      } else {
        while (rt - rh < RING && c1 <= n) {
          if (R[c1].deg == 1) {
            ring[rt++ % RING] = c1;
            PREFETCH(adj + R[c1 - 1].end);
          }
          ++c1;
        }
        if (rh == rt) break;
        if (rt - rh > 10) PREFETCH(&R[adj[R[ring[(rh + 10) % RING] - 1].end]]);
        if (rt - rh > 5) PREFETCH(adj + R[adj[R[ring[(rh + 5) % RING] - 1].end] - 1].end);
        u = ring[rh++ % RING];
      }
      if (R[u].deg != 1) continue;
      u32 w = 0;
      for (u32 e = R[u - 1].end, ee = R[u].end; e < ee; ++e) {
        const u32 x = adj[e];
        if (ks_alive(R[x].deg)) {
          w = x;
          break;
        }
      }
      if (!w) {  // cannot happen while the degrees are exact; kept as a guard
        R[u].deg = 0;
        continue;
      }
      ks_match(R, u, w);
      ++matched;
      for (u32 e = R[w - 1].end, ee = R[w].end; e < ee; ++e) ks_dec(R, adj, ks, adj[e]);
    }
    cur[1] = n + 1;
  }
  c.nRule1 = matched;
  {
    u8* st = c.st;
    u64 kernel = 0;
    for (u32 v = 1; v <= n; ++v) {
      const u32 alive = (u32)ks_alive(R[v].deg);
      st[v] = alive ? L_UN : L_ODD;
      kernel += alive;
    }
    c.nKernel = kernel;
  }

  // ---- phase 2: min-degree greedy on the kernel ----
  // Among the vertices that have degree 2 from the start, those with a neighbour of degree 2
  // come first (the ends of chains: starting a chain at its end leaves no gap in it); the
  // others wait in `later` (the queue of the search, which is not in use yet).
  u32* later = c.q;
  u32 nlater = 0, hlater = 0;
  u32 nextv = 1;
  for (;;) {
    u32 u = 0, d;
    bool stale = false, may_wait = false;
    for (d = 1; d <= KS_DCAP; ++d) {
      if (ks.top[d]) {
        u = ks.S[d][--ks.top[d]];
        stale = R[u].deg != d;
        break;
      }
      u32 v = cur[d];
      while (v <= n && R[v].deg != d) ++v;
      if (v <= n) {
        cur[d] = v + 1;
        u = v;
        may_wait = d == 2;
        break;
      }
      cur[d] = v;
      if (d == 2) {
        while (hlater < nlater && R[later[hlater]].deg != 2) ++hlater;
        if (hlater < nlater) {
          u = later[hlater++];
          break;
        }
      }
    }
    if (stale) continue;
    if (!u) {
      while (nextv <= n && !ks_alive(R[nextv].deg)) ++nextv;
      if (nextv > n) break;
      u = nextv;
      d = R[u].deg;
    }
    const u32 e0 = R[u - 1].end, e1 = R[u].end;
    u32 best = 0;
    if (d == 1) {
      for (u32 e = e0; e < e1; ++e) {
        const u32 x = adj[e];
        if (ks_alive(R[x].deg)) {
          best = x;
          break;
        }
      }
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
          u32 prev = u, cur2 = a, len = 1;
          while (len < KS_WALK) {
            u32 nxt = 0;
            for (u32 e = R[cur2 - 1].end, ee = R[cur2].end; e < ee; ++e) {
              const u32 x = adj[e];
              if (ks_alive(R[x].deg) && x != prev) {
                nxt = x;
                break;
              }
            }
            if (!nxt || nxt == u || R[nxt].deg != 2) break;
            prev = cur2;
            cur2 = nxt;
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
      continue;
    }
    ks_match(R, u, best);
    ++matched;
    if (d != 1)
      for (u32 e = e0; e < e1; ++e) ks_dec(R, adj, ks, adj[e]);
    for (u32 e = R[best - 1].end, ee = R[best].end; e < ee; ++e) ks_dec(R, adj, ks, adj[e]);
  }
  c.nGreedy = matched;
  {
    u32* M = c.M;
    for (u32 v = 1; v <= n; ++v) {
      const u32 d = R[v].deg;
      M[v] = d & KS_MATCHED ? d & ~KS_MATCHED : 0;
    }
  }
}

// ------------------------------------------------------------------------------------------
// Stage 2: the forest.
// ------------------------------------------------------------------------------------------
static inline u32 uf_find(Core& c, u32 v) {
  if (!(c.st[v] & F_BLOS)) return v;
  BRec* B = c.B;
  u32 p = B[v].uf;
  while (p != v) {  // path halving
    u32 g = B[p].uf;
    B[v].uf = g;
    v = g;
    p = B[v].uf;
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
    B[u].uf = l;
    st[b] |= F_BLOS;
    B[b].uf = l;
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
      c.B[l].uf = l;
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
  for (u32 i = 0; i < nd; ++i) {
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
  ++c.nRounds;
}

// On entry: M is a matching; st[v] is L_UN for the vertices that take part and L_ODD for the
// others, which must be matched among themselves or unmatched for good (see ks_init); V[].mark
// is zero.
static void forest_run(Core& c) {
  VRec* V = c.V;
  u8* st = c.st;
  const u32 n = c.n;
  const KRec* R = c.R;
  const u32* M = c.M;
  c.qh = c.qt = 0;
  c.ndead = 0;
  c.nfree = 0;
  for (u32 v = 1; v <= n; ++v) {
    // roots: the free vertices that take part and have edges
    if (M[v] || st[v] != L_UN || R[v].end == R[v - 1].end) continue;
    st[v] = L_EVEN;
    V[v].tree = v;
    V[v].next = 0;
    V[v].pred = v;
    c.q[c.qt++] = v;
    ++c.nfree;
  }
  c.nRoots = c.nfree;
  if (c.nfree <= 1) return;  // an augmenting path needs two free vertices that have edges
  const u32* adj = c.adj;
  for (;;) {
    while (c.qh < c.qt) {
      const u32 y = c.q[c.qh++];
      if (c.qh + 4 < c.qt) {  // the vertices whose turn comes soon: fetch what it will need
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
