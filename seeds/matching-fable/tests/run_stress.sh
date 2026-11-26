#!/bin/bash
# run_stress.sh [WORKDIR]
#
# Builds the in-process stress test (stress.cpp, with the assertions of the
# solver switched on by -DMCM_CHECK) and runs it on many small and
# medium-sized graphs, several configurations in parallel.  Prints the
# summary line of every configuration and "all passed" at the end; a failing
# configuration prints the graph that failed.
#
# Columns of a configuration: SEED COUNT MAXN INIT (see stress.cpp).

HERE=$(cd "$(dirname "$0")" && pwd)
WORK=${1:-/tmp/mcm}
mkdir -p "$WORK/stress_logs"
g++ -std=c++17 -O2 -DMCM_CHECK -I"$HERE/../src" "$HERE/stress.cpp" \
    "$HERE/../src/matching.cpp" -o "$WORK/stress" || exit 1

pids=()
names=()
while read -r seed count maxn init; do
  [ -z "$seed" ] && continue
  log="$WORK/stress_logs/stress_${seed}_${maxn}_${init}.log"
  "$WORK/stress" "$seed" "$count" "$maxn" "$init" > "$log" 2>&1 &
  pids+=($!)
  names+=("$log")
done <<CFG
101 3000000 7 0
102 3000000 7 1
103 3000000 9 0
104 3000000 9 1
105 1500000 12 0
106 1500000 12 1
107 500000 14 0
108 500000 14 1
109 300000 16 1
110 60000 22 0
111 60000 22 1
112 300000 40 1
113 150000 60 0
114 150000 80 1
115 40000 200 1
116 20000 300 0
117 6000 800 1
118 1000 3000 1
CFG

fail=0
for i in "${!pids[@]}"; do
  if wait "${pids[$i]}"; then
    head -1 "${names[$i]}"
  else
    fail=1
    echo "FAILED: ${names[$i]}"
    head -5 "${names[$i]}"
  fi
done
if [ $fail -eq 0 ]; then echo "all passed"; else echo "SOME FAILED"; fi
exit $fail
