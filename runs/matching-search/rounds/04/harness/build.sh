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
# Jumps are kept from crossing 32-byte boundaries (see STAGE in core.h), if the assembler can.
ALIGN="-Wa,-mbranches-within-32B-boundaries"
echo 'int main() { return 0; }' > probe.cpp
"$CC" -x c++ $ALIGN -c -o probe.o probe.cpp 2>/dev/null || ALIGN=""
rm -f probe.cpp probe.o
COMMON="-x c++ -std=c++17 -O3 -g -fno-exceptions -fno-rtti -fno-threadsafe-statics -Wall -Wextra $ALIGN"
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
