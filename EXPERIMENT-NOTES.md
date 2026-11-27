# Notes for running experiments with this repository

This file is for whoever runs experiments with this repository, person or AI, on any machine and
for any problem. It collects what was learned the hard way about measuring programs on a real
machine. **Please add to it**: when you find something that distorted your measurements, or a
rule that saved you, write it down here (below, under "Notes from experiments"). Give the date,
the machine, the problem, and how you measured it, so that the next reader can judge whether it
applies to them. Keep machine-specific settings in your own workflow file, not as the runner's
defaults: other people use the runner on other machines.

## Timing programs on a shared machine

### An idle core starts slow
A core with nothing to do drops to a low clock. When a program starts on it, the processor takes
tens to hundreds of milliseconds to raise the clock, and a short run pays for all of it.
- The runner warms the core up before each run, untimed (`runner.program.warmup_mhz`). The default,
  `auto`, keeps the core busy until its clock has risen above the base clock and stopped rising.
  A number of MHz waits for that clock instead, and 0 turns the warm-up off.
- A run's `result.json` records the warm-up: how long it took and the clock it reached.
- Without the warm-up, on stiefel (Xeon Gold 6240R, 2026-11-27): an idle core runs at 1 GHz and
  takes 40-340 ms to reach 3.7 GHz. A program that needs 1.3 ms took 3.5 ms. On a 58-graph matching
  set, the geometric mean of the best evolved program fell from 12.4 ms to 6.9 ms with the warm-up.
- The warm-up needs `/sys/devices/system/cpu/cpuN/cpufreq/scaling_cur_freq`. Without it (some
  virtual machines), `auto` does nothing.

### Turbo makes the clock depend on the rest of the chip
Above its base clock (2.4 GHz on stiefel), a processor runs as fast as its power and temperature
limits allow. The cores of a chip share one budget, so the clock a run gets depends on what other
users do on the other cores. Without root you cannot turn turbo off or fix the clock.
- On stiefel (2026-11-27), runs mostly got 3.7 GHz, and about 5% got 3.2 GHz, when the chip hit its
  power limit. The clock explained only 4-15% of the run-to-run spread. Correcting times by the
  measured clock made the results no steadier, because memory-bound programs do not slow down in
  proportion to the clock.

### Runs at the same time slow each other
Pinning a run to a core reserves nothing. The cores of a chip share the last-level cache and the
memory bandwidth, and other users' processes still run.
- On stiefel (2026-11-27, matching graphs of 10^6 edges, 4 runs at once): each other memory-heavy
  run going on at the same time added 2-5% to a run's time. Single big instances varied by up to
  15-23% between runs. The same runs one at a time were 18-24% faster on those graphs (no
  difference on graphs of 10^4 and 10^5 edges). Their spread was smaller too: 1.7-3.3% instead of
  3.0-3.8% (median over instances), and at worst 8-15% instead of 16-23%. Running one at a time
  removes only our own runs' share of this contention; other users' runs remain.
- Keep the number of runs at once (`parallel`) the same across everything you compare. Fewer at
  once gives steadier times for large inputs.
- CPU time (user and system) is disturbed less than wall-clock time by other processes on the
  same core, which is why the runner scores CPU time.

### Time what you mean to compare
A whole process's time includes starting it, loading libraries, reading and parsing the input,
building the input's structure, and writing the output. For a comparison of algorithms, time only
the algorithm. `run_program`'s `timing_report` lets the program's own trusted driver report the
time of the part that counts. An example is the matching experiment's driver
(`datasets/matching/driver/`): it reads the input itself and times only one call to the program's
function.
- On matching graphs of 10^4 edges, 89% of a program's whole-process time was outside the
  algorithm. On graphs of 10^6 edges it was 25%.
- When you change how runs are timed, time the baselines again the same way. A speedup over a
  baseline timed another way means nothing.

### Judge by the aggregate, and know your noise
- Measure your noise before you trust a difference: run the same program several times, in the
  same conditions as the evaluation.
- On stiefel (2026-11-27, with the warm-up and the driver), the per-instance spread was 3-4%
  (coefficient of variation; median over instances), and up to 15-23% on single big instances.
  The geometric mean over 58 instances, 3 runs each, repeated within 0.3-0.6% (standard
  deviation) within an hour. A difference of 2% between two such figures is real. A difference
  on one instance can be noise.
- Drift over hours, as other users come and go, is larger than drift within an hour. When you
  compare results taken far apart, run the reference again next to the new program.
- The median or the minimum of 3 runs was no steadier than their geometric mean.

### Check the machine before a long experiment
- `uptime` and `who`: how loaded and shared it is.
- `cat /proc/sys/kernel/perf_event_paranoid`: at 3 or 4, perf and hardware counters are not
  available, and the profiler falls back to gperftools.
- `cat /sys/kernel/mm/transparent_hugepage/enabled`: huge pages change memory-bound programs'
  times.
- Network file systems: put run scratch on a local disk (`runner.program.scratch`). If home
  folders need a Kerberos ticket, a long run dies silently when the ticket expires.

## Writing an experiment with this repository

- A workflow file is the experiment: state each choice in a comment beside it, with the date and
  who decided it.
- Keep what is specific to your machine or problem in your workflow file: cores, warm-up target,
  limits, instance folders. Change the runner only for what every experiment needs, and keep its
  defaults machine-independent.
- The runs' records go in git (`runs/`), but not data that can be rebuilt (graphs, built programs,
  scratch). `runs/README.md` lists the runs.
- Test a workflow on a scratch copy first: a copy with two small instances and its own run folder,
  run end to end.

## Notes from experiments

Add yours here, newest first: the date, machine, problem, what happened, and what you did about
it.

- 2026-11-27, stiefel, maximum cardinality matching: the sections above on the warm-up, turbo, runs
  at once, timing only the algorithm, and the noise come from this experiment (the measurements
  are summarised in each section).
