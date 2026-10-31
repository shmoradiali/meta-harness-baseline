#!/usr/bin/env python3
"""Builds the negative-weight shortest-path instances (data/ and train/) and the evaluator's checker.

    python3 datasets/negsssp/build.py [--data DIR] [--train DIR] [--only ID|SCALE ...] [--record]

data/ is the collection: every family at every scale (m, the number of arcs, about 10^4, 10^5,
10^6 and 10^7), two instances of each. train/ is what the search evaluates: the instances of one
scale (TRAIN_SCALE, 10^6), as second names (hard links) of data/'s files. Each instance is
<id>.sp (the graph, git-ignored, built here) and <id>.md (its card, tracked: family, scale,
recipe, size), with id <family>-<scale>-<instance>; README.md beside them (README-instances.md
here) states the problem. The graphs come from SPLIB 1.4's generators (splib/, by Cherkassky,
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
import shutil
import subprocess
import sys
import time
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
    "rand-pot": "SPRAND random networks (a cycle through every node and random arcs) whose "
                "positive lengths are changed by random node potentials, so that many are "
                "negative and no cycle is (Cherkassky, Goldberg and Radzik 1996: the P family).",
    "rand-nc": "SPRAND random networks with lengths of both signs: negative cycles abound "
               "(Cherkassky and Goldberg 1999: the Rand-5 family).",
    "bad-bfct": "BAD-BFCT (Cherkassky, Georgiadis, Goldberg, Tarjan and Werneck 2009): a path, "
                "every third node of it to a hub, the hub to many leaves; all arcs -1.",
    "bad-gor": "BAD-GOR (same source): a path whose nodes reach a hub through ever better arcs, "
               "the hub to many leaves.",
    "aug-gor": "AUG-GOR (Cassis, Karrenbauer, Nusser and Rinaldi, SEA 2025): BAD-GOR with its "
               "nodes renumbered at random and five times as many random arcs of one large length, "
               "which make cycles but no negative one.",
    "aug-rd": "AUG-RD (same source): BAD-RD, a ladder of 0, -1 and -2 arcs, renumbered and "
              "augmented the same way.",
    "planted-long": "An SPRAND network with one planted cycle of zero-length arcs but one of -1 "
                    "(a negative cycle of n/256 nodes), whose lengths are then changed by random "
                    "node potentials and whose arcs are shuffled (in the style of Cherkassky and "
                    "Goldberg 1999's families with few long negative cycles).",
    "planted-zero": "The same with a cycle of length 0: no negative cycle, but one that a "
                    "careless test would take for one.",
}
# The scales of the collection (data/): m, the number of arcs, about 10^4 .. 10^7, and two
# instances of each family at each scale. train/, which the search evaluates, is one scale.
SCALES = {"1e4": 10_000, "1e5": 100_000, "1e6": 1_000_000, "1e7": 10_000_000}
REPLICAS = 2
TRAIN_SCALE = "1e6"


def relabeled(graph, rng):
    """The same graph with its nodes renumbered at random (a second instance of a family that
    has no randomness of its own)."""
    label = list(range(1, graph.n + 1))
    rng.shuffle(label)
    label = [0] + label
    graph.tails = [label[u] for u in graph.tails]
    graph.heads = [label[v] for v in graph.heads]
    graph.source = label[graph.source]
    return graph


def planted_rand(n, m, seed, length, total, bound=1_000_000):
    """SPRAND (n nodes, m - length arcs, lengths 0 .. 32000) and one planted cycle of `length`
    nodes and length `total`, behind random potentials, arcs shuffled."""
    graph = splib("sprand", n, m - length, seed, "-ll32000", "-cl1")
    graph = planted(graph, Random(seed), 1, length, total)
    return shuffled(potentials(graph, Random(seed + 1), bound), Random(seed + 2))


def recipe(family, m, replica, seed):
    """(the words for the card, a function that builds the file's bytes) of one instance of a
    family with about m arcs; `seed` is odd (SPLIB's generators want an odd seed)."""
    def splib_words(generator, *args):
        return f"{generator} " + " ".join(map(str, args)), lambda: splib_lines(generator, args)

    def python_words(words, build):
        return words, lambda: text(build())

    if family == "grid-nhard":
        return splib_words("spgrid", max(8, round(m / 254.3)), 32, seed, *NH)
    if family == "acyc-neg":
        return splib_words("spacyc", m // 16, m, seed, "-lm-10000", "-ll0", "-cl-1")
    if family == "rand-pot":
        return splib_words("sprand", m // 4, m, seed, "-pl1000000", "-cl1")
    if family == "rand-nc":
        return splib_words("sprand", m // 5, m, seed, "-lm-4000", "-ll32000")
    if family in ("bad-bfct", "bad-gor"):
        build, k = (bad_bfct, (m + 3) // 5) if family == "bad-bfct" else (bad_gor, (m + 1) // 3)
        if replica == 1:
            return python_words(f"{build.__name__}(k={k})", lambda: build(k))
        return python_words(f"relabeled({build.__name__}(k={k}), seed {seed})",
                            lambda: relabeled(build(k), Random(seed)))
    if family in ("aug-gor", "aug-rd"):
        build = bad_gor if family == "aug-gor" else bad_rd
        k = m // 18  # either has about 3k arcs, and augmented adds five times as many
        return python_words(f"augmented({build.__name__}(k={k}), seed {seed})",
                            lambda: augmented(build(k), Random(seed)))
    if family in ("planted-long", "planted-zero"):
        n = m // 4
        length, total = max(16, n // 256), (-1 if family == "planted-long" else 0)
        return python_words(f"sprand {n} {m - length} {seed} -ll32000 -cl1; 1 cycle of {length} "
                            f"nodes, length {total}; potentials 0 .. 1000000",
                            lambda: planted_rand(n, m, seed, length, total))
    raise ValueError(f"no family {family}")


def instances():
    """{id: (family, scale, replica, card words, build)}: every family at every scale, twice;
    <family>-<scale>-<replica>, e.g. bad-gor-1e6-2."""
    found = {}
    for index, family in enumerate(FAMILIES):
        for power, (scale, m) in enumerate(SCALES.items()):
            for replica in range(1, REPLICAS + 1):
                seed = 2 * (1000 * index + 10 * power + replica) + 1
                words, build = recipe(family, m, replica, seed)
                found[f"{family}-{scale}-{replica}"] = (family, scale, replica, words, build)
    return found


def card(identifier, family, scale, replica, words, n, m, source):
    return (f"# {identifier}\n\n{FAMILIES[family]}\n\n"
            f"- Graph: `{identifier}.sp`, {n} nodes, {m} arcs, source {source}\n"
            f"- Scale: m about {SCALES[scale]:,} (instance {replica} of {REPLICAS})\n"
            f"- Recipe: `{words}`\n")


def header(data):
    """n, m and the source from a file's first lines."""
    p_line, n_line = data[:200].split(b"\n")[:2]
    return int(p_line.split()[2]), int(p_line.split()[3]), int(n_line.split()[1])


def train_link(source, target):
    """target as a second name of source (a hard link: no second copy), else a copy."""
    if target.exists() or target.is_symlink():
        target.unlink()
    try:
        os.link(source, target)
    except OSError:
        shutil.copyfile(source, target)


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--data", default=str(ROOT / "data"), help="where the collection goes")
    parser.add_argument("--train", default=str(ROOT / "train"),
                        help=f"where the evaluated instances go (scale {TRAIN_SCALE})")
    parser.add_argument("--only", nargs="*", help="build these instances only (ids or scales)")
    parser.add_argument("--record", action="store_true",
                        help="write the built files' sizes and digests into MANIFEST.json")
    args = parser.parse_args()
    data_folder, train = Path(args.data), Path(args.train)
    data_folder.mkdir(parents=True, exist_ok=True)
    train.mkdir(parents=True, exist_ok=True)
    compile_tools()
    manifest = json.loads(MANIFEST.read_text()) if MANIFEST.exists() else {}
    recorded = manifest.setdefault("instances", {})
    wrong, changed = [], False
    for identifier, (family, scale, replica, words, build) in instances().items():
        if args.only and identifier not in args.only and scale not in args.only:
            continue
        started = time.time()
        data = build()
        n, m, source = header(data)
        digest = hashlib.sha256(data).hexdigest()
        graph = data_folder / f"{identifier}.sp"
        graph.write_bytes(data)
        text_card = card(identifier, family, scale, replica, words, n, m, source)
        (data_folder / f"{identifier}.md").write_text(text_card)
        if scale == TRAIN_SCALE:
            train_link(graph, train / f"{identifier}.sp")
            (train / f"{identifier}.md").write_text(text_card)
        entry = {"family": family, "scale": scale, "replica": replica, "recipe": words, "n": n,
                 "m": m, "source": source, "bytes": len(data), "sha256": digest,
                 "train": scale == TRAIN_SCALE}
        known = recorded.get(identifier)
        if args.record or known is None:
            recorded[identifier] = {**(known or {}), **entry}
            changed = True
        elif known.get("sha256") != digest:
            wrong.append(identifier)
        print(f"{identifier}: n={n} m={m} {len(data) / 1e6:.1f} MB in {time.time() - started:.0f} s"
              + (" (DIFFERS from MANIFEST.json)" if identifier in wrong else ""), flush=True)
        del data
    for name in ("data", "train"):
        # The problem statement, beside the instances of either folder.
        shutil.copyfile(HERE / "README-instances.md", (data_folder if name == "data" else train) / "README.md")
    if changed:
        manifest["train_scale"] = TRAIN_SCALE
        MANIFEST.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    if wrong:
        sys.exit(f"{len(wrong)} instances differ from MANIFEST.json: {', '.join(wrong)}")


if __name__ == "__main__":
    main()
