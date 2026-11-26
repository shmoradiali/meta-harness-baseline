#!/usr/bin/env python3
"""Builds the maximum-matching instances (data-matching/ and train-matching/) and the checker.

    python3 datasets/matching/build.py [--data DIR] [--train DIR] [--only ID|SCALE|FAMILY ...] [--record]
    python3 datasets/matching/build.py --cards     # the cards again from MANIFEST.json, no graph built

data-matching/ is the collection: every generated family at every scale (m, the number of edges,
about 10^4, 10^5, 10^6 and 10^7), two instances of each, and real-world graphs of SNAP at their
own sizes. train-matching/ is what a run evaluates: the instances of one scale (TRAIN_SCALE,
10^6), as second names (hard links) of data-matching/'s files. Each instance is <id>.edge (the
graph, git-ignored, built here) and <id>.md (its card, tracked), with id
<family>-<scale>-<instance> for a generated graph (e.g. tri-one-1e6-2) and snap-<name> for a SNAP
graph; README.md beside them (README-instances.md here) states the problem.

The generated families follow the generators of the First DIMACS Implementation Challenge
(1990-91, cardinality matching: random.c, hardcard.f, t.f, tt.f, in pub/netflow/generators/matching
of archive.dimacs.rutgers.edu), the grid graphs of Huang and Stein (SEA 2017), and the worst-case
chain graphs of the companion page of Mehlhorn and Nobahari's paper (mc_timing_short_chains.cpp,
mc_timing_long_chains.cpp; Ansaripour, Danaei and Mehlhorn, arXiv:2409.14849). Every recipe is
deterministic: the Python generators use their own PRNG (SplitMix64), not Python's. The SNAP
graphs are downloaded (into downloads/ here) and made simple and undirected: loops dropped, each
pair of nodes once, the nodes renumbered 1..N in the order of their SNAP ids. MANIFEST.json holds
each download's and each built file's size and SHA-256; a build checks them, and --record writes
them anew. Every file holds the p and e lines only (no comment naming its family). bin/check is the
checker (check.cpp) that the workflow's run_program step runs. README.md says where everything
comes from.
"""
import argparse
import gzip
import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
TOOLCHAIN = Path(os.environ.get("MHC_TOOLCHAIN", "~/.local/share/mhc-toolchain")).expanduser()
BIN = HERE / "bin"
DOWNLOADS = HERE / "downloads"
MANIFEST = HERE / "MANIFEST.json"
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

    def chance(self, numerator, denominator):
        return self.below(denominator) < numerator

    def shuffle(self, items):
        for i in range(len(items) - 1, 0, -1):
            j = self.below(i + 1)
            items[i], items[j] = items[j], items[i]


class Graph:
    """Nodes 1..n and edges as two parallel lists, in their order of creation."""

    def __init__(self, n=0):
        self.n = n
        self.us, self.vs = [], []

    def node(self):
        self.n += 1
        return self.n

    def edge(self, u, v):
        self.us.append(u)
        self.vs.append(v)

    @property
    def m(self):
        return len(self.us)


def text(graph):
    head = f"p edge {graph.n} {graph.m}\n"
    return (head + "".join(f"e {u} {v}\n" for u, v in zip(graph.us, graph.vs))).encode()


def permuted(graph, rng):
    """The same graph with its nodes renumbered at random and its edges in a random order, each
    edge keeping its two ends in their order (the companion page's permute(G): G.sort_nodes and
    G.sort_edges with random lists)."""
    label = list(range(1, graph.n + 1))
    rng.shuffle(label)
    label = [0] + label
    order = list(range(graph.m))
    rng.shuffle(order)
    us = [label[graph.us[i]] for i in order]
    vs = [label[graph.vs[i]] for i in order]
    graph.us, graph.vs = us, vs
    return graph


# --- The generated families --------------------------------------------------------------------------

def random_graph(n, m, rng):
    """DIMACS random.c: n nodes and m distinct edges, each pair of distinct nodes equally likely,
    printed as (smaller, larger) in the order drawn. (random.c itself caps n at 10000 and its
    n*n overflows above 46340; this draws the same distribution for any n.)"""
    graph = Graph(n)
    seen = set()
    while graph.m < m:
        u, v = rng.below(n) + 1, rng.below(n) + 1
        if u == v:
            continue
        if u > v:
            u, v = v, u
        key = u * (n + 1) + v
        if key in seen:
            continue
        seen.add(key)
        graph.edge(u, v)
    return graph


def hardcard(k):
    """DIMACS hardcard.f (R. B. Mattingly, 1991): the graphs on which Gabow (JACM 1976) showed
    Edmonds' algorithm slow. n = 6k, m = 8k^2: nodes 1..4k form a complete graph, and each odd
    node 2i-1 (i = 1..2k) has one more edge, to node 4k+i. The edges in hardcard.f's order."""
    k4 = 4 * k
    graph = Graph(6 * k)
    for i in range(1, k4):
        for j in range(i + 1, k4 + 1):
            graph.edge(i, j)
        if i % 2 == 1:
            graph.edge(i, k4 + (i + 1) // 2)
    return graph


def triangles(k, connected):
    """DIMACS t.f (connected 1: a chain of k triangles, each joined to the next at one node,
    m = 4k - 1) and tt.f (connected 3: joined at all three nodes, m = 6k - 3), by N. Ritchey and
    B. Mattingly (1991), in their order."""
    n = 3 * k
    graph = Graph(n)
    for triangle in range(1, k + 1):
        i1 = 3 * (triangle - 1) + 1
        i2 = i1 + 1
        for i in range(i1, i2 + 1):
            graph.edge(i, i + 1)
            if i < i2:
                graph.edge(i, i + 2)
    if connected == 1:
        i = 0
        step = 0
        for _ in range(1, k):
            step = (step + 1) % 3
            i = i + 1 if step == 1 else i + 4
            graph.edge(i, i + 3)
    else:
        for i in range(1, n - 2):
            graph.edge(i, i + 3)
    return graph


def grid(side, degree4, rng):
    """Huang and Stein (SEA 2017), "grid graphs with expected degree d": a side x side lattice
    in which each node adds each of its four lattice edges with probability p = 1 - (1 - d/4)^(1/2),
    so that each lattice edge is there with probability d/4. Drawn here edge by edge with that
    probability (degree4 = 4d, so that d = 3 gives 12/16), nodes row by row."""
    graph = Graph(side * side)
    for r in range(side):
        for c in range(side):
            v = r * side + c + 1
            if c + 1 < side and rng.chance(degree4, 16):
                graph.edge(v, v + 1)
            if r + 1 < side and rng.chance(degree4, 16):
                graph.edge(v, v + side)
    return graph


def chains(n, long_chains):
    """The companion page's mc_worst_case_gen(G, n, m = 4n, mode) (mc_timing_short_chains.cpp:
    mode 0, mc_timing_long_chains.cpp: mode 1): a complete graph on (int) sqrt(m) nodes, whose
    first node is z; n/8 chains of 8 nodes attached to z; with long chains, also one chain of 2k
    nodes for each k = 5, 6, ... below sqrt(n). chain(G, k, z) makes k nodes a0..a(k-1) and the
    edges a0-z, then a(i)-a(i+1) and a(i)-z for i = 1..k-2, then a0-a1. Nodes and edges in the
    order LEDA creates them."""
    graph = Graph()
    c = int(math.sqrt(4 * n))
    complete = [graph.node() for _ in range(c)]
    for i in range(c):
        for j in range(i + 1, c):
            graph.edge(complete[i], complete[j])
    z = complete[0]

    def chain(k):
        a = [graph.node() for _ in range(k)]
        graph.edge(a[0], z)
        for i in range(1, k - 1):
            graph.edge(a[i], a[i + 1])
            graph.edge(a[i], z)
        graph.edge(a[0], a[1])

    for _ in range(n // 8):
        chain(8)
    if long_chains:
        k = 5
        while k < math.sqrt(n):
            chain(2 * k)
            k += 1
    return graph


def chains_edges(n, long_chains):
    c = int(math.sqrt(4 * n))
    m = c * (c - 1) // 2 + (n // 8) * 14
    if long_chains:
        k = 5
        while k < math.sqrt(n):
            m += 4 * k - 2
            k += 1
    return m


def chains_n(m, long_chains):
    """The n whose chain graph has about m edges."""
    low, high = 8, 4 * m
    while low < high:
        mid = (low + high) // 2
        if chains_edges(mid, long_chains) < m:
            low = mid + 1
        else:
            high = mid
    return low


FAMILIES = {
    "rand-d3": "A random graph (DIMACS random.c, the First DIMACS Implementation Challenge): n "
               "nodes and m distinct edges drawn uniformly, average degree 3.",
    "rand-d8": "A random graph (DIMACS random.c) with m = 4n distinct edges, average degree 8: the "
               "random graphs of Ansaripour, Danaei and Mehlhorn (arXiv:2409.14849) and of the "
               "revisited paper's Table 1.",
    "hardcard": "Gabow's hard graphs for Edmonds' algorithm (DIMACS hardcard.f by R. B. Mattingly, "
                "after Gabow, JACM 1976): a complete graph on 4k nodes, every other one with a "
                "pendant node.",
    "tri-one": "A chain of triangles, each joined to the next by one edge (DIMACS t.f by N. Ritchey "
               "and B. Mattingly): many blossoms.",
    "tri-three": "A chain of triangles, each joined to the next at all three nodes (DIMACS tt.f by "
                 "N. Ritchey and B. Mattingly).",
    "grid-d3": "A square lattice with each edge kept with probability 3/4, average degree 3 "
               "(Huang and Stein, SEA 2017, after Crocker and Mattingly-Ritchey).",
    "chains-short": "A complete graph with n/8 short chains (8 nodes) attached to one of its nodes "
                    "(the companion page's worst-case generator, mode 0: a constant number of "
                    "iterations).",
    "chains-long": "The same with long chains of 10, 12, ... nodes (up to 2 sqrt(n)) attached too "
                   "(mode 1): the worst case of the companion page, about sqrt(n) iterations.",
}
# The scales of the collection: m, the number of edges, about 10^4 .. 10^7, and two instances of
# each family at each scale; train-matching/ is one scale.
SCALES = {"1e4": 10_000, "1e5": 100_000, "1e6": 1_000_000, "1e7": 10_000_000}
REPLICAS = 2
TRAIN_SCALE = "1e6"


def recipe(family, m, replica, seed):
    """(the words for the card, a function that builds the file's bytes) of one instance of a
    family with about m edges. A family with no randomness of its own (hardcard, the triangles,
    the chains) has as its second instance the first one permuted."""
    def words_build(words, build):
        return words, lambda: text(build())

    def maybe_permuted(words, build):
        if replica == 1:
            return words_build(words, build)
        return words_build(f"permuted({words}, seed {seed})", lambda: permuted(build(), Random(seed)))

    if family == "rand-d3":
        n = round(2 * m / 3)
        return words_build(f"random_graph(n={n}, m={m}, seed {seed})", lambda: random_graph(n, m, Random(seed)))
    if family == "rand-d8":
        n = m // 4
        return words_build(f"random_graph(n={n}, m={m}, seed {seed})", lambda: random_graph(n, m, Random(seed)))
    if family == "hardcard":
        k = max(1, round(math.sqrt(m / 8)))
        return maybe_permuted(f"hardcard(k={k})", lambda: hardcard(k))
    if family == "tri-one":
        k = (m + 1) // 4
        return maybe_permuted(f"triangles(k={k}, connected=1)", lambda: triangles(k, 1))
    if family == "tri-three":
        k = (m + 3) // 6
        return maybe_permuted(f"triangles(k={k}, connected=3)", lambda: triangles(k, 3))
    if family == "grid-d3":
        side = max(2, round(math.sqrt(m / 1.5)))
        return words_build(f"grid(side={side}, d=3, seed {seed})", lambda: grid(side, 12, Random(seed)))
    if family in ("chains-short", "chains-long"):
        long_chains = family == "chains-long"
        n = chains_n(m, long_chains)
        return maybe_permuted(f"chains(n={n}, long={long_chains})", lambda: chains(n, long_chains))
    raise ValueError(f"no family {family}")


# --- SNAP -----------------------------------------------------------------------------------------
# Real-world graphs of the Stanford Large Network Dataset Collection, as in Huang and Stein (SEA
# 2017) and in Koana, Korenwein, Nichterlein, Niedermeier and Zschoche (arXiv:1806.09683, whose
# Table 4 gives their maximum matchings): (name, URL, what it is). The scale is the nearest power
# of ten of the simple graph's m.
SNAP_BASE = "https://snap.stanford.edu/data/"
SNAP = [
    ("ca-GrQc", SNAP_BASE + "ca-GrQc.txt.gz", "the arXiv General Relativity collaboration network"),
    ("p2p-Gnutella08", SNAP_BASE + "p2p-Gnutella08.txt.gz", "a Gnutella peer-to-peer network (2002-08-08)"),
    ("ca-HepPh", SNAP_BASE + "ca-HepPh.txt.gz", "the arXiv High Energy Physics collaboration network"),
    ("email-Enron", SNAP_BASE + "email-Enron.txt.gz", "the Enron e-mail network"),
    ("amazon0302", SNAP_BASE + "amazon0302.txt.gz", "the Amazon co-purchasing network of 2003-03-02"),
    ("com-amazon", SNAP_BASE + "bigdata/communities/com-amazon.ungraph.txt.gz", "the Amazon product network"),
    ("com-dblp", SNAP_BASE + "bigdata/communities/com-dblp.ungraph.txt.gz", "the DBLP co-authorship network"),
    ("loc-gowalla", SNAP_BASE + "loc-gowalla_edges.txt.gz", "the Gowalla friendship network"),
    ("roadNet-PA", SNAP_BASE + "roadNet-PA.txt.gz", "the road network of Pennsylvania"),
    ("web-NotreDame", SNAP_BASE + "web-NotreDame.txt.gz", "the web graph of the University of Notre Dame"),
    ("as-skitter", SNAP_BASE + "as-skitter.txt.gz", "an Internet topology graph (Skitter traceroutes)"),
    ("soc-pokec", SNAP_BASE + "soc-pokec-relationships.txt.gz", "the Pokec social network"),
]


def download(name, url, recorded):
    """The downloaded file (fetched once into downloads/), checked against MANIFEST.json."""
    DOWNLOADS.mkdir(exist_ok=True)
    path = DOWNLOADS / url.rsplit("/", 1)[1]
    if not path.exists():
        print(f"  downloading {url}", flush=True)
        part = path.with_suffix(path.suffix + ".part")
        with urllib.request.urlopen(url, timeout=600) as response, open(part, "wb") as out:
            shutil.copyfileobj(response, out, 1 << 20)
        part.rename(path)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    known = recorded.get(name)
    if known and known.get("sha256") != digest:
        raise SystemExit(f"{path} differs from MANIFEST.json's download digest")
    recorded[name] = {"url": url, "file": path.name, "bytes": path.stat().st_size, "sha256": digest}
    return path


def snap_graph(path):
    """A SNAP edge list as a simple undirected graph: loops dropped, each pair of nodes once (in
    the orientation of its first line), nodes renumbered 1..N in the order of their SNAP ids."""
    pairs = []
    with gzip.open(path, "rt") as stream:
        for line in stream:
            if not line or line[0] in "#%":
                continue
            fields = line.split()
            if len(fields) >= 2:
                pairs.append((int(fields[0]), int(fields[1])))
    ids = sorted({x for pair in pairs for x in pair if True})
    label = {x: i + 1 for i, x in enumerate(ids)}
    graph = Graph(len(ids))
    seen = set()
    for a, b in pairs:
        if a == b:
            continue
        u, v = label[a], label[b]
        key = (min(u, v), max(u, v))
        if key in seen:
            continue
        seen.add(key)
        graph.edge(u, v)
    return graph


def snap_scale(m):
    return f"1e{max(4, min(7, round(math.log10(max(m, 1)))))}"


# --- The build ------------------------------------------------------------------------------------

def instances():
    """{id: (family, scale, replica, card words, build, description)} of the generated families:
    every family at every scale, twice."""
    found = {}
    for index, family in enumerate(FAMILIES):
        for power, (scale, m) in enumerate(SCALES.items()):
            for replica in range(1, REPLICAS + 1):
                seed = 2 * (1000 * index + 10 * power + replica) + 1
                words, build = recipe(family, m, replica, seed)
                found[f"{family}-{scale}-{replica}"] = (family, scale, replica, words, build,
                                                        FAMILIES[family])
    return found


def compile_checker():
    BIN.mkdir(exist_ok=True)
    gxx = TOOLCHAIN / "bin" / "g++"
    subprocess.run([str(gxx), "-O2", "-std=c++20", "-Wall", "-Wextra", "-o", str(BIN / "check"),
                    str(HERE / "check.cpp")], check=True)


def card(identifier, description, scale, replica, words, n, m, maximum):
    lines = [f"# {identifier}", "", description, "",
             f"- Graph: `{identifier}.edge`, {n} nodes, {m} edges"]
    if replica:
        lines.append(f"- Scale: m about {SCALES[scale]:,} (instance {replica} of {REPLICAS})")
    else:
        lines.append(f"- Scale: m about {SCALES[scale]:,}")
    lines.append(f"- Recipe: `{words}`")
    if maximum is not None:
        lines.append(f"- Maximum matching: {maximum} edges")
    return "\n".join(lines) + "\n"


def write_cards(recorded, data_folder, train):
    """Every recorded instance's card again, in both folders, from MANIFEST.json."""
    generated = instances()
    snap = {f"snap-{name}": what for name, url, what in SNAP}
    for identifier, entry in sorted(recorded.items()):
        if identifier in generated:
            description = generated[identifier][5]
        elif identifier in snap:
            description = f"A real-world graph of SNAP: {snap[identifier]}."
        else:
            continue
        text_card = card(identifier, description, entry["scale"], entry["replica"], entry["recipe"],
                         entry["n"], entry["m"], entry.get("maximum_matching"))
        (data_folder / f"{identifier}.md").write_text(text_card)
        if entry.get("train"):
            (train / f"{identifier}.md").write_text(text_card)
        print(f"{identifier}: card written")


def header(data):
    p_line = data[:100].split(b"\n")[0].split()
    return int(p_line[2]), int(p_line[3])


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
    parser.add_argument("--data", default=str(ROOT / "data-matching"), help="where the collection goes")
    parser.add_argument("--train", default=str(ROOT / "train-matching"),
                        help=f"where the evaluated instances go (scale {TRAIN_SCALE})")
    parser.add_argument("--only", nargs="*", help="build these instances only (ids, scales or families)")
    parser.add_argument("--record", action="store_true",
                        help="write the built files' sizes and digests into MANIFEST.json")
    parser.add_argument("--cards", action="store_true",
                        help="write the cards again from MANIFEST.json (with the maximum matchings), "
                             "without building any graph")
    args = parser.parse_args()
    data_folder, train = Path(args.data), Path(args.train)
    data_folder.mkdir(parents=True, exist_ok=True)
    train.mkdir(parents=True, exist_ok=True)
    manifest = json.loads(MANIFEST.read_text()) if MANIFEST.exists() else {}
    recorded = manifest.setdefault("instances", {})
    downloads = manifest.setdefault("downloads", {})
    if args.cards:
        write_cards(recorded, data_folder, train)
        return
    compile_checker()
    todo = dict(instances())
    for name, url, what in SNAP:
        identifier = f"snap-{name}"

        def build(name=name, url=url):
            return text(snap_graph(download(name, url, downloads)))

        known = recorded.get(identifier, {})
        todo[identifier] = ("snap", known.get("scale"), 0, f"SNAP {name} ({url}), made simple "
                            "and undirected", build, f"A real-world graph of SNAP: {what}.")
    wrong, changed = [], False
    for identifier, (family, scale, replica, words, build, description) in todo.items():
        wanted = not args.only or identifier in args.only or family in args.only or (
            scale is not None and scale in args.only) or (family == "snap" and "snap" in args.only)
        if not wanted:
            continue
        started = time.time()
        data = build()
        n, m = header(data)
        if family == "snap":
            scale = snap_scale(m)
        digest = hashlib.sha256(data).hexdigest()
        graph = data_folder / f"{identifier}.edge"
        graph.write_bytes(data)
        known = recorded.get(identifier) or {}
        maximum = known.get("maximum_matching") if known.get("sha256") == digest else None
        text_card = card(identifier, description, scale, replica, words, n, m, maximum)
        (data_folder / f"{identifier}.md").write_text(text_card)
        if scale == TRAIN_SCALE:
            train_link(graph, train / f"{identifier}.edge")
            (train / f"{identifier}.md").write_text(text_card)
        entry = {"family": family, "scale": scale, "replica": replica, "recipe": words, "n": n,
                 "m": m, "bytes": len(data), "sha256": digest, "train": scale == TRAIN_SCALE}
        if args.record or not known:
            recorded[identifier] = {**known, **entry}
            if known.get("sha256") not in (None, digest):
                recorded[identifier].pop("maximum_matching", None)
            changed = True
        elif known.get("sha256") != digest:
            wrong.append(identifier)
        print(f"{identifier}: n={n} m={m} {len(data) / 1e6:.1f} MB in {time.time() - started:.0f} s"
              + (" (DIFFERS from MANIFEST.json)" if identifier in wrong else ""), flush=True)
        del data
    for folder in (data_folder, train):
        # The problem statement, beside the instances of either folder.
        shutil.copyfile(HERE / "README-instances.md", folder / "README.md")
    if changed or args.record:
        manifest["train_scale"] = TRAIN_SCALE
        MANIFEST.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    if wrong:
        sys.exit(f"{len(wrong)} instances differ from MANIFEST.json: {', '.join(wrong)}")


if __name__ == "__main__":
    main()
