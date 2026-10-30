#!/usr/bin/env python3
"""Builds the negative-weight shortest-path instances in jobs/ and the evaluator's checker.

    python3 datasets/negsssp/build.py [--jobs DIR] [--only ID ...] [--record]

Each instance is jobs/<id>.sp (the graph, git-ignored, built here) and jobs/<id>.md (its card,
tracked: family, recipe, size). The graphs come from SPLIB 1.4's generators (splib/, by Cherkassky,
Goldberg and Radzik, compiled here with the toolchain's gcc) and from the generators below (the
"BAD" families of Cherkassky, Georgiadis, Goldberg, Tarjan and Werneck 2009 as Cassis, Karrenbauer,
Nusser and Rinaldi describe them (SEA 2025, appendix A), their "AUG" variants, and planted negative
or zero cycles behind random potentials). Every recipe is deterministic: the generators take
fixed seeds, and the Python ones use their own PRNG (SplitMix64), not Python's. MANIFEST.json
holds each built file's size and SHA-256; a build checks them, and --record writes them anew.
The comment and title lines of SPLIB's output are dropped: every file holds the p, n and a lines
only. bin/check is the checker (check.cpp) that the workflow's run_program step runs.
README.md says where everything comes from.
"""
import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
TOOLCHAIN = Path(os.environ.get("MHC_TOOLCHAIN", "~/.local/share/mhc-toolchain")).expanduser()
BIN = HERE / "bin"
MANIFEST = HERE / "MANIFEST.json"
INT32 = (-2**31, 2**31 - 1)
MASK = 2**64 - 1


class Random:
    """SplitMix64: the same numbers on every Python."""

    def __init__(self, seed):
        self.state = seed & MASK

    def next(self):
        self.state = (self.state + 0x9E3779B97F4A7C15) & MASK
        z = self.state
        z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & MASK
        z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & MASK
        return z ^ (z >> 31)

    def below(self, n):
        """A whole number in [0, n), without bias."""
        limit = (2**64 // n) * n
        while True:
            value = self.next()
            if value < limit:
                return value % n

    def between(self, low, high):
        return low + self.below(high - low + 1)

    def shuffle(self, items):
        for i in range(len(items) - 1, 0, -1):
            j = self.below(i + 1)
            items[i], items[j] = items[j], items[i]


class Graph:
    """Nodes 1..n, a source, and arcs as three parallel lists."""

    def __init__(self, n, source):
        self.n, self.source = n, source
        self.tails, self.heads, self.lengths = [], [], []

    def arc(self, u, v, w):
        self.tails.append(u)
        self.heads.append(v)
        self.lengths.append(w)

    @property
    def m(self):
        return len(self.tails)


# --- SPLIB's generators ---------------------------------------------------------------------------

def compile_tools():
    """bin/spgrid, bin/sprand, bin/spacyc (SPLIB 1.4, K&R C) and bin/check (C++17)."""
    BIN.mkdir(exist_ok=True)
    gcc, gxx = TOOLCHAIN / "bin" / "gcc", TOOLCHAIN / "bin" / "g++"
    for tool in (gcc, gxx):
        if not tool.exists():
            sys.exit(f"{tool} is missing: run toolchain/install.sh first (or set MHC_TOOLCHAIN)")
    for name in ("spgrid", "sprand", "spacyc"):
        # random.c is #included by each generator.
        subprocess.run([str(gcc), "-O2", "-std=gnu89", "-w", "-o", str(BIN / name),
                        str(HERE / "splib" / f"{name}.c"), "-lm"], check=True)
    subprocess.run([str(gxx), "-O2", "-std=c++17", "-o", str(BIN / "check"),
                    str(HERE / "check.cpp")], check=True)


def splib_lines(generator, args):
    """The p, n and a lines of a SPLIB generator's output, as bytes."""
    done = subprocess.run([str(BIN / generator), *map(str, args)], check=True,
                          stdout=subprocess.PIPE)
    lines = [line for line in done.stdout.split(b"\n") if line[:1] in (b"p", b"n", b"a")]
    return b"\n".join(lines) + b"\n"


def parse(data):
    """A Graph from the p, n and a lines of a file."""
    graph = None
    for line in data.split(b"\n"):
        if line[:1] == b"a":
            _, u, v, w = line.split()
            graph.arc(int(u), int(v), int(w))
        elif line[:1] == b"p":
            n = int(line.split()[2])
        elif line[:1] == b"n":
            graph = Graph(n, int(line.split()[1]))
    return graph


def splib(generator, *args):
    return parse(splib_lines(generator, args))


# --- The BAD families (CGGTW 2009; SEA 2025, appendix A) ------------------------------------------

def bad_bfct(k):
    """n = 4k-1, m = 5k-3: a path 3k-2 -> ... -> 1, every third node of it -> hub 3k-1, the hub ->
    k leaves; all arcs -1; the source is the path's first node."""
    graph = Graph(4 * k - 1, 3 * k - 2)
    for i in range(1, 3 * k - 2):
        graph.arc(i + 1, i, -1)
    for i in range(1, k + 1):
        graph.arc(3 * (i - 1) + 1, 3 * k - 1, -1)
    for leaf in range(3 * k, 4 * k):
        graph.arc(3 * k - 1, leaf, -1)
    return graph


def bad_gor(k):
    """n = 2k+1, m = 3k-1: a path 1 -> ... -> k (w(1,2) = -3k, then 1), each path node -> hub k+1
    (w(1,k+1) = -1, w(i,k+1) = 2(k-i)), the hub -> k leaves (-1); the source is 1."""
    graph = Graph(2 * k + 1, 1)
    hub = k + 1
    graph.arc(1, 2, -3 * k)
    graph.arc(1, hub, -1)
    for i in range(2, k):
        graph.arc(i, i + 1, 1)
    for i in range(2, k + 1):
        graph.arc(i, hub, 2 * (k - i))
    for i in range(1, k + 1):
        graph.arc(hub, hub + i, -1)
    return graph


def bad_rd(k):
    """n = 2k, m = 3k-2: x_i = 2i-1, y_i = 2i; x_i -> y_i (0), y_i -> x_{i+1} (-2), x_i -> x_{i+1}
    (-1); the source is 1."""
    graph = Graph(2 * k, 1)
    for i in range(1, k + 1):
        graph.arc(2 * i - 1, 2 * i, 0)
        if i < k:
            graph.arc(2 * i, 2 * i + 1, -2)
            graph.arc(2 * i - 1, 2 * i + 1, -1)
    return graph


def bad_rdb(k):
    """BAD-RD, and each y_i -> hub 2k+1 -> k leaves 2k+2 .. 3k+1 (all -1): n = 3k+1, m = 5k-2."""
    graph = bad_rd(k)
    graph.n = 3 * k + 1
    hub = 2 * k + 1
    for i in range(1, k + 1):
        graph.arc(2 * i, hub, -1)
    for leaf in range(hub + 1, 3 * k + 2):
        graph.arc(hub, leaf, -1)
    return graph


def bad_dfs(k):
    """BAD-RD with y_i -> y_{i+1} added, all arcs -1, x_i numbered i and y_i k+i: n = 2k,
    m = 4k-3; the source is 1."""
    graph = Graph(2 * k, 1)
    for i in range(1, k + 1):
        graph.arc(i, k + i, -1)
        if i < k:
            graph.arc(k + i, i + 1, -1)
            graph.arc(i, i + 1, -1)
            graph.arc(k + i, k + i + 1, -1)
    return graph


def topological_order(graph):
    indegree = [0] * (graph.n + 1)
    out = [[] for _ in range(graph.n + 1)]
    for index, (u, v) in enumerate(zip(graph.tails, graph.heads)):
        indegree[v] += 1
        out[u].append(index)
    order = [v for v in range(1, graph.n + 1) if indegree[v] == 0]
    for u in order:
        for index in out[u]:
            v = graph.heads[index]
            indegree[v] -= 1
            if indegree[v] == 0:
                order.append(v)
    if len(order) != graph.n:
        raise ValueError("the graph is not acyclic")
    return order, out


def augmented(graph, rng, factor=5):
    """SEA 2025's AUG variant of a DAG: the nodes renumbered at random, and factor * m new random
    arcs (no loop, no second arc between the same nodes) of one length W, the smallest that keeps
    every cycle's mean length at least 1 (W >= |P| + 1 - w(P) for every path P) and above every
    other arc's length."""
    order, out = topological_order(graph)
    longest = [0] * (graph.n + 1)  # the most of sum(1 - w) over the paths ending at a node
    for u in order:
        for index in out[u]:
            v = graph.heads[index]
            longest[v] = max(longest[v], longest[u] + 1 - graph.lengths[index])
    weight = max(max(longest) + 1, max(graph.lengths) + 1)
    if weight > INT32[1]:
        raise ValueError(f"the augmenting arcs' length {weight} is not a 32-bit number")
    label = list(range(1, graph.n + 1))
    rng.shuffle(label)
    label = [0] + label
    result = Graph(graph.n, label[graph.source])
    pairs = set()
    for u, v, w in zip(graph.tails, graph.heads, graph.lengths):
        result.arc(label[u], label[v], w)
        pairs.add(label[u] * (graph.n + 1) + label[v])
    added = 0
    while added < factor * graph.m:
        u, v = rng.between(1, graph.n), rng.between(1, graph.n)
        if u == v or u * (graph.n + 1) + v in pairs:
            continue
        pairs.add(u * (graph.n + 1) + v)
        result.arc(u, v, weight)
        added += 1
    shuffled(result, rng)
    return result


# --- Planted cycles and potentials -----------------------------------------------------------------

def planted(graph, rng, cycles, length, total):
    """`cycles` disjoint cycles of `length` random nodes each (never the source), whose arcs have
    length 0 but for one of each cycle with `total`: each cycle's length is `total` (-1: a negative
    cycle, 0: a zero cycle). length 0: one cycle through every node but the source."""
    nodes = [v for v in range(1, graph.n + 1) if v != graph.source]
    rng.shuffle(nodes)
    if length == 0:
        cycles, length = 1, len(nodes)
    if cycles * length > len(nodes):
        raise ValueError("not enough nodes for the cycles")
    for c in range(cycles):
        ring = nodes[c * length:(c + 1) * length]
        for i, u in enumerate(ring):
            graph.arc(u, ring[(i + 1) % length], total if i == 0 else 0)
    return graph


def potentials(graph, rng, bound):
    """Each node a random potential p in [0, bound], and each arc's length l + p(u) - p(v): every
    cycle keeps its length, and the arcs' lengths no longer show where the paths go."""
    p = [rng.between(0, bound) for _ in range(graph.n + 1)]
    graph.lengths = [w + p[u] - p[v] for u, v, w in zip(graph.tails, graph.heads, graph.lengths)]
    return graph


def shuffled(graph, rng):
    """The arcs in a random order: a planted or added arc is not where it was added."""
    order = list(range(graph.m))
    rng.shuffle(order)
    graph.tails = [graph.tails[i] for i in order]
    graph.heads = [graph.heads[i] for i in order]
    graph.lengths = [graph.lengths[i] for i in order]
    return graph


def text(graph):
    low, high = min(graph.lengths), max(graph.lengths)
    if low < INT32[0] or high > INT32[1]:
        raise ValueError(f"arc lengths {low} .. {high} are not 32-bit numbers")
    head = f"p sp {graph.n} {graph.m}\nn {graph.source}\n"
    body = "".join(f"a {u} {v} {w}\n" for u, v, w in zip(graph.tails, graph.heads, graph.lengths))
    return (head + body).encode()


# --- The instances ---------------------------------------------------------------------------------
# id -> (family, description, recipe words for the card, build function). Sizes are set so that
# the seed (seeds/baseline) takes from a fraction of a second to about half a minute on each.

NH = ["-cc", "-cl1", "-cm1", "-ax64", "-im-10000", "-il-1000", "-ix5", "-ih5", "-in0"]
FAMILIES = {
    "grid-nhard": "SPGRID hard grids with negative inter-layer arcs (Cherkassky, Goldberg and "
                  "Radzik 1996: the NH grids): layers of 32 nodes on a cycle with 64 more arcs, "
                  "each node with 5 arcs of length -10000 .. -1000 to the layer 5 ahead.",
    "acyc-neg": "SPACYC acyclic random networks with negative lengths (Cherkassky, Goldberg and "
                "Radzik 1996): a path through every node and random forward arcs, lengths -10000 .. 0.",
    "acyc-mix": "SPACYC acyclic random networks with lengths of both signs (Cherkassky, Goldberg "
                "and Radzik 1996: the P2N family).",
    "rand-pot": "SPRAND random networks (a cycle through every node and random arcs) whose "
                "positive lengths are changed by random node potentials, so that many are "
                "negative and no cycle is (Cherkassky, Goldberg and Radzik 1996: the P family).",
    "rand-nc": "SPRAND random networks with lengths of both signs: negative cycles abound "
               "(Cherkassky and Goldberg 1999: the Rand-5 family).",
    "grid-sq-nc": "SPGRID square grids whose in-layer arcs may be negative: many short negative "
                  "cycles (in the style of Cherkassky and Goldberg 1999's SQNC grids).",
    "bad-bfct": "BAD-BFCT (Cherkassky, Georgiadis, Goldberg, Tarjan and Werneck 2009): a path, "
                "every third node of it to a hub, the hub to many leaves; all arcs -1.",
    "bad-gor": "BAD-GOR (same source): a path whose nodes reach a hub through ever better arcs, "
               "the hub to many leaves.",
    "bad-rd": "BAD-RD (same source): a ladder of 0, -1 and -2 arcs.",
    "bad-rdb": "BAD-RDB (same source): BAD-RD whose upper nodes all lead to a hub with many leaves.",
    "bad-dfs": "BAD-DFS (same source): a two-row ladder, all arcs -1.",
    "aug": "An AUG variant (Cassis, Karrenbauer, Nusser and Rinaldi, SEA 2025) of a BAD graph: "
           "nodes renumbered at random and five times as many random arcs of one large length, "
           "which make cycles but no negative one.",
    "planted": "A random network (SPRAND, or an SPGRID grid) with planted cycles of length 0 "
               "but one arc of -1 or 0 each, whose lengths are then changed by random node "
               "potentials and whose arcs are shuffled (in the style of Cherkassky and Goldberg "
               "1999's families with few long or Hamiltonian negative cycles).",
}


def splib_recipe(family, generator, *args):
    words = f"{generator} " + " ".join(map(str, args))
    return family, words, lambda: splib_lines(generator, args)


def python_recipe(family, words, build):
    return family, words, lambda: text(build())


def aug_of(bad, k, seed):
    return lambda: augmented(bad(k), Random(seed))


def planted_rand(n, m, seed, cycles, length, total, bound=1_000_000):
    def build():
        graph = splib("sprand", n, m, seed, "-ll32000", "-cl1")
        graph = planted(graph, Random(seed), cycles, length, total)
        return shuffled(potentials(graph, Random(seed + 1), bound), Random(seed + 2))
    return build


def planted_grid(x, y, seed, cycles, length, total, bound=1_000_000):
    def build():
        graph = splib("spgrid", x, y, seed, "-cl32000", "-cm0")
        graph = planted(graph, Random(seed), cycles, length, total)
        return shuffled(potentials(graph, Random(seed + 1), bound), Random(seed + 2))
    return build


INSTANCES = {
    "grid-nhard-256": splib_recipe("grid-nhard", "spgrid", 256, 32, 111, *NH),
    "grid-nhard-512": splib_recipe("grid-nhard", "spgrid", 512, 32, 211, *NH),
    "grid-nhard-1024": splib_recipe("grid-nhard", "spgrid", 1024, 32, 311, *NH),
    "acyc-neg-8k": splib_recipe("acyc-neg", "spacyc", 8192, 131072, 561, "-lm-10000", "-ll0", "-cl-1"),
    "acyc-neg-16k": splib_recipe("acyc-neg", "spacyc", 16384, 262144, 661, "-lm-10000", "-ll0", "-cl-1"),
    "acyc-neg-32k": splib_recipe("acyc-neg", "spacyc", 32768, 524288, 761, "-lm-10000", "-ll0", "-cl-1"),
    "acyc-mix-3k": splib_recipe("acyc-mix", "spacyc", 16384, 262144, 961, "-lm-3000", "-ll7000"),
    "acyc-mix-6k": splib_recipe("acyc-mix", "spacyc", 16384, 262144, 663, "-lm-6000", "-ll4000"),
    "rand-pot-128k": splib_recipe("rand-pot", "sprand", 131072, 524288, 961, "-pl1000000", "-cl1"),
    "rand-pot-1m": splib_recipe("rand-pot", "sprand", 1048576, 4194304, 963, "-pl10000", "-cl1"),
    "rand-nc-4k": splib_recipe("rand-nc", "sprand", 262144, 1310720, 11, "-lm-4000", "-ll32000"),
    "rand-nc-64k": splib_recipe("rand-nc", "sprand", 262144, 1310720, 13, "-lm-64000", "-ll32000"),
    "grid-sq-nc": splib_recipe("grid-sq-nc", "spgrid", 512, 512, 111, "-cl32000", "-cm-1000"),
    "bad-bfct": python_recipe("bad-bfct", "bad_bfct(k=20000)", lambda: bad_bfct(20000)),
    "bad-gor": python_recipe("bad-gor", "bad_gor(k=20000)", lambda: bad_gor(20000)),
    "bad-rd": python_recipe("bad-rd", "bad_rd(k=500000)", lambda: bad_rd(500000)),
    "bad-rdb": python_recipe("bad-rdb", "bad_rdb(k=20000)", lambda: bad_rdb(20000)),
    "bad-dfs": python_recipe("bad-dfs", "bad_dfs(k=500000)", lambda: bad_dfs(500000)),
    "aug-bfct": python_recipe("aug", "augmented(bad_bfct(k=7000), seed 21)", aug_of(bad_bfct, 7000, 21)),
    "aug-gor": python_recipe("aug", "augmented(bad_gor(k=14000), seed 22)", aug_of(bad_gor, 14000, 22)),
    "aug-rd": python_recipe("aug", "augmented(bad_rd(k=10000), seed 23)", aug_of(bad_rd, 10000, 23)),
    "aug-rdb": python_recipe("aug", "augmented(bad_rdb(k=8000), seed 24)", aug_of(bad_rdb, 8000, 24)),
    "aug-dfs": python_recipe("aug", "augmented(bad_dfs(k=10000), seed 25)", aug_of(bad_dfs, 10000, 25)),
    "planted-long": python_recipe(
        "planted", "sprand 262144 1048576 31 -ll32000 -cl1; 1 cycle of 1000 nodes, length -1; "
        "potentials 0 .. 1000000", planted_rand(262144, 1048576, 31, 1, 1000, -1)),
    "planted-zero": python_recipe(
        "planted", "sprand 262144 1048576 33 -ll32000 -cl1; 1 cycle of 1000 nodes, length 0; "
        "potentials 0 .. 1000000", planted_rand(262144, 1048576, 33, 1, 1000, 0)),
    "planted-few": python_recipe(
        "planted", "spgrid 256 256 35 -cl32000 -cm0; 4 cycles of 4096 nodes, length -1 each; "
        "potentials 0 .. 1000000", planted_grid(256, 256, 35, 4, 4096, -1)),
    "planted-ham": python_recipe(
        "planted", "spgrid 256 256 37 -cl32000 -cm0; 1 cycle through every node but the source, "
        "length -1; potentials 0 .. 1000000", planted_grid(256, 256, 37, 1, 0, -1)),
}


def card(identifier, family, words, n, m, source):
    return (f"# {identifier}\n\n{FAMILIES[family]}\n\n"
            f"- Graph: `{identifier}.sp`, {n} nodes, {m} arcs, source {source}\n"
            f"- Recipe: `{words}`\n")


def header(data):
    """n, m and the source from a file's first lines."""
    p_line, n_line = data[:200].split(b"\n")[:2]
    return int(p_line.split()[2]), int(p_line.split()[3]), int(n_line.split()[1])


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--jobs", default=str(ROOT / "jobs"), help="where the instances go")
    parser.add_argument("--only", nargs="*", help="build these instances only")
    parser.add_argument("--record", action="store_true",
                        help="write the built files' sizes and digests into MANIFEST.json")
    args = parser.parse_args()
    jobs = Path(args.jobs)
    jobs.mkdir(parents=True, exist_ok=True)
    compile_tools()
    manifest = json.loads(MANIFEST.read_text()) if MANIFEST.exists() else {}
    recorded = manifest.setdefault("instances", {})
    wrong, changed = [], False
    for identifier, (family, words, build) in INSTANCES.items():
        if args.only and identifier not in args.only:
            continue
        data = build()
        n, m, source = header(data)
        digest = hashlib.sha256(data).hexdigest()
        (jobs / f"{identifier}.sp").write_bytes(data)
        (jobs / f"{identifier}.md").write_text(card(identifier, family, words, n, m, source))
        entry = {"family": family, "recipe": words, "n": n, "m": m, "source": source,
                 "bytes": len(data), "sha256": digest}
        known = recorded.get(identifier)
        if args.record or known is None:
            recorded[identifier] = {**(known or {}), **entry}
            changed = True
        elif known.get("sha256") != digest:
            wrong.append(identifier)
        print(f"{identifier}: n={n} m={m} {len(data) / 1e6:.1f} MB"
              + (" (DIFFERS from MANIFEST.json)" if identifier in wrong else ""), flush=True)
    if changed:
        MANIFEST.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    if wrong:
        sys.exit(f"{len(wrong)} instances differ from MANIFEST.json: {', '.join(wrong)}")


if __name__ == "__main__":
    main()
