#ifndef NEGSSSP_RESEARCH_RADIX_HEAP_H
#define NEGSSSP_RESEARCH_RADIX_HEAP_H

#include <algorithm>
#include <array>
#include <bit>
#include <cassert>
#include <cstddef>
#include <cstdint>
#include <limits>
#include <utility>
#include <vector>

// Fixed-width monotone unsigned-key heaps.  Every inserted/decreased key must
// be at least last_key(); this is the usual Dijkstra invariant.  bucket 0
// contains keys equal to last_; bucket i contains msb(key XOR last_)+1 == i.
// Refilling bucket 0 takes the minimum from the lowest nonempty bucket and
// redistributes that bucket strictly downward.  This remains valid for all
// uint64 keys, including UINT64_MAX (no artificial infinity is used).
namespace negsssp_radix {

inline unsigned bucket_of(uint64_t key, uint64_t last) noexcept {
    return std::bit_width(key ^ last);
}

template<class Index = uint32_t>
class IndexedHeap64 {
    static constexpr Index none = std::numeric_limits<Index>::max();
    static constexpr uint8_t absent = 255;
    const std::vector<uint64_t>& key_;
    std::array<Index,65> head_;
    std::vector<Index> next_, previous_;
    std::vector<uint8_t> bucket_;
    uint64_t last_ = 0, nonempty_ = 0;
    size_t size_ = 0;

    void link(Index v, unsigned b) noexcept {
        previous_[v] = none;
        next_[v] = head_[b];
        if(head_[b] != none) previous_[head_[b]] = v;
        head_[b] = v; bucket_[v] = static_cast<uint8_t>(b);
        if(b) nonempty_ |= uint64_t(1) << (b - 1);
    }
    void unlink(Index v) noexcept {
        const unsigned b = bucket_[v];
        if(previous_[v] == none) head_[b] = next_[v];
        else next_[previous_[v]] = next_[v];
        if(next_[v] != none) previous_[next_[v]] = previous_[v];
        if(b && head_[b] == none) nonempty_ &= ~(uint64_t(1) << (b - 1));
    }
    void refill() noexcept {
        assert(nonempty_);
        const unsigned b = std::countr_zero(nonempty_) + 1;
        uint64_t minimum = std::numeric_limits<uint64_t>::max();
        for(Index v = head_[b]; v != none; v = next_[v])
            minimum = std::min(minimum,key_[v]);
        last_ = minimum;
        Index v = head_[b];
        head_[b] = none;
        nonempty_ &= ~(uint64_t(1) << (b - 1));
        while(v != none) {
            const Index following = next_[v];
            const unsigned target = bucket_of(key_[v],last_);
            assert(target < b);
            link(v,target); v = following;
        }
    }

public:
    explicit IndexedHeap64(const std::vector<uint64_t>& key) :
        key_(key), next_(key.size(),none), previous_(key.size(),none),
        bucket_(key.size(),absent) {
        assert(key.size() <= size_t(none));
        head_.fill(none);
    }
    bool empty() const noexcept { return size_ == 0; }
    size_t size() const noexcept { return size_; }
    uint64_t last_key() const noexcept { return last_; }
    bool contains(Index v) const noexcept { return bucket_[v] != absent; }

    // The client first writes the NEW key to key_[v].  For an already queued
    // vertex it must be a decrease.  In Dijkstra no popped vertex is reinserted.
    // With that use, each vertex's bucket number only decreases, so there are
    // at most 64 redistribution visits per vertex, plus O(1) per update.
    void update(Index v) noexcept {
        assert(size_t(v) < key_.size() && key_[v] >= last_);
        const unsigned b = bucket_of(key_[v],last_);
        if(bucket_[v] != absent) {
            assert(b <= bucket_[v]);
            if(b == bucket_[v]) return;
            unlink(v);
        } else ++size_;
        link(v,b);
    }
    Index pop() noexcept {
        assert(size_);
        if(head_[0] == none) refill();
        const Index v = head_[0];
        unlink(v); bucket_[v] = absent; --size_;
        return v;
    }
};

// Lazy reference/alternative: vector buckets have good sequential locality,
// but duplicate entries need O(m) memory.  Each push can move down at most 64
// buckets, so total work is O(64 * pushes), regardless of ties or duplicates.
template<class Index = uint32_t>
class LazyHeap64 {
public:
    struct Entry { uint64_t key; Index value; };
private:
    std::array<std::vector<Entry>,65> buckets_;
    uint64_t last_ = 0, nonempty_ = 0;
    size_t size_ = 0;
    void refill() {
        assert(nonempty_);
        const unsigned b = std::countr_zero(nonempty_) + 1;
        uint64_t minimum = std::numeric_limits<uint64_t>::max();
        for(const Entry& e : buckets_[b]) minimum = std::min(minimum,e.key);
        last_ = minimum;
        nonempty_ &= ~(uint64_t(1) << (b - 1));
        for(const Entry& e : buckets_[b]) {
            const unsigned target = bucket_of(e.key,last_);
            assert(target < b);
            buckets_[target].push_back(e);
            if(target) nonempty_ |= uint64_t(1) << (target - 1);
        }
        buckets_[b].clear();
    }
public:
    bool empty() const noexcept { return size_ == 0; }
    size_t size() const noexcept { return size_; }
    uint64_t last_key() const noexcept { return last_; }
    void push(uint64_t key, Index value) {
        assert(key >= last_);
        const unsigned b = bucket_of(key,last_);
        buckets_[b].push_back({key,value}); ++size_;
        if(b) nonempty_ |= uint64_t(1) << (b - 1);
    }
    Entry pop() {
        assert(size_);
        if(buckets_[0].empty()) refill();
        Entry result = buckets_[0].back(); buckets_[0].pop_back(); --size_;
        return result;
    }
};

} // namespace negsssp_radix
#endif
