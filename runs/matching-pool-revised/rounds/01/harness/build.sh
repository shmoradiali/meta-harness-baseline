#!/bin/sh
# GabowRevised.h (Mehlhorn and Nobahari's implementation of their revised algorithm, from the
# companion page, unchanged) compiled against leda_shim.h, with main.cpp reading the input and
# writing the matching.
set -e
g++ -O2 -g -std=c++20 -DMATCHING_HEADER='"GabowRevised.h"' -DMATCHING_CLASS=G_card_matching_GR \
  -o solver main.cpp -lpthread
