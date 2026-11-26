#ifndef NEGSSSP_WEIGHT_H
#define NEGSSSP_WEIGHT_H

// Small, dependency-free signed 256-bit integer.  The magnitude has four
// little-endian 64-bit limbs.  All operations are exact and checked; there is
// no wrapping arithmetic.  This is used only by the guaranteed slow path.
// Original 32-bit weights and int-indexed graphs need fewer than 200 bits in
// that path (including n^2 threshold scaling and Johnson potentials).

#include <algorithm>
#include <cstdint>
#include <limits>
#include <ostream>
#include <stdexcept>
#include <string>
#include <type_traits>
#include <utility>

namespace guaranteed {

class Weight {
    uint64_t limb_[4] = {0, 0, 0, 0};
    bool negative_ = false;

    bool zero() const { return !(limb_[0] | limb_[1] | limb_[2] | limb_[3]); }
    void normalize() { if (zero()) negative_ = false; }
    static int abs_compare(const Weight& a, const Weight& b) {
        for (int i = 3; i >= 0; --i)
            if (a.limb_[i] != b.limb_[i]) return a.limb_[i] < b.limb_[i] ? -1 : 1;
        return 0;
    }
    static Weight abs_add(const Weight& a, const Weight& b) {
        Weight c; unsigned __int128 carry = 0;
        for (int i = 0; i < 4; ++i) {
            unsigned __int128 v = static_cast<unsigned __int128>(a.limb_[i]) + b.limb_[i] + carry;
            c.limb_[i] = static_cast<uint64_t>(v); carry = v >> 64;
        }
        if (carry) throw std::overflow_error("256-bit addition overflow");
        return c;
    }
    // Precondition |a| >= |b|.
    static Weight abs_subtract(const Weight& a, const Weight& b) {
        Weight c; unsigned __int128 borrow = 0;
        for (int i = 0; i < 4; ++i) {
            unsigned __int128 v = static_cast<unsigned __int128>(b.limb_[i]) + borrow;
            unsigned __int128 x = a.limb_[i];
            c.limb_[i] = static_cast<uint64_t>(x - v); borrow = x < v;
        }
        return c;
    }
    unsigned bits() const {
        for (int i = 3; i >= 0; --i)
            if (limb_[i]) return static_cast<unsigned>(64 * i + 64 - __builtin_clzll(limb_[i]));
        return 0;
    }
    static std::pair<Weight, Weight> divide(const Weight& a, const Weight& b) {
        if (b.zero()) throw std::domain_error("256-bit division by zero");
        Weight q, r = a;
        r.negative_ = false;
        if (abs_compare(a, b) < 0) { r.negative_ = a.negative_; return {q, r}; }
        if (!(b.limb_[1] | b.limb_[2] | b.limb_[3])) {
            unsigned __int128 remainder = 0;
            for (int i = 3; i >= 0; --i) {
                unsigned __int128 v = (remainder << 64) | a.limb_[i];
                q.limb_[i] = static_cast<uint64_t>(v / b.limb_[0]); remainder = v % b.limb_[0];
            }
            r = Weight(static_cast<uint64_t>(remainder));
        } else {
            int shift = static_cast<int>(a.bits()) - static_cast<int>(b.bits());
            Weight divisor = b;
            divisor.negative_ = false;
            divisor <<= static_cast<unsigned>(shift);
            for (int bit = shift; bit >= 0; --bit) {
                if (abs_compare(r, divisor) >= 0) {
                    r = abs_subtract(r, divisor);
                    q.limb_[bit / 64] |= uint64_t(1) << (bit % 64);
                }
                divisor >>= 1;
            }
        }
        q.negative_ = a.negative_ != b.negative_; q.normalize();
        r.negative_ = a.negative_; r.normalize();
        return {q, r};
    }

public:
    Weight() = default;
    template<class T, std::enable_if_t<std::is_integral_v<T> && (sizeof(T) <= 8), int> = 0>
    Weight(T value) {
        using U = std::make_unsigned_t<T>;
        U magnitude;
        if constexpr (std::is_signed_v<T>) {
            if (value < 0) { negative_ = true; magnitude = U(0) - static_cast<U>(value); }
            else magnitude = static_cast<U>(value);
        } else magnitude = value;
        limb_[0] = static_cast<uint64_t>(magnitude);
    }

    friend bool operator==(const Weight& a, const Weight& b) {
        return a.negative_ == b.negative_ && a.limb_[0] == b.limb_[0] &&
               a.limb_[1] == b.limb_[1] && a.limb_[2] == b.limb_[2] && a.limb_[3] == b.limb_[3];
    }
    friend bool operator!=(const Weight& a, const Weight& b) { return !(a == b); }
    friend bool operator<(const Weight& a, const Weight& b) {
        if (a.negative_ != b.negative_) return a.negative_;
        int c = abs_compare(a, b);
        return a.negative_ ? c > 0 : c < 0;
    }
    friend bool operator>(const Weight& a, const Weight& b) { return b < a; }
    friend bool operator<=(const Weight& a, const Weight& b) { return !(b < a); }
    friend bool operator>=(const Weight& a, const Weight& b) { return !(a < b); }
    Weight operator-() const {
        Weight r = *this; if (!r.zero()) r.negative_ = !r.negative_; return r;
    }
    friend Weight operator+(const Weight& a, const Weight& b) {
        Weight c;
        if (a.negative_ == b.negative_) {
            c = abs_add(a, b); c.negative_ = a.negative_;
        } else {
            int comparison = abs_compare(a, b);
            if (comparison >= 0) { c = abs_subtract(a, b); c.negative_ = a.negative_; }
            else { c = abs_subtract(b, a); c.negative_ = b.negative_; }
        }
        c.normalize(); return c;
    }
    friend Weight operator-(const Weight& a, const Weight& b) { return a + (-b); }
    friend Weight operator*(const Weight& a, const Weight& b) {
        uint64_t result[8] = {};
        for (int i = 0; i < 4; ++i) {
            unsigned __int128 carry = 0;
            for (int j = 0; j < 4; ++j) {
                unsigned __int128 v = static_cast<unsigned __int128>(a.limb_[i]) * b.limb_[j] +
                                      result[i + j] + carry;
                result[i + j] = static_cast<uint64_t>(v); carry = v >> 64;
            }
            result[i + 4] = static_cast<uint64_t>(carry);
        }
        if (result[4] | result[5] | result[6] | result[7])
            throw std::overflow_error("256-bit multiplication overflow");
        Weight r;
        for (int i = 0; i < 4; ++i) r.limb_[i] = result[i];
        r.negative_ = a.negative_ != b.negative_; r.normalize(); return r;
    }
    friend Weight operator/(const Weight& a, const Weight& b) { return divide(a, b).first; }
    friend Weight operator%(const Weight& a, const Weight& b) { return divide(a, b).second; }
    Weight& operator+=(const Weight& b) { return *this = *this + b; }
    Weight& operator-=(const Weight& b) { return *this = *this - b; }
    Weight& operator*=(const Weight& b) { return *this = *this * b; }
    Weight& operator/=(const Weight& b) { return *this = *this / b; }
    Weight& operator%=(const Weight& b) { return *this = *this % b; }
    Weight& operator++() { *this += 1; return *this; }
    Weight& operator--() { *this -= 1; return *this; }

    Weight& operator<<=(unsigned shift) {
        if (!shift || zero()) return *this;
        if (shift >= 256) throw std::overflow_error("256-bit shift overflow");
        uint64_t result[4] = {};
        unsigned whole = shift / 64, part = shift % 64;
        for (unsigned i = 0; i < 4; ++i) {
            if (!limb_[i]) continue;
            if (i + whole >= 4) throw std::overflow_error("256-bit shift overflow");
            result[i + whole] |= limb_[i] << part;
            if (part) {
                uint64_t carry = limb_[i] >> (64 - part);
                if (carry && i + whole + 1 >= 4) throw std::overflow_error("256-bit shift overflow");
                if (i + whole + 1 < 4) result[i + whole + 1] |= carry;
            }
        }
        for (int i = 0; i < 4; ++i) limb_[i] = result[i];
        return *this;
    }
    Weight& operator>>=(unsigned shift) {
        if (!shift) return *this;
        if (shift >= 256) { *this = Weight(); return *this; }
        uint64_t result[4] = {};
        unsigned whole = shift / 64, part = shift % 64;
        for (unsigned i = whole; i < 4; ++i) {
            result[i - whole] |= limb_[i] >> part;
            if (part && i > whole) result[i - whole - 1] |= limb_[i] << (64 - part);
        }
        for (int i = 0; i < 4; ++i) limb_[i] = result[i];
        normalize(); return *this;
    }
    friend Weight operator<<(Weight a, unsigned shift) { return a <<= shift; }
    friend Weight operator>>(Weight a, unsigned shift) { return a >>= shift; }

    template<class T> T convert_to() const {
        static_assert(std::is_integral_v<T> && sizeof(T) <= 8);
        using U = std::make_unsigned_t<T>;
        if (limb_[1] | limb_[2] | limb_[3]) throw std::overflow_error("integer conversion overflow");
        uint64_t bound = std::numeric_limits<T>::max();
        if constexpr (std::is_signed_v<T>) {
            if (negative_) ++bound;
        } else if (negative_) throw std::overflow_error("negative unsigned conversion");
        if (limb_[0] > bound) throw std::overflow_error("integer conversion overflow");
        U magnitude = static_cast<U>(limb_[0]);
        return static_cast<T>(negative_ ? U(0) - magnitude : magnitude);
    }
    std::string str() const {
        if (zero()) return "0";
        Weight x = *this; x.negative_ = false;
        std::string result;
        while (!x.zero()) {
            auto qr = divide(x, Weight(10));
            result.push_back(static_cast<char>('0' + qr.second.limb_[0])); x = qr.first;
        }
        if (negative_) result.push_back('-');
        std::reverse(result.begin(), result.end()); return result;
    }
    friend std::ostream& operator<<(std::ostream& stream, const Weight& value) { return stream << value.str(); }
};

} // namespace guaranteed

#endif
