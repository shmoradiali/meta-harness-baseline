#pragma once

#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <limits>
#include <stdexcept>
#include <string>
#include <vector>

// External DIMACS counts and labels have no machine-word bound.  Ordinary
// inputs stay in small_; only values greater than UINT64_MAX allocate limbs.
// Limbs are little-endian, and a nonempty vector always has at least two limbs.
class Natural {
    uint64_t small_ = 0;
    std::vector<uint64_t> limbs_;

    size_t limb_count() const { return limbs_.empty() ? 1 : limbs_.size(); }
    uint64_t limb(size_t i) const {
        return limbs_.empty() ? (i == 0 ? small_ : 0)
                              : (i < limbs_.size() ? limbs_[i] : 0);
    }
    void normalize() {
        while (!limbs_.empty() && limbs_.back() == 0) limbs_.pop_back();
        if (limbs_.size() == 1) {
            small_ = limbs_[0];
            limbs_.clear();
        } else if (limbs_.empty()) small_ = 0;
    }
    static int compare(const Natural& a, const Natural& b) {
        const size_t an = a.limb_count(), bn = b.limb_count();
        if (an != bn) return an < bn ? -1 : 1;
        for (size_t i = an; i != 0; --i) {
            const uint64_t av = a.limb(i - 1), bv = b.limb(i - 1);
            if (av != bv) return av < bv ? -1 : 1;
        }
        return 0;
    }

public:
    // Intentionally implicit: native counts may participate in exact arithmetic
    // and comparisons without narrowing the arbitrary-precision operand.
    Natural(uint64_t value = 0) : small_(value) {}
    bool is_zero() const { return limbs_.empty() && small_ == 0; }
    bool fits_u64() const { return limbs_.empty(); }
    uint64_t u64() const {
        if (!fits_u64()) throw std::overflow_error("Natural does not fit uint64");
        return small_;
    }

    void append_digit(unsigned digit) {
        if (digit > 9) throw std::invalid_argument("invalid Natural digit");
        if (limbs_.empty()) {
            const __uint128_t value = __uint128_t(small_) * 10 + digit;
            small_ = uint64_t(value);
            if (value >> 64) limbs_ = {small_, uint64_t(value >> 64)};
            return;
        }
        uint64_t carry = digit;
        for (uint64_t& value : limbs_) {
            const __uint128_t next = __uint128_t(value) * 10 + carry;
            value = uint64_t(next);
            carry = uint64_t(next >> 64);
        }
        if (carry) limbs_.push_back(carry);
    }

    Natural& operator+=(const Natural& other) {
        if (limbs_.empty() && other.limbs_.empty()) {
            const __uint128_t total = __uint128_t(small_) + other.small_;
            small_ = uint64_t(total);
            if (total >> 64) limbs_ = {small_, uint64_t(total >> 64)};
            return *this;
        }
        if (limbs_.empty()) {
            const uint64_t old_small = small_;
            *this = other;
            return *this += Natural(old_small);
        }
        const size_t count = std::max(limbs_.size(), other.limb_count());
        limbs_.resize(count, 0);
        uint64_t carry = 0;
        for (size_t i = 0; i < count; ++i) {
            const __uint128_t sum = __uint128_t(limbs_[i]) + other.limb(i) + carry;
            limbs_[i] = uint64_t(sum);
            carry = uint64_t(sum >> 64);
        }
        if (carry) limbs_.push_back(carry);
        return *this;
    }

    Natural& operator-=(const Natural& other) {
        if (*this < other) throw std::underflow_error("negative Natural result");
        if (limbs_.empty()) {
            small_ -= other.small_;
            return *this;
        }
        uint64_t borrow = 0;
        const size_t count = limbs_.size();
        for (size_t i = 0; i < count; ++i) {
            const uint64_t old = limbs_[i];
            const __uint128_t subtrahend = __uint128_t(other.limb(i)) + borrow;
            limbs_[i] = uint64_t(__uint128_t(old) - subtrahend);
            borrow = __uint128_t(old) < subtrahend;
        }
        normalize();
        return *this;
    }

    friend Natural operator+(Natural a, const Natural& b) { return a += b; }
    friend Natural operator-(Natural a, const Natural& b) { return a -= b; }
    friend bool operator<(const Natural& a, const Natural& b) { return compare(a, b) < 0; }
    friend bool operator>(const Natural& a, const Natural& b) { return compare(a, b) > 0; }
    friend bool operator<=(const Natural& a, const Natural& b) { return compare(a, b) <= 0; }
    friend bool operator>=(const Natural& a, const Natural& b) { return compare(a, b) >= 0; }
    friend bool operator==(const Natural& a, const Natural& b) { return compare(a, b) == 0; }
    friend bool operator!=(const Natural& a, const Natural& b) { return compare(a, b) != 0; }

    std::string str() const {
        if (limbs_.empty()) return std::to_string(small_);
        std::vector<uint64_t> work = limbs_;
        std::vector<uint32_t> decimal;
        constexpr uint64_t base = 1000000000;
        while (!work.empty()) {
            uint64_t remainder = 0;
            for (size_t i = work.size(); i != 0; --i) {
                const __uint128_t dividend = (__uint128_t(remainder) << 64) | work[i - 1];
                work[i - 1] = uint64_t(dividend / base);
                remainder = uint64_t(dividend % base);
            }
            decimal.push_back(uint32_t(remainder));
            while (!work.empty() && work.back() == 0) work.pop_back();
        }
        std::string result = std::to_string(decimal.back());
        for (size_t i = decimal.size() - 1; i != 0; --i) {
            const std::string block = std::to_string(decimal[i - 1]);
            result.append(9 - block.size(), '0');
            result += block;
        }
        return result;
    }
};
