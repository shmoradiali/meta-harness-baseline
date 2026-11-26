// profile_lines PROFILE BINARY
//
// Reads a CPU profile written by gperftools' libprofiler.so (the legacy
// binary format: a header, the samples as "count depth pc...", a trailer and
// the text of /proc/self/maps) and prints, for every sampled program counter
// that lies inside BINARY, a line
//
//     COUNT ADDRESS
//
// where ADDRESS (hexadecimal) is the address to give to addr2line: the
// program counter itself for a fixed-position executable, and the program
// counter minus the load address for a position-independent one.  The
// summary goes to stderr.  Only the innermost frame of a sample is used.
//
// This is what run_profile.sh uses to check that the solver can be profiled
// the way the statement of the task describes (LD_PRELOAD of libprofiler.so,
// samples mapped to source lines with addr2line).

#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <map>
#include <string>
#include <vector>

#include <limits.h>
#include <stdlib.h>

int main(int argc, char** argv) {
  if (argc < 3) {
    std::fprintf(stderr, "usage: profile_lines PROFILE BINARY\n");
    return 2;
  }
  // the whole profile
  std::vector<unsigned char> data;
  {
    std::FILE* f = std::fopen(argv[1], "rb");
    if (!f) {
      std::fprintf(stderr, "cannot read %s\n", argv[1]);
      return 1;
    }
    unsigned char buf[1 << 16];
    size_t got;
    while ((got = std::fread(buf, 1, sizeof buf, f)) > 0)
      data.insert(data.end(), buf, buf + got);
    std::fclose(f);
  }
  const size_t words = data.size() / 8;
  auto word = [&](size_t i) -> uint64_t {
    uint64_t w;
    std::memcpy(&w, data.data() + 8 * i, 8);
    return w;
  };
  // header: 0, number of header words after this one (3), version, period, 0
  if (words < 5 || word(0) != 0 || word(1) < 3) {
    std::fprintf(stderr, "%s is not a gperftools CPU profile\n", argv[1]);
    return 1;
  }
  const uint64_t periodMicroseconds = word(3);
  size_t i = 2 + word(1);
  std::map<uint64_t, uint64_t> leaf;  // program counter -> number of samples
  uint64_t samples = 0;
  bool trailer = false;
  while (i + 2 <= words) {
    const uint64_t count = word(i), depth = word(i + 1);
    if (count == 0 && depth == 1 && i + 2 < words && word(i + 2) == 0) {
      i += 3;  // trailer
      trailer = true;
      break;
    }
    if (depth == 0 || i + 2 + depth > words) break;
    leaf[word(i + 2)] += count;
    samples += count;
    i += 2 + depth;
  }
  if (!trailer) {
    std::fprintf(stderr, "the profile is truncated\n");
    return 1;
  }

  // the mappings of BINARY
  char resolved[PATH_MAX];
  const std::string binary = realpath(argv[2], resolved) ? resolved : argv[2];
  const std::string maps(reinterpret_cast<const char*>(data.data()) + 8 * i,
                         data.size() - 8 * i);
  struct Range {
    uint64_t start, end, offset;
  };
  std::vector<Range> ranges;
  uint64_t base = 0;
  bool haveBase = false;
  size_t pos = 0;
  while (pos < maps.size()) {
    size_t eol = maps.find('\n', pos);
    if (eol == std::string::npos) eol = maps.size();
    const std::string line = maps.substr(pos, eol - pos);
    pos = eol + 1;
    unsigned long long start, end, offset;
    char perms[8];
    int consumed = 0;
    if (std::sscanf(line.c_str(), "%llx-%llx %7s %llx %*s %*s %n", &start, &end,
                    perms, &offset, &consumed) < 4)
      continue;
    const std::string path = consumed > 0 ? line.substr(consumed) : "";
    char pathResolved[PATH_MAX];
    const std::string full =
        !path.empty() && realpath(path.c_str(), pathResolved) ? pathResolved
                                                              : path;
    if (full != binary) continue;
    ranges.push_back(Range{start, end, offset});
    if (!haveBase || start - offset < base) base = start - offset;
    haveBase = true;
  }
  if (ranges.empty()) {
    std::fprintf(stderr, "%s is not among the mapped objects of the profile\n",
                 binary.c_str());
    return 1;
  }

  // position-independent executable?  (ELF type ET_DYN = 3, ET_EXEC = 2)
  bool pie = false;
  {
    std::FILE* f = std::fopen(argv[2], "rb");
    unsigned char header[18] = {0};
    if (!f || std::fread(header, 1, sizeof header, f) != sizeof header) {
      std::fprintf(stderr, "cannot read %s\n", argv[2]);
      return 1;
    }
    std::fclose(f);
    pie = header[16] == 3;
  }

  uint64_t inside = 0;
  for (const auto& entry : leaf) {
    const uint64_t pc = entry.first;
    bool in = false;
    for (const Range& r : ranges) in = in || (pc >= r.start && pc < r.end);
    if (!in) continue;
    inside += entry.second;
    std::printf("%llu %llx\n", static_cast<unsigned long long>(entry.second),
                static_cast<unsigned long long>(pie ? pc - base : pc));
  }
  std::fprintf(stderr,
               "profile: %llu samples (one every %llu microseconds), %llu of "
               "them inside %s (%s)\n",
               static_cast<unsigned long long>(samples),
               static_cast<unsigned long long>(periodMicroseconds),
               static_cast<unsigned long long>(inside), argv[2],
               pie ? "position-independent, addresses relative to the load "
                     "address"
                   : "fixed position");
  return 0;
}
