#!/bin/sh
# Builds "solver" (and its twin "solver-dynamic") in this folder.  Usage: sh build.sh
#
#   solver          static, without the C library and with its own entry point (-DNOLIBC): it
#                   starts faster than a dynamically linked program.  This is what is timed.
#   solver-dynamic  the same source as an ordinary dynamically linked program with debug
#                   information.  solver hands over to it when LD_PRELOAD is set (a static
#                   executable cannot be profiled through LD_PRELOAD).
#
# Neither needs the C++ runtime library (the source uses none of it), so the C driver links.
set -e
cd "$(dirname "$0")"
CC="${CC:-gcc}"
COMMON="-x c++ -std=c++17 -O3 -g -fno-exceptions -fno-rtti -fno-threadsafe-statics -Wall -Wextra"
"$CC" $COMMON -fno-omit-frame-pointer -o solver-dynamic solver.cpp
if "$CC" $COMMON -DNOLIBC -static -nostdlib -nostartfiles -fno-stack-protector \
     -fno-asynchronous-unwind-tables -fno-pie -no-pie -o solver.tmp solver.cpp -lgcc 2>build-static.log; then
  mv solver.tmp solver
  rm -f build-static.log
else
  cat build-static.log
  echo "static build failed; using the dynamic one"
  cp solver-dynamic solver
fi
