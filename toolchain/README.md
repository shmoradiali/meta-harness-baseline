# The base model's toolchain

`install.sh` builds the programs the base model's shell commands may run, in user space:

```bash
toolchain/install.sh [ROOT]   # ROOT: default ~/.local/share/mh-toolchain; it must not exist yet
```

It needs the network (GitHub, conda-forge, PyPI), about 3.6 GB and a quarter of an hour. It
downloads micromamba 2.9.0-0 (checked against the release's sha256 and the one pinned in the
script), creates two conda-forge environments under `ROOT/envs/`, writes one wrapper per command
in `ROOT/bin/` and a short `ROOT/README.md`, empties micromamba's package cache, and checks the
main programs once (the Python packages, Node.js, ripgrep, Sage, g++, GAP, nauty and z3).
`workflows/workflow.yaml` names the folder in `models.base_model.tool_roots`: the model's commands
may read and run everything in it, with `bin/` first on their PATH (`runner/cli_episode.py`).
That is why `ROOT/README.md` names nothing but the programs.

| `ROOT/` | What it holds |
| --- | --- |
| `envs/sci` | Python 3.11 (conda-forge) with gmpy2 2.3.1, networkx 3.5, numpy 2.2.6, pandas 2.3.3, scikit-learn 1.7.2, scipy 1.16.2, sympy 1.14.0 and z3-solver 5.1.0.0 (pip, pinned); Node.js 22; ripgrep |
| `envs/sage` | SageMath 9.5 on its own Python 3.10 (conda-forge) |
| `bin/` | two-line `sh` wrappers that `exec` an environment's program: `python`, `python3`, `pip`, `pip3`, `node`, `npm`, `npx`, `rg`, `z3` (`envs/sci`); `sage`, `gcc`, `cc`, `g++`, `c++` (conda-forge's GCC 9.5), `gap`, `Singular`, `gp`, `maxima`, `maxima-sage`, `glpsol`, `dreadnaut`, `cddexec` and nauty's graph tools as `nauty-<name>`, `nauty-gengL`, `nauty-genbgL` and `nauty-ancestorg` among them (`envs/sage`) |
| `micromamba`, `dl/`, `mamba/` | the installer, its download and its (emptied) cache |

Built on 2026-10-21 on stiefel, it gave Python 3.11.17, Node.js 22.23.2, ripgrep 15.2.0 and
SageMath 9.5 (with numpy 1.26.4, scipy 1.15.2, sympy 1.14.0 and networkx 2.8.8 on its Python).
The conda packages other than the pinned Python packages are not pinned to a build: a later build
resolves the newest ones conda-forge then has.

## Where it comes from

MathArena ran GPT-6.1 Sol on the ArxivMath and BrokenArxiv sets of September 2026 in its harness
image `matharena-harness-arxivlean:lean4.31` (`docker/harness-arxivlean/Dockerfile` of MathArena's
code at commit e921f1a): Debian 12 (`node:22-bookworm-slim`), a Python 3.11.2 virtualenv with
exactly the eight pip packages above (`python-requirements.txt`), Node.js 22, ripgrep, Debian's
`sagemath=9.5-6`, Lean 4.31.0 and TeX Live, with `/work` as the working folder. The run-time
instruction in each problem file names Python with these packages, Node.js and SageMath 9.5. Its
August 2026 sets, the search's problems since 2026-10-25 (with GPT-6 Astra (low)'s runs), name the
same image (`configs/competitions/arxiv/august.yaml`, `arxiv_false/august.yaml`); the figures
below are those of GPT-6.1 Sol's September runs.

What differs here:

- No Lean and no TeX Live (no problem of these sets asks for either; GPT-6.1 Sol's recorded runs
  never called `lean`).
- Sage is conda-forge's 9.5 on Python 3.10, not Debian's 9.5 on Python 3.11.2 with Debian's numpy
  1.24.2, scipy 1.10.1 and sympy 1.11.1. GAP, PARI/GP, Singular, Maxima, GLPK and nauty come with
  it; `bin/` puts them on PATH under the image's Debian names (`gap`, `Singular`, `gp`,
  `maxima-sage`, `glpsol`, `dreadnaut`, `nauty-geng`, ...; plain `geng` did not exist in the
  image either), with the `z3` command of z3-solver. Not built: Lean, TeX Live, `make`.
- The C/C++ compiler is conda-forge's GCC 9.5 from the Sage environment (`gcc`, `cc`, `g++`,
  `c++`), not Debian's gcc/g++ 12.2: this machine has none of its own. GCC 9.5 compiles C++14 by
  default (12.2: C++17) and takes `-std=c++2a`, not `-std=c++20`: code that uses C++17 without
  `-std` (structured bindings, `std::optional`, `std::gcd`) warns or fails, where MathArena's runs
  compiled it (about 10 of the 25 or so recorded runs that compiled C or C++ gave no `-std`; the
  smoke run's model recompiled with `-std=c++17` after the warning). GPT-6.1 Sol's recorded runs on these
  sets called `python` in 236 of 325 runs, `sage` in 197, `z3` in 56, `g++` in 39, `gap` in 38,
  `nauty-geng`/`geng` in about 30, `Singular` in 14 and `gp` in 8.
- The image also had `nauty-gengL`, `nauty-genbgL`, `nauty-ancestorg` and `cddexec` on PATH (each
  named in recorded runs): `bin/` has them since 2026-10-21 (added by hand to the toolchain built
  that day, as `install.sh` now writes them). The image's other Debian programs that recorded runs
  never named are not checked.
- Python is conda-forge's 3.11 (3.11.17), not Debian's 3.11.2; the pip packages are the same
  versions.

The rest of MathArena's container, what the base model sees at run time, is the evaluator's:
`models.base_model.work_mount` (the work folder at `/work`, `HOME=/work/.harness-home`,
`TMPDIR=/tmp`), no network for the model's commands, and `allow_login_shell=false`.
