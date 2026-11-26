#!/bin/sh
# Builds the executable "solver" in this folder.  Usage: sh build.sh
#
# The executable is linked dynamically and carries debug information:
#   * a profiler that is loaded with LD_PRELOAD (gperftools' libprofiler.so)
#     only works with a dynamically linked executable;
#   * -g lets addr2line map the samples to source lines; it changes neither
#     the generated code nor the running time.
# No -static, no -s, and the compiler's default for position-independent
# executables are deliberate.  The C++ runtime library is the shared one of
# the compiler; the compiler of the toolchain records its location in the
# executable (RPATH), so the toolchain must be present at the same path when
# the solver runs.
set -e
cd "$(dirname "$0")"
CXX="${CXX:-g++}"
"$CXX" -std=c++17 -O2 -g -o solver main.cpp matching.cpp
