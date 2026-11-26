#ifndef NEGSSSP_WEIGHT_H
#define NEGSSSP_WEIGHT_H

// Small, dependency-free signed 512-bit integer.  The magnitude has eight
// little-endian 64-bit limbs.  All operations are exact and checked; there is
// no wrapping arithmetic.  This is used only by the guaranteed slow path.
// Kept unchanged at 512 bits from round 2. The round-3 n,m<=INT32_MAX domain
// needs fewer than 200 bits, including n^2 threshold scaling and potentials.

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
    static constexpr unsigned LIMBS = 8;
    static constexpr unsigned BITS = 64 * LIMBS;
    uint64_t limb_[LIMBS] = {};
    bool negative_ = false;

    template<class T> static constexpr bool supported_integer =
        std::is_integral_v<T> || std::is_same_v<T, __int128> ||
        std::is_same_v<T, unsigned __int128>;
    template<class T> static constexpr bool signed_integer =
        std::is_signed_v<T> || std::is_same_v<T, __int128>;

    bool zero() const {
        for (unsigned i = 0; i < LIMBS; ++i) if (limb_[i]) return false;
        return true;
    }
    void normalize() { if (zero()) negative_ = false; }
    static int abs_compare(const Weight& a, const Weight& b) {
        for (unsigned i = LIMBS; i-- > 0; )
            if (a.limb_[i] != b.limb_[i]) return a.limb_[i] < b.limb_[i] ? -1 : 1;
        return 0;
    }
    static Weight abs_add(const Weight& a, const Weight& b) {
        Weight c; unsigned __int128 carry = 0;
        for (unsigned i = 0; i < LIMBS; ++i) {
            unsigned __int128 v = static_cast<unsigned __int128>(a.limb_[i]) + b.limb_[i] + carry;
            c.limb_[i] = static_cast<uint64_t>(v); carry = v >> 64;
        }
        if (carry) throw std::overflow_error("512-bit addition overflow");
        return c;
    }
    // Precondition |a| >= |b|.
    static Weight abs_subtract(const Weight& a, const Weight& b) {
        Weight c; unsigned __int128 borrow = 0;
        for (unsigned i = 0; i < LIMBS; ++i) {
            unsigned __int128 v = static_cast<unsigned __int128>(b.limb_[i]) + borrow;
            unsigned __int128 x = a.limb_[i];
            c.limb_[i] = static_cast<uint64_t>(x - v); borrow = x < v;
        }
        return c;
    }
    unsigned bits() const {
        for (unsigned i = LIMBS; i-- > 0; )
            if (limb_[i]) return static_cast<unsigned>(64 * i + 64 - __builtin_clzll(limb_[i]));
        return 0;
    }
    static std::pair<Weight, Weight> divide(const Weight& a, const Weight& b) {
        if (b.zero()) throw std::domain_error("512-bit division by zero");
        Weight q, r = a;
        r.negative_ = false;
        if (abs_compare(a, b) < 0) { r.negative_ = a.negative_; return {q, r}; }
        if (b.bits() <= 64) {
            unsigned __int128 remainder = 0;
            for (unsigned i = LIMBS; i-- > 0; ) {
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
    template<class T, std::enable_if_t<supported_integer<T> && (sizeof(T) <= 16), int> = 0>
    Weight(T value) {
        unsigned __int128 magnitude;
        if constexpr (signed_integer<T>) {
            if (value < 0) {
                negative_ = true;
                magnitude = static_cast<unsigned __int128>(0) - static_cast<unsigned __int128>(value);
            } else magnitude = static_cast<unsigned __int128>(value);
        } else magnitude = static_cast<unsigned __int128>(value);
        limb_[0] = static_cast<uint64_t>(magnitude);
        limb_[1] = static_cast<uint64_t>(magnitude >> 64);
    }

    friend bool operator==(const Weight& a, const Weight& b) {
        if (a.negative_ != b.negative_) return false;
        for (unsigned i = 0; i < LIMBS; ++i) if (a.limb_[i] != b.limb_[i]) return false;
        return true;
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
        uint64_t result[2 * LIMBS] = {};
        for (unsigned i = 0; i < LIMBS; ++i) {
            unsigned __int128 carry = 0;
            for (unsigned j = 0; j < LIMBS; ++j) {
                unsigned __int128 v = static_cast<unsigned __int128>(a.limb_[i]) * b.limb_[j] +
                                      result[i + j] + carry;
                result[i + j] = static_cast<uint64_t>(v); carry = v >> 64;
            }
            result[i + LIMBS] = static_cast<uint64_t>(carry);
        }
        for (unsigned i = LIMBS; i < 2 * LIMBS; ++i)
            if (result[i]) throw std::overflow_error("512-bit multiplication overflow");
        Weight r;
        for (unsigned i = 0; i < LIMBS; ++i) r.limb_[i] = result[i];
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
        if (shift >= BITS) throw std::overflow_error("512-bit shift overflow");
        uint64_t result[LIMBS] = {};
        unsigned whole = shift / 64, part = shift % 64;
        for (unsigned i = 0; i < LIMBS; ++i) {
            if (!limb_[i]) continue;
            if (i + whole >= LIMBS) throw std::overflow_error("512-bit shift overflow");
            result[i + whole] |= limb_[i] << part;
            if (part) {
                uint64_t carry = limb_[i] >> (64 - part);
                if (carry && i + whole + 1 >= LIMBS) throw std::overflow_error("512-bit shift overflow");
                if (i + whole + 1 < LIMBS) result[i + whole + 1] |= carry;
            }
        }
        for (unsigned i = 0; i < LIMBS; ++i) limb_[i] = result[i];
        return *this;
    }
    Weight& operator>>=(unsigned shift) {
        if (!shift) return *this;
        if (shift >= BITS) { *this = Weight(); return *this; }
        uint64_t result[LIMBS] = {};
        unsigned whole = shift / 64, part = shift % 64;
        for (unsigned i = whole; i < LIMBS; ++i) {
            result[i - whole] |= limb_[i] >> part;
            if (part && i > whole) result[i - whole - 1] |= limb_[i] << (64 - part);
        }
        for (unsigned i = 0; i < LIMBS; ++i) limb_[i] = result[i];
        normalize(); return *this;
    }
    friend Weight operator<<(Weight a, unsigned shift) { return a <<= shift; }
    friend Weight operator>>(Weight a, unsigned shift) { return a >>= shift; }

    template<class T> T convert_to() const {
        static_assert(supported_integer<T> && sizeof(T) <= 16);
        for (unsigned i = 2; i < LIMBS; ++i)
            if (limb_[i]) throw std::overflow_error("integer conversion overflow");
        const unsigned __int128 magnitude =
            (static_cast<unsigned __int128>(limb_[1]) << 64) | limb_[0];
        unsigned __int128 bound = static_cast<unsigned __int128>(std::numeric_limits<T>::max());
        if constexpr (signed_integer<T>) {
            if (negative_) ++bound;
        } else if (negative_) throw std::overflow_error("negative unsigned conversion");
        if (magnitude > bound) throw std::overflow_error("integer conversion overflow");
        if constexpr (signed_integer<T>) {
            if (negative_) {
                if (magnitude == static_cast<unsigned __int128>(std::numeric_limits<T>::max()) + 1)
                    return std::numeric_limits<T>::min();
                return -static_cast<T>(magnitude);
            }
        }
        return static_cast<T>(magnitude);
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
