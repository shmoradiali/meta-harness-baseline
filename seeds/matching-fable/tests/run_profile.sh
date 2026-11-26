#!/bin/bash
# run_profile.sh SOLVER [WORKDIR [PROFILER]]
#
# Checks that the solver can be profiled the way the evaluator does it:
#
#   1. the executable is dynamically linked, is not stripped and has debug
#      information;
#   2. it runs with gperftools' CPU profiler loaded by LD_PRELOAD (PROFILER,
#      default /toolchain/libprofiler.so), writes a profile, and gives the
#      same answer as without the profiler;
#   3. the samples of the profile can be mapped to source lines of the solver
#      with addr2line.
#
# The graph is a strip of triangles with shuffled numbers (several seconds of
# running time, so that the profile has some hundred samples).  Prints the
# source lines with the most samples and "all passed" at the end.
#
# Needs gen, checker and profile_lines in WORKDIR, and readelf and addr2line
# on the PATH.

SOLVER=${1:-../src/solver}
WORK=${2:-/tmp/mcm}
PROFILER=${3:-/toolchain/libprofiler.so}
DIR=$WORK/profile
mkdir -p "$DIR"
fail=0
bad() { echo "FAILED: $1"; fail=1; }

# ---- 1. the executable ----
if readelf -l "$SOLVER" | grep -q "INTERP"; then
  echo "dynamically linked: yes"
else
  bad "the executable is statically linked (no program interpreter)"
fi
if readelf -S "$SOLVER" | grep -q "\.debug_info" &&
   readelf -S "$SOLVER" | grep -q "\.debug_line"; then
  echo "debug information: yes"
else
  bad "the executable has no debug information"
fi
readelf -S "$SOLVER" | grep -q "\.symtab" || bad "the executable is stripped"
echo "needs: $(readelf -d "$SOLVER" | sed -n 's/.*(NEEDED).*\[\(.*\)\]/\1/p' | tr '\n' ' ')"
echo "library path in the executable: $(readelf -d "$SOLVER" | sed -n 's/.*(R[UN]*PATH).*\[\(.*\)\]/\1/p')"

if [ ! -e "$PROFILER" ]; then
  echo "no profiler at $PROFILER: the rest of the test is skipped"
  [ $fail -eq 0 ] && echo "all passed (without the profiler)"
  exit $fail
fi

# ---- 2. run with and without the profiler ----
GRAPH=$WORK/large/strip.txt
if [ ! -s "$GRAPH" ]; then
  GRAPH=$DIR/strip.txt
  "$WORK/gen" strip 500000 shuffle 32 > "$GRAPH"
fi
rm -f "$DIR/solver.prof"
start=$(date +%s.%N)
"$SOLVER" "$GRAPH" "$DIR/plain.out" || bad "the solver failed without the profiler"
middle=$(date +%s.%N)
LD_PRELOAD="$PROFILER" CPUPROFILE="$DIR/solver.prof" \
  "$SOLVER" "$GRAPH" "$DIR/profiled.out" 2> "$DIR/profiler.err" ||
  bad "the solver failed under the profiler"
end=$(date +%s.%N)
grep -v '^PROFILE:' "$DIR/profiler.err"   # anything but the profiler's summary
printf "running time: %.2f s without and %.2f s with the profiler\n" \
  "$(echo "$middle - $start" | bc)" "$(echo "$end - $middle" | bc)"
cmp -s "$DIR/plain.out" "$DIR/profiled.out" || bad "the profiler changes the answer"
verdict=$("$WORK/checker" "$GRAPH" "$DIR/profiled.out" 2>/dev/null)
case "$verdict" in
  OK*) echo "answer under the profiler: $verdict" ;;
  *) bad "checker says: $verdict" ;;
esac
[ -s "$DIR/solver.prof" ] || bad "no profile was written"

# ---- 3. samples -> source lines ----
if [ -s "$DIR/solver.prof" ]; then
  "$WORK/profile_lines" "$DIR/solver.prof" "$SOLVER" > "$DIR/addresses.txt" ||
    bad "the profile cannot be read"
  total=$(awk '{s += $1} END {print s + 0}' "$DIR/addresses.txt")
  [ "$total" -gt 0 ] || bad "no sample lies inside the solver"
  cut -d' ' -f2 "$DIR/addresses.txt" | addr2line -e "$SOLVER" > "$DIR/lines.txt"
  paste -d' ' <(cut -d' ' -f1 "$DIR/addresses.txt") "$DIR/lines.txt" |
    awk '{ sub(/ \(discriminator [0-9]+\)/, ""); n = split($2, parts, "/");
           line[parts[n]] += $1 }
         END { for (l in line) print line[l], l }' | sort -k1,1nr > "$DIR/by_line.txt"
  known=$(grep -v '??' "$DIR/by_line.txt" | awk '{s += $1} END {print s + 0}')
  echo "samples inside the solver: $total; mapped to a source line: $known"
  echo "source lines with the most samples:"
  head -12 "$DIR/by_line.txt" | sed 's/^/    /'
  echo "samples per source file:"
  awk '{ split($2, a, ":"); f[a[1]] += $1 } END { for (x in f) print "    " f[x], x }' \
    "$DIR/by_line.txt" | sort -k1,1nr
  # nearly all samples must have a source line of the solver
  [ $((known * 100)) -ge $((total * 95)) ] || bad "fewer than 95% of the samples have a source line"
  grep -q 'matching.cpp:' "$DIR/by_line.txt" || bad "no sample was mapped to matching.cpp"
fi

if [ $fail -eq 0 ]; then echo "all passed"; else echo "SOME FAILED"; fi
exit $fail
