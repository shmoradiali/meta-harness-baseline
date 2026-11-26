#!/bin/bash
# run_all.sh [WORKDIR]
#
# Builds the solver and the test tools and runs all tests:
#   1. figure3              the worked example of Figure 3 of the paper
#   2. run_stress.sh        in-process stress test against brute force
#   3. run_small.sh         the executable on format corner cases and small
#                           graphs
#   4. run_large.sh         the executable on large graphs, with timing
#   5. run_checked_large.sh the same graphs with the assertions switched on
#   6. run_profile.sh       the executable under gperftools' CPU profiler
#                           (LD_PRELOAD), samples mapped with addr2line
# WORKDIR (default /tmp/mcm) receives the tools, the graphs and the outputs.

HERE=$(cd "$(dirname "$0")" && pwd)
WORK=${1:-/tmp/mcm}
mkdir -p "$WORK"
set -e
(cd "$HERE/../src" && sh build.sh)
g++ -std=c++17 -O2 -o "$WORK/gen" "$HERE/gen.cpp"
g++ -std=c++17 -O2 -o "$WORK/checker" "$HERE/checker.cpp"
g++ -std=c++17 -O2 -o "$WORK/profile_lines" "$HERE/profile_lines.cpp"
g++ -std=c++17 -O2 -DMCM_CHECK -I"$HERE/../src" -o "$WORK/figure3" \
    "$HERE/figure3.cpp" "$HERE/../src/matching.cpp"
set +e
status=0
echo "== the example of Figure 3 =="
"$WORK/figure3" || status=1
echo "== stress test =="
"$HERE/run_stress.sh" "$WORK" || status=1
echo "== small graphs through the executable =="
"$HERE/run_small.sh" "$HERE/../src/solver" "$WORK" || status=1
echo "== large graphs =="
"$HERE/run_large.sh" "$HERE/../src/solver" "$WORK" layouts | tee "$WORK/large.log"
if grep -q -v "exit=0  OK [0-9]* same" "$WORK/large.log"; then status=1; fi
echo "== large graphs, assertions on =="
"$HERE/run_checked_large.sh" "$WORK" || status=1
echo "== profiling =="
"$HERE/run_profile.sh" "$HERE/../src/solver" "$WORK" || status=1
if [ $status -eq 0 ]; then echo "ALL TESTS PASSED"; else echo "SOME TESTS FAILED"; fi
exit $status
