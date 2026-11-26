// Test oracle, independent of the solver: is a given matching maximum?
//
// By Berge's theorem a matching is maximum iff there is no augmenting path.
// One search of Edmonds' algorithm is run from all unmatched vertices at once
// (alternating forest, blossoms shrunk with a union-find structure).  The
// search finds an edge between even vertices of two different trees iff an
// augmenting path exists.  This is the test the statement describes for the
// checker; the code here was written for the tests and shares nothing with
// src/.

#ifndef MCM_TESTS_EDMONDS_CHECK_HPP
#define MCM_TESTS_EDMONDS_CHECK_HPP

#include <cstdint>
#include <vector>

namespace mcmtest {

class EdmondsCheck {
 public:
  // CSR graph without self-loops; mate[v] = partner or -1.
  EdmondsCheck(int n, const uint32_t* off, const int* adj, const int* mate)
      : n_(n), off_(off), adj_(adj), mate_(mate) {}

  // true iff the matching admits an augmenting path (is not maximum)
  bool hasAugmentingPath() {
    rep_.resize(n_);
    for (int v = 0; v < n_; ++v) rep_[v] = v;
    label_.assign(n_, 0);
    parent_.assign(n_, -1);
    seen_.assign(n_, 0);
    stamp_ = 0;
    std::vector<int> queue;
    queue.reserve(n_);
    for (int v = 0; v < n_; ++v) {
      if (mate_[v] < 0) {
        label_[v] = kEven;
        queue.push_back(v);
      }
    }
    for (size_t head = 0; head < queue.size(); ++head) {
      const int v = queue[head];
      for (uint32_t e = off_[v]; e < off_[v + 1]; ++e) {
        const int w = adj_[e];
        if (label_[w] == 0) {
          // w is matched and not in the forest: w becomes odd, its mate even
          label_[w] = kOdd;
          parent_[w] = v;
          const int m = mate_[w];
          label_[m] = kEven;
          queue.push_back(m);
          continue;
        }
        if (label_[w] != kEven) continue;
        const int bv = find(v), bw = find(w);
        if (bv == bw) continue;
        const int lca = commonAncestor(bv, bw);
        if (lca < 0) return true;  // even vertices of two different trees
        shrink(bv, lca, queue);
        shrink(bw, lca, queue);
      }
    }
    return false;
  }

 private:
  enum { kEven = 1, kOdd = 2 };

  int find(int v) {
    while (rep_[v] != v) {
      rep_[v] = rep_[rep_[v]];
      v = rep_[v];
    }
    return v;
  }

  // The representative of a blossom is its base.  The blossom above the
  // blossom with base b in the forest (or -1 for a root).
  int up(int b) {
    const int m = mate_[b];
    if (m < 0) return -1;
    return find(parent_[m]);
  }

  int commonAncestor(int a, int c) {
    ++stamp_;
    seen_[a] = stamp_;
    seen_[c] = stamp_;
    bool aMoves = true, cMoves = true;
    while (aMoves || cMoves) {
      if (aMoves) {
        const int nxt = up(a);
        if (nxt < 0) {
          aMoves = false;
        } else {
          a = nxt;
          if (seen_[a] == stamp_) return a;
          seen_[a] = stamp_;
        }
      }
      if (cMoves) {
        const int nxt = up(c);
        if (nxt < 0) {
          cMoves = false;
        } else {
          c = nxt;
          if (seen_[c] == stamp_) return c;
          seen_[c] = stamp_;
        }
      }
    }
    return -1;
  }

  void shrink(int b, int lca, std::vector<int>& queue) {
    while (b != lca) {
      const int odd = mate_[b];
      const int nxt = find(parent_[odd]);
      rep_[b] = lca;
      rep_[odd] = lca;
      label_[odd] = kEven;
      queue.push_back(odd);
      b = nxt;
    }
  }

  int n_;
  const uint32_t* off_;
  const int* adj_;
  const int* mate_;
  std::vector<int> rep_, label_, parent_, seen_;
  int stamp_ = 0;
};

}  // namespace mcmtest

#endif  // MCM_TESTS_EDMONDS_CHECK_HPP
