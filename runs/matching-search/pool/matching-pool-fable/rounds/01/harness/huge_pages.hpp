// An allocator for the large arrays of the solver.
//
// The algorithm jumps around in arrays of tens or hundreds of megabytes (the
// vertex records, the labels, the adjacency lists, the queue of even-even
// edges).  With the usual 4 KB pages most of these accesses also miss the
// translation cache of the processor.  Linux can back memory with 2 MB pages
// ("transparent huge pages"), but on many systems only where a program asks
// for it.  This allocator aligns large arrays to 2 MB and asks.
//
// This is a hint about memory only: it has no influence on the steps of the
// algorithm or on the answer, and where huge pages are not available nothing
// changes.

#ifndef MCM_HUGE_PAGES_HPP
#define MCM_HUGE_PAGES_HPP

#include <cstddef>
#include <cstdlib>
#include <new>

#if defined(__linux__)
#include <sys/mman.h>
#endif

namespace mcm {

template <class T>
struct HugePageAllocator {
  typedef T value_type;

  HugePageAllocator() = default;
  template <class U>
  HugePageAllocator(const HugePageAllocator<U>&) {}

  T* allocate(std::size_t n) {
    static_assert(alignof(T) <= 64, "alignment of T is not supported");
    const std::size_t hugePage = static_cast<std::size_t>(2) << 20;
    if (n > (static_cast<std::size_t>(-1) - hugePage) / sizeof(T))
      throw std::bad_alloc();
    const std::size_t bytes = n * sizeof(T);
    void* p;
    if (bytes >= hugePage) {
      const std::size_t rounded = (bytes + hugePage - 1) & ~(hugePage - 1);
      p = std::aligned_alloc(hugePage, rounded);
      if (!p) throw std::bad_alloc();
#if defined(__linux__) && defined(MADV_HUGEPAGE)
      madvise(p, rounded, MADV_HUGEPAGE);  // a hint; failure does not matter
#endif
    } else {
      // small arrays: aligned to a cache line (enough for every T used)
      const std::size_t line = 64;
      const std::size_t rounded =
          bytes == 0 ? line : (bytes + line - 1) & ~(line - 1);
      p = std::aligned_alloc(line, rounded);
      if (!p) throw std::bad_alloc();
    }
    return static_cast<T*>(p);
  }

  void deallocate(T* p, std::size_t) { std::free(p); }

  template <class U>
  bool operator==(const HugePageAllocator<U>&) const {
    return true;
  }
  template <class U>
  bool operator!=(const HugePageAllocator<U>&) const {
    return false;
  }
};

}  // namespace mcm

#endif  // MCM_HUGE_PAGES_HPP
