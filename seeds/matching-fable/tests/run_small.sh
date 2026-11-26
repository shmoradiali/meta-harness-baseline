#!/bin/bash
# run_small.sh SOLVER [WORKDIR [COUNT]]
#
# End-to-end test of the solver executable (files in, files out):
#
#  0. wrong answers that checker must reject;
#  1. hand-written inputs for the corners of the input format (no nodes, no
#     edges, self-loops, repeated edges, comment lines, blank lines, CRLF line
#     ends, tabs, no final newline, isolated nodes, a huge number of nodes);
#  2. COUNT (default 3000) small graphs of all kinds of gen.cpp.
#
# Every answer is checked with checker (edges exist, no node twice, no
# augmenting path, and for at most 24 non-isolated nodes equal to the
# brute-force optimum); the answer with one pair removed must be rejected.
# The solver is also run with the memory layout forced to move the vertices
# before the first, after the first and after the third iteration; all runs
# must write the same file.
#
# Needs gen and checker in WORKDIR.

SOLVER=${1:-../src/solver}
WORK=${2:-/tmp/mcm}
COUNT=${3:-3000}
GEN=$WORK/gen
CHECK=$WORK/checker
DIR=$WORK/small
mkdir -p "$DIR"
fail=0
tests=0

check_one() {  # check_one FILE
  f=$1
  tests=$((tests + 1))
  if ! "$SOLVER" "$f" "$DIR/a.out" --layout=input; then
    echo "FAILED (solver exit status): $f"; fail=1; return
  fi
  verdict=$("$CHECK" "$f" "$DIR/a.out" 2>/dev/null)
  case "$verdict" in
    OK*) ;;
    *) echo "FAILED ($verdict): $f"; cp "$f" "$DIR/failed_$tests.txt"; fail=1; return ;;
  esac
  "$SOLVER" "$f" "$DIR/b.out"
  "$SOLVER" "$f" "$DIR/c.out" --layout=local --relocate-after=0
  "$SOLVER" "$f" "$DIR/d.out" --layout=local --relocate-after=1
  "$SOLVER" "$f" "$DIR/e.out" --layout=local
  for x in b c d e; do
    if ! cmp -s "$DIR/a.out" "$DIR/$x.out"; then
      echo "FAILED (layout changes the answer, run $x): $f"
      cp "$f" "$DIR/failed_$tests.txt"; fail=1; return
    fi
  done
  # the checker must reject the answer with one pair removed
  k=$(head -1 "$DIR/a.out" | cut -d' ' -f2)
  if [ "$k" -gt 0 ]; then
    { echo "matching $((k - 1))"; tail -n +3 "$DIR/a.out"; } > "$DIR/less.out"
    verdict=$("$CHECK" "$f" "$DIR/less.out" 2>/dev/null)
    case "$verdict" in
      WRONG*) ;;
      *) echo "FAILED (checker accepts a smaller matching): $f"; fail=1 ;;
    esac
  fi
}

# ---- 0. the checker itself must reject wrong answers ----
printf 'p edge 4 3\ne 1 2\ne 2 3\ne 3 4\n' > "$DIR/c.txt"
expect() {  # expect OK|WRONG ANSWER-TEXT
  printf "$2" > "$DIR/c.out"
  verdict=$("$CHECK" "$DIR/c.txt" "$DIR/c.out" 2>/dev/null)
  case "$verdict" in
    $1*) ;;
    *) echo "FAILED: checker says '$verdict' for '$2'"; fail=1 ;;
  esac
}
expect OK 'matching 2\n1 2\n3 4\n'
expect OK 'matching 2 4 3 2 1'
expect WRONG 'matching 1\n2 3\n'           # not maximum
expect WRONG 'matching 0\n'                # not maximum
expect WRONG 'matching 2\n1 3\n2 4\n'      # not edges
expect WRONG 'matching 2\n1 2\n2 3\n'      # a node twice
expect WRONG 'matching 2\n1 2\n'           # fewer pairs than announced
expect WRONG 'matching 2\n1 2\n3 4\n1\n'   # text after the pairs
expect WRONG 'match 2\n1 2\n3 4\n'         # wrong first word
expect WRONG 'matching 2\n1 2\n3 5\n'      # node that does not exist
expect WRONG ''                            # empty file

# ---- 1. the input format ----
printf 'p edge 0 0\n' > "$DIR/f1.txt"
printf 'p edge 5 0\n' > "$DIR/f2.txt"
printf 'p edge 3 2\ne 1 1\ne 2 2\n' > "$DIR/f3.txt"
printf 'p edge 2 3\ne 1 2\ne 1 2\ne 2 1\n' > "$DIR/f4.txt"
printf 'c a comment\n\nc another one\np edge 6 5\n\ne 1 2\nc in between\ne 2 3\ne 3 1\n\ne 4 5\ne 5 6' > "$DIR/f5.txt"
printf 'p edge 4 3\r\ne 1 2\r\ne 2 3\r\ne 3 4\r\n' > "$DIR/f6.txt"
printf 'p\tedge\t4\t3\ne\t1\t2\ne  2   3  \ne 3 4\n' > "$DIR/f7.txt"
printf 'p edge 2147483647 4\ne 1 2147483647\ne 5 1000000000\ne 5 7\ne 2147483647 2147483646\n' > "$DIR/f8.txt"
printf 'p edge 10 4\ne 3 7\ne 7 9\ne 9 3\ne 10 9\n' > "$DIR/f9.txt"
printf 'p edge 1 1\ne 1 1\n' > "$DIR/f10.txt"
printf 'p edge 7 7\ne 1 2\ne 2 3\ne 3 4\ne 4 5\ne 5 6\ne 6 7\ne 5 7\n' > "$DIR/f11.txt"
for i in 1 2 3 4 5 6 7 8 9 10 11; do check_one "$DIR/f$i.txt"; done
formats=$tests

# ---- 2. small graphs of all kinds ----
RANDOM=12345
for ((i = 1; i <= COUNT; i++)); do
  n=$((RANDOM % 23 + 2))
  s=$((RANDOM))
  case $((i % 20)) in
    0) args="gnm $n $((RANDOM % (3 * n) + 1)) $s" ;;
    1) args="multi $((n + 9)) $((RANDOM % (3 * n) + 1)) $s" ;;
    2) args="gnp $n 0.$((RANDOM % 9 + 1)) $s" ;;
    3) args="bip $n $((RANDOM % (3 * n) + 1)) $s" ;;
    4) args="grid $((RANDOM % 5 + 1)) $((RANDOM % 5 + 1))" ;;
    5) args="tri $((RANDOM % 4 + 2)) $((RANDOM % 4 + 2))" ;;
    6) args="strip $n" ;;
    7) args="complete $((RANDOM % 9 + 1))" ;;
    8) args="chains $n $((RANDOM % 2)) $s" ;;
    9) args="cliques $((RANDOM % 4 + 1)) $((RANDOM % 5 + 1))" ;;
    10) args="ba $n $((RANDOM % 3 + 1)) $s" ;;
    11) args="regular $n $((RANDOM % 4 + 1)) $s" ;;
    12) args="badpath $((RANDOM % 11 + 1))" ;;
    13) args="nested $((RANDOM % 11 + 1))" ;;
    14) args="flowers $((RANDOM % 5 + 1)) $((2 * (RANDOM % 3) + 3)) $s" ;;
    15) args="hypercube $((RANDOM % 4 + 1))" ;;
    16) args="stars $((RANDOM % 4 + 1)) $((RANDOM % 5 + 1))" ;;
    17) args="gnm $n $((n + RANDOM % n)) $s" ;;
    18) args="gnm $n $((RANDOM % n + 1)) $s" ;;
    *) args="gnp $n 0.$((RANDOM % 3 + 1)) $s" ;;
  esac
  # two of three graphs get shuffled names (not the ones whose numbering is
  # the point of the test)
  case "$args" in
    badpath*|nested*) ;;
    *) if [ $((RANDOM % 3)) -ne 0 ]; then args="$args shuffle $RANDOM"; fi ;;
  esac
  $GEN $args > "$DIR/g.txt"
  before=$fail
  check_one "$DIR/g.txt"
  if [ $fail -ne 0 ] && [ $before -eq 0 ]; then echo "   (generated by: gen $args)"; fi
done

echo "$formats format cases and $((tests - formats)) generated graphs"
if [ $fail -eq 0 ]; then echo "all passed"; else echo "SOME FAILED"; fi
exit $fail
