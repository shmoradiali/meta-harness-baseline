#!/bin/sh
# GabowBeautified.h (Ansaripour, Danaei and Mehlhorn's implementation of Gabow's algorithm, from
# the companion page, unchanged) compiled against leda_shim.h, with main.cpp reading the input and
# writing the matching.
set -e
g++ -O2 -g -std=c++20 -DMATCHING_HEADER='"GabowBeautified.h"' -DMATCHING_CLASS=G_card_matching \
  -o solver main.cpp -lpthread
