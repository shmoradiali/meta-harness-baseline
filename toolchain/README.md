# The programs' toolchain

`toolchain/install.sh` builds it in `~/.local/share/mhc-toolchain` (no root rights; about 1 GB):
conda-forge's GCC/G++ 16.2, binutils, make, CMake, Ninja and gperftools, with `bin/` holding one
wrapper per command and `libprofiler.so` linked at the top. The workflow names it in
`runner.program.tool_roots` and `folders.toolchain`:

- a build (`build.sh`) and every run of a program see it read-only, its `bin/` first on their PATH;
  a program built with its g++ finds its libstdc++ there (the compiler records the path);
- the evaluator symbolizes profiles with its `addr2line` (stiefel's system has none) and preloads
  its `libprofiler.so` for a profiled run;
- the proposer may read it, to build and test its program as the evaluator will.

stiefel's system has no compiler on PATH. Its `perf` (6.8) is there, but
`kernel.perf_event_paranoid` is 4, which lets no user sample: the profiles come from gperftools
until `sudo sysctl kernel.perf_event_paranoid=2` (and `profiler: auto` or `perf` in
`runner.program`).
