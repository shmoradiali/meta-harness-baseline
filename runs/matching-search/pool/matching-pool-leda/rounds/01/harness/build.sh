#!/bin/sh
# The LEDA library's MAX_CARD_MATCHING (LEDA 7.0's _mc_matching.c, from the companion page, unchanged)
# compiled against leda_shim.h (the LEDA/ headers here point to it), with main.cpp reading the input,
# calling it and writing the matching.
set -e
g++ -O2 -g -std=c++20 -I. -o solver main.cpp _mc_matching.cpp -lpthread
