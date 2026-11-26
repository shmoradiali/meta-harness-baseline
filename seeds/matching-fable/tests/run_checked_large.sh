#!/bin/bash
# run_checked_large.sh [WORKDIR]
#
# Builds the solver with its assertions switched on (-DMCM_CHECK: every
# augmenting path has length 2 Delta - 1, the paths of an iteration are
# disjoint, Delta grows from iteration to iteration, the events of Part I
# never belong to an earlier phase, ...) and runs it on all graphs that
# run_large.sh has generated in WORKDIR/large, eight at a time.  The answers
# are checked with checker.  Prints one line per graph.

HERE=$(cd "$(dirname "$0")" && pwd)
WORK=${1:-/tmp/mcm}
export WORK
mkdir -p "$WORK/checked"
g++ -std=c++17 -O2 -DMCM_CHECK -o "$WORK/solver_check" \
    "$HERE/../src/main.cpp" "$HERE/../src/matching.cpp" || exit 1

one() {
  f=$1
  if "$WORK/solver_check" "$WORK/large/$f.txt" "$WORK/checked/$f.out" 2> "$WORK/checked/$f.err"; then
    echo "$f: $("$WORK/checker" "$WORK/large/$f.txt" "$WORK/checked/$f.out")"
  else
    echo "$f: SOLVER FAILED $(head -2 "$WORK/checked/$f.err")"
  fi
}
export -f one
ls "$WORK/large" | grep '\.txt$' | sed 's/\.txt$//' | xargs -P 8 -I{} bash -c 'one {}' | sort > "$WORK/checked.log"
cat "$WORK/checked.log"
if grep -q -v ": OK " "$WORK/checked.log"; then echo "SOME FAILED"; exit 1; fi
echo "all passed"
