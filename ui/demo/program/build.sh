#!/bin/sh
# Builds ./solver from solver.cpp with the toolchain's g++ (-g: the profiles name source lines).
set -e
g++ -O2 -g -std=c++17 -o solver solver.cpp
