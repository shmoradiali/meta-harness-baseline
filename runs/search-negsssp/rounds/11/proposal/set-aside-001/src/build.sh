#!/bin/sh
set -eu
g++ -std=c++20 -O3 -DNDEBUG -g -Wall -Wextra -Wshadow main.cpp -o solver
