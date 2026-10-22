#!/usr/bin/env bash
# Builds the base model's toolchain, the folder workflows/workflow.yaml names in
# models.base_model.tool_roots (toolchain/README.md): micromamba, a conda-forge environment with
# Python 3.11, the pinned scientific packages, Node.js 22 and ripgrep, one with SageMath 9.5 on its
# own Python, and bin/ with one wrapper per command. It needs the network (GitHub, conda-forge,
# PyPI), about 3.6 GB and a quarter of an hour, and no root rights.
#
#   toolchain/install.sh [ROOT]   # ROOT: default ~/.local/share/mh-toolchain; it must not exist yet
set -euo pipefail
ROOT="$(realpath -m "${1:-$HOME/.local/share/mh-toolchain}")"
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
echo "== sci env $(date)"
"$ROOT/micromamba" create -y -p "$ROOT/envs/sci" -c conda-forge --override-channels \
  python=3.11 nodejs=22 ripgrep pip
"$ROOT/envs/sci/bin/python" -m pip install --no-cache-dir --disable-pip-version-check \
  gmpy2==2.3.1 networkx==3.5 numpy==2.2.6 pandas==2.3.3 scikit-learn==1.7.2 scipy==1.16.2 \
  sympy==1.14.0 z3-solver==5.1.0.0
echo "== sage env $(date)"
"$ROOT/micromamba" create -y -p "$ROOT/envs/sage" -c conda-forge --override-channels \
  sage=9.5 python=3.10
"$ROOT/micromamba" clean --all -y
# One wrapper per command: the model's commands find bin/ first on their PATH.
wrap() {
  printf '#!/bin/sh\nexec %s "$@"\n' "$2" > "$ROOT/bin/$1"
  chmod 0755 "$ROOT/bin/$1"
}
for name in python python3; do wrap "$name" "$ROOT/envs/sci/bin/python3"; done
for name in pip pip3; do wrap "$name" "$ROOT/envs/sci/bin/python3 -m pip"; done
for name in node npm npx rg z3; do wrap "$name" "$ROOT/envs/sci/bin/$name"; done
SAGE_BIN="$ROOT/envs/sage/bin"
wrap sage "$SAGE_BIN/sage"
# What Debian's sagemath brings onto PATH in the reference image, under its Debian names: the
# compilers (here conda-forge's GCC 9.5: C++14 by default, -std=c++2a for C++20), GAP, Singular,
# PARI/GP, Maxima, GLPK, cddlib's cddexec and nauty (its graph tools as nauty-<name>).
for name in gcc cc; do wrap "$name" "$SAGE_BIN/x86_64-conda-linux-gnu-gcc"; done
for name in g++ c++; do wrap "$name" "$SAGE_BIN/x86_64-conda-linux-gnu-g++"; done
for name in gap Singular gp glpsol dreadnaut cddexec; do wrap "$name" "$SAGE_BIN/$name"; done
for name in maxima maxima-sage; do wrap "$name" "$SAGE_BIN/maxima"; done
for program in NRswitchg addedgeg addptg amtog ancestorg assembleg biplabg catg complg converseg \
    copyg countg cubhamg deledgeg delptg dimacs2g directg dretodot dretog edgetransg genbg genbgL \
    geng gengL genposetg genquarticg genrang genspecialg gentourng gentreeg hamheuristic labelg \
    linegraphg listg multig newedgeg pickg planarg productg ranlabg shortg showg subdivideg \
    twohamg underlyingg vcolg watercluster2; do
  if [ -x "$SAGE_BIN/$program" ]; then wrap "nauty-$program" "$SAGE_BIN/$program"; fi
done
# The model's commands may read the whole root: this README says what it holds, nothing else.
cat > "$ROOT/README.md" <<'EOF'
# Toolchain

Python 3.11 with gmpy2 2.3.1, networkx 3.5, numpy 2.2.6, pandas 2.3.3, scikit-learn 1.7.2,
scipy 1.16.2, sympy 1.14.0 and z3-solver 5.1.0.0; Node.js 22; ripgrep; SageMath 9.5 on its own
Python 3.10, with GAP, Singular, PARI/GP, Maxima, GLPK, nauty and a C/C++ compiler.

bin/ holds one wrapper per command: python, python3, pip, pip3, node, npm, npx, rg, sage, z3,
gcc, cc, g++, c++ (GCC 9.5: C++14 by default; -std=c++17, or -std=c++2a for C++20), gap,
Singular, gp, maxima, maxima-sage, glpsol, dreadnaut, cddexec and nauty's programs as
nauty-<name> (nauty-geng, nauty-gengL, nauty-labelg, ...). Sage needs an existing, writable HOME.
EOF
echo "== check $(date)"
"$ROOT/bin/python" -c 'import gmpy2, networkx, numpy, pandas, scipy, sklearn, sympy, z3'
"$ROOT/bin/node" --version
"$ROOT/bin/rg" --version | head -1
home="$(mktemp -d)"
HOME="$home" "$ROOT/bin/sage" -c 'print(version()); assert ZZ(2026).factor().value() == 2026'
printf '#include <iostream>\nint main(){std::cout<<"g++ ok"<<std::endl;}\n' > "$home/t.cpp"
"$ROOT/bin/g++" -O2 -std=c++17 "$home/t.cpp" -o "$home/t" && "$home/t"
echo 'Print(Factorial(10), "\n"); QUIT;' > "$home/t.g"
HOME="$home" "$ROOT/bin/gap" -q "$home/t.g"
test "$("$ROOT/bin/nauty-geng" -q 5 | wc -l)" -eq 34
"$ROOT/bin/z3" --version
rm -rf "$home"
echo "== done $(date): $ROOT"
