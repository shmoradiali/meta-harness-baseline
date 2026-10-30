#!/usr/bin/env bash
# Builds the toolchain that candidate programs are built and run with, the folder
# workflows/workflow.yaml names in program.tool_roots (toolchain/README.md): micromamba, one
# conda-forge environment with GCC/G++, binutils, make, CMake, Ninja and gperftools (the CPU
# profiler the evaluator uses when perf is not allowed), and bin/ with one wrapper per command.
# It needs the network (GitHub, conda-forge), about 1 GB and a few minutes, and no root rights.
#
#   toolchain/install.sh [ROOT]   # ROOT: default ~/.local/share/mhc-toolchain; it must not exist yet
set -euo pipefail
ROOT="$(realpath -m "${1:-$HOME/.local/share/mhc-toolchain}")"
MICROMAMBA_VERSION=2.9.0-0
MICROMAMBA_SHA256=366cd9cd8be14df1ab8ed50352a82111082a36686b2d389fdb79a92c3fafb3e3
RELEASES=https://github.com/mamba-org/micromamba-releases/releases/download/$MICROMAMBA_VERSION
if [ -e "$ROOT" ]; then
  echo "$ROOT exists: remove it first, or name another folder" >&2
  exit 1
fi
mkdir -p "$ROOT/bin" "$ROOT/dl"
cd "$ROOT/dl"
curl -fsSL -o micromamba-linux-64 "$RELEASES/micromamba-linux-64"
curl -fsSL -o micromamba-linux-64.sha256 "$RELEASES/micromamba-linux-64.sha256"
# The release's own checksum, and the one pinned here.
echo "$(awk '{print $1}' micromamba-linux-64.sha256)  micromamba-linux-64" | sha256sum -c -
echo "$MICROMAMBA_SHA256  micromamba-linux-64" | sha256sum -c -
install -m 0755 micromamba-linux-64 "$ROOT/micromamba"
export MAMBA_ROOT_PREFIX="$ROOT/mamba"
echo "== cpp env $(date)"
"$ROOT/micromamba" create -y -p "$ROOT/envs/cpp" -c conda-forge --override-channels \
  gcc=16.2 gxx=16.2 binutils make cmake ninja gperftools
"$ROOT/micromamba" clean --all -y
ENV="$ROOT/envs/cpp"
# One wrapper per command: a build's commands find bin/ first on their PATH.
wrap() {
  printf '#!/bin/sh\nexec %s "$@"\n' "$2" > "$ROOT/bin/$1"
  chmod 0755 "$ROOT/bin/$1"
}
for name in gcc cc; do wrap "$name" "$ENV/bin/x86_64-conda-linux-gnu-gcc"; done
for name in g++ c++; do wrap "$name" "$ENV/bin/x86_64-conda-linux-gnu-g++"; done
for name in ar nm objdump readelf addr2line c++filt strip ranlib gprof; do
  wrap "$name" "$ENV/bin/x86_64-conda-linux-gnu-$name"
done
for name in make cmake ninja; do wrap "$name" "$ENV/bin/$name"; done
# The profiler the evaluator preloads (runner/program.py): at a fixed place.
ln -s "$ENV/lib/libprofiler.so" "$ROOT/libprofiler.so"
cat > "$ROOT/README.md" <<'EOF'
# Toolchain

GCC 16.2 (gcc, g++: C++23 with -std=c++23), binutils, make, CMake and Ninja, from conda-forge.
bin/ holds one wrapper per command: gcc, cc, g++, c++, ar, nm, objdump, readelf, addr2line,
c++filt, strip, ranlib, gprof, make, cmake, ninja. libprofiler.so is gperftools' CPU profiler.
EOF
echo "== check $(date)"
home="$(mktemp -d)"
printf '#include <iostream>\nint main(){std::cout<<"g++ ok"<<std::endl;}\n' > "$home/t.cpp"
"$ROOT/bin/g++" -O2 -std=c++23 -o "$home/t" "$home/t.cpp"
"$home/t"
rm -rf "$home"
echo "== done $(date): $ROOT"
