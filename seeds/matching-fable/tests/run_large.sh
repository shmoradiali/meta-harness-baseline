#!/bin/bash
# run_large.sh SOLVER WORKDIR
#
# Generates large graphs of several kinds (around a million edges each, a few
# larger), runs the solver on each of them and checks the answers with
# checker.  Prints one line per graph: nodes (the declared number of nodes),
# edges (without self-loops), iterations, length of the longest shortest
# augmenting path, running time of the solver (whole process, including
# reading and writing), "moved" if the solver rearranged its memory layout,
# exit status, and the verdict of the checker with the size of the matching.
#
# With a third argument "layouts" every graph is solved two more times, with
# the memory layout of the solver forced to stay as in the input and forced
# to be rearranged before the first iteration; the three answers must be the
# same file ("same" or "DIFFERENT" in the output).
#
# Needs the test tools built in WORKDIR:  gen, checker.

SOLVER=${1:-../src/solver}
WORK=${2:-/tmp/mcm}
LAYOUTS=${3:-}
GEN=$WORK/gen
CHECK=$WORK/checker
DIR=$WORK/large
mkdir -p "$DIR"

run() {
  name=$1
  shift
  file=$DIR/$name.txt
  [ -s "$file" ] || "$GEN" "$@" > "$file"
  start=$(date +%s.%N)
  "$SOLVER" "$file" "$DIR/$name.out" --stats 2> "$DIR/$name.stats"
  status=$?
  end=$(date +%s.%N)
  verdict=$("$CHECK" "$file" "$DIR/$name.out" 2>/dev/null)
  nodes=$(sed -n 's/^nodes \([0-9]*\).*/\1/p' "$DIR/$name.stats")
  m=$(sed -n 's/.* edges \([0-9]*\) .*/\1/p' "$DIR/$name.stats")
  iters=$(sed -n 's/^iterations \([0-9]*\).*/\1/p' "$DIR/$name.stats")
  longest=$(grep 'sap length' "$DIR/$name.stats" | tail -1 | sed 's/.*sap length \([0-9]*\),.*/\1/')
  moved=$(grep -q 'layout: order of a traversal' "$DIR/$name.stats" && echo moved || echo -)
  same=""
  if [ "$LAYOUTS" = layouts ]; then
    same=same
    "$SOLVER" "$file" "$DIR/$name.out2" --layout=input
    cmp -s "$DIR/$name.out" "$DIR/$name.out2" || same=DIFFERENT
    "$SOLVER" "$file" "$DIR/$name.out2" --layout=local --relocate-after=0
    cmp -s "$DIR/$name.out" "$DIR/$name.out2" || same=DIFFERENT
    rm -f "$DIR/$name.out2"
  fi
  printf "%-17s n=%-8s m=%-9s iterations=%-4s longest_sap=%-8s time=%6.2fs %-5s exit=%s  %s %s\n" \
    "$name" "$nodes" "$m" "$iters" "${longest:-0}" "$(echo "$end - $start" | bc)" "$moved" "$status" "$verdict" "$same"
}

# random graphs of different densities
run gnm_sparse      gnm 1000000 1000000 11
run gnm_deg3        gnm 400000 600000 45
run gnm_deg4        gnm 500000 1000000 12
run gnm_deg10       gnm 200000 1000000 13
run gnm_deg40       gnm 50000 1000000 14
run gnp_dense       gnp 2000 0.5 15
run gnm_3m          gnm 1000000 3000000 16
run gnm_5m          gnm 2000000 5000000 17
run gnm_10m         gnm 3000000 10000000 19
run multi_loops     multi 400000 1000000 18
# bipartite
run bip_sparse      bip 600000 1000000 21
run bip_dense       bip 20000 1000000 22
run grid            grid 700 700
run grid_shuffled   grid 700 700 shuffle 23
run hypercube       hypercube 17
# many triangles / blossoms
run tri             tri 580 580 shuffle 31
run strip           strip 500000 shuffle 32
run strip_inorder   strip 500000
run flowers3        flowers 330000 3 33 shuffle 33
run flowers9        flowers 110000 9 34 shuffle 34
run cliques5        cliques 90000 5 shuffle 35
run cliques31       cliques 2100 31 shuffle 36
run complete        complete 1415
run complete_odd    complete 1001
# skewed degrees
run ba              ba 250000 4 41 shuffle 41
run stars           stars 1000 999 shuffle 42
run regular3        regular 666666 3 43
run regular3_shuf   regular 666666 3 43 shuffle 44
# the family of Section 5 of the paper
run chains_short    chains 300000 0 51
run chains_long     chains 300000 1 52
run chains_long_shuf chains 300000 1 53 shuffle 53
# long augmenting paths, deep search structures
run badpath         badpath 500000
run nested          nested 500000
run path_shuffled   grid 1000000 1 shuffle 61
