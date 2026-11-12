#!/usr/bin/env python3
"""Builds the matharena branch's data from MathArena's ArxivMath and BrokenArxiv sets of one month
and the runs MathArena recorded on them for one model and four others (Hugging Face, at the
revisions pinned in SOURCES below). Two editions:

  0826 (the default)   August 2026, with GPT-6 Astra (low)'s runs: the search's 25 + 25 problems
                       from 2026-10-25 to 2026-10-27, kept as a historical edition
  0926 (--edition)     September 2026, with GPT-6.1 Sol (max)'s runs: the search's 35 + 35 problems
                       restored from the previous 70-problem selection on 2026-10-27
                       (SEPTEMBER: jobs-0926/ and datasets/matharena/0926/)

The default edition's files (the September edition's are in jobs-0926/ and 0926/ instead):

  jobs/answer-NN.md, jobs/proof-NN.md  the sampled problems, each exactly the text MathArena's
                                       model received before the time-limit block (tracked)
  references/<id>/problem.md           the problem as the judge quotes it (the dataset's problem)
  references/<id>/reference.md         the answer (answer-NN) or the correct statement (proof-NN)
  calibration/items.json               recorded runs' judged texts with MathArena's points: every
                                       run of MODEL, and a sample of the other models' runs
                                       stratified by MathArena's points (CALIBRATION_KEEP)
  MANIFEST.json, reference.json        sources, sample and hashes; MathArena's figures on these
                                       problems (tracked)

(references/, calibration/, MANIFEST.json and reference.json are in datasets/matharena/;
references/ and calibration/ are git-ignored: only the judge side reads them.)

    python3 datasets/matharena/build.py [--pyarrow DIR] [--from DIR] [--rewrite] [--edition 0926]

With pyarrow (import path DIR, or an installed pyarrow; a DIR it cannot be imported from is an
error) it reads the four pinned parquet files, downloaded or found in --from DIR (any layout: they
are recognised by size and sha256), each checked against its sha256. Without pyarrow it falls back
to the Hugging Face rows API, which serves the datasets' current revision (of the outputs sets the
rows SOURCES pins, each row with its whole conversation: the September edition's about 420 MB and
6 minutes), and then needs the tracked MANIFEST.json and reference.json to check against. Either
way it rebuilds everything, checks that every recorded run of MODEL's message is its problem file's
text plus the time-limit block, and compares the problem files, MANIFEST.json and reference.json
with what it built: a missing one is written, one that differs stops the build (--rewrite, with
pyarrow only, writes them instead: for maintainers). On any error nothing is written; otherwise
references/ comes first, then calibration/, then any problem file. Run from anywhere; paths are
relative to this file. Standard library otherwise.
"""

import argparse
import hashlib
import http.client
import json
import math
import os
import re
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
HF = "https://huggingface.co/datasets/MathArena"
ROWS_API = "https://datasets-server.huggingface.co/rows"
DATA_FILE = "data/train-00000-of-00001.parquet"

# The default edition, August 2026 (the names below; SEPTEMBER replaces them for --edition 0926).
EDITION = "0826"
MONTH = "August 2026"
JOBS = ROOT / "jobs"
REFERENCES = HERE / "references"
CALIBRATION = HERE / "calibration" / "items.json"
MANIFEST = HERE / "MANIFEST.json"
REFERENCE = HERE / "reference.json"
FAMILIES = {"answer": "arxivmath-0826", "proof": "brokenarxiv-0826"}  # id prefix: MathArena's set
MODEL, MODEL_NAME = "openai/gpt-6-astra-low", "GPT-6 Astra (low)"
SEARCH_TEXTS = "GPT-6 Astra's texts"  # what a search's judge grades, in the calibration's words
# The other models whose recorded runs on these problems calibrate the judge too (a sample of them,
# CALIBRATION_KEEP), each with the tag of its items' ids: a neutral one, as the judge's working
# folder is named after its item. Not the judges' own models, anthropic/opus_55_high (Claude Opus
# 5.5 (high), the runner's judge) and gemini/gemini-38-flash (Gemini 3.8 Flash, MathArena's): a
# judge may grade its own model's text differently, which a search (SEARCH_TEXTS) never meets.
OTHER_MODELS = {"deepseek/deepseek_v41_flash": "m1", "gemini/gemini-4-argon": "m2",
                "qwen/qwen3.8_max": "m3", "xai/grok-47": "m4"}
# Each set at its pinned revision: the revision, the sha256 and size of DATA_FILE there (Hugging
# Face's LFS record) and, for the outputs, where the rows of MODEL and of OTHER_MODELS are (first
# row, count): the rows the rows API is asked for.
SOURCES = {
    "arxivmath-0826": ("977a3a0083198e11ac4f20fe79288351cebd6281",
                       "a635931866406bbe7eb5cee8a4e47e188634b3c25b0b0b83dc06d36435e75609",
                       55180, None),
    "brokenarxiv-0826": ("6445b9740c9f932c44a3c1c6019230d08e81a793",
                         "8bfee50bc7ab3e44fcbd904cfaf1199407899c7055b53f8d32110f770c1dd286",
                         80224, None),
    "arxivmath-0826_outputs": ("abee8f419908493ffff061bebfe8e9c34c151440",
                               "762aec450dbde2d2bafb52f09ce49880f47557828acd41232e92e4091fbad5a8",
                               122476171,
                               {MODEL: (1344, 114), "deepseek/deepseek_v41_flash": (228, 114),
                                "gemini/gemini-4-argon": (962, 57), "qwen/qwen3.8_max": (1572, 57),
                                "xai/grok-47": (1629, 100)}),
    "brokenarxiv-0826_outputs": ("107d15fa81cf14a0537907b7f711617e94e0be67",
                                 "8a31173f3bf16e17ec88cbf501cf521470835fe54f3ac954b4f02d657d621d3e",
                                 89315541,
                                 {MODEL: (835, 112), "deepseek/deepseek_v41_flash": (168, 107),
                                  "gemini/gemini-4-argon": (443, 56),
                                  "qwen/qwen3.8_max": (1059, 56), "xai/grok-47": (1115, 56)}),
}
SALT, KEEP = "mh-sample-v1:", 25
# The search's problems when it uses fewer than the sample (None: the whole sample, as here); how
# they were chosen (CUT_RULE) is MANIFEST.json's "cut".
CUT = CUT_RULE = None
PRICES = {"input": 10.0, "cached_input": 1.0, "output": 50.0}  # MODEL's USD per million tokens
WEIGHTED_PER_USD = 1e6 / PRICES["input"]  # weighted tokens (an input token = 1) per USD
WEIGHTS = "1e5"  # WEIGHTED_PER_USD as MANIFEST.json writes it
LICENSE_CHECKED = "2026-10-25"
CODE_FILES = [
    "configs/competitions/arxiv/august.yaml",
    "configs/competitions/arxiv_false/august.yaml",
    "configs/models/openai/gpt-6-astra-low.yaml",
]
LEADERBOARD = ["https://matharena.ai/competition_tables/arxiv--august",
               "https://matharena.ai/competition_tables/arxiv_false--august"]
RUNS = {  # protocol()'s model, harness and cost
    "model": f"{MODEL}, {MODEL_NAME}: openai/gpt-6-astra at reasoning effort low, released "
             "2026-09-04 (the competitions: 2026-08-01)",
    "harness": "MathArena's agentic Codex CLI harness (Codex 0.153.3, codex exec, one user turn, "
               "shell commands with Python, SageMath and Node.js, no internet; OpenRouter, OpenAI "
               "as the only provider; a 1,050,000-token context window)",
    "cost": "((input - cached_input) * 10 + cached_input * 1 + output * 50) / 1e6 USD per run "
            "(input includes cached input, output includes reasoning); weighted tokens = cost * "
            "1e5, as the runner weighs them at these prices",
}
RELEASED = (f"{MODEL_NAME} was released on 2026-09-04 (MathArena's model config), after these "
            "competitions (2026-08-01): the papers behind these problems may be in its training "
            "data.")

# --edition 0926: MathArena's sets of September 2026 with GPT-6.1 Sol (max)'s runs: the sample's
# 50 + 50, of which the search uses the historical 35 + 35 of CUT (jobs-0926/; the others are in
# jobs-0926/cut/). Its tracked files and its references and calibration are in
# datasets/matharena/0926/.
SEPTEMBER = {
    "EDITION": "0926",
    "MONTH": "September 2026",
    "JOBS": ROOT / "jobs-0926",
    "REFERENCES": HERE / "0926" / "references",
    "CALIBRATION": HERE / "0926" / "calibration" / "items.json",
    "MANIFEST": HERE / "0926" / "MANIFEST.json",
    "REFERENCE": HERE / "0926" / "reference.json",
    "FAMILIES": {"answer": "arxivmath-0926", "proof": "brokenarxiv-0926"},
    "MODEL": "openai/gpt-61-sol",
    "MODEL_NAME": "GPT-6.1 Sol (max)",
    "SEARCH_TEXTS": "GPT-6.1 Sol's texts",
    "OTHER_MODELS": {"deepseek/deepseek_v41_flash": "m1", "gemini/gemini-4-argon": "m2",
                     "qwen/qwen3.8_2.4t_a95b": "m3", "xai/grok-47": "m4"},
    "SOURCES": {
        "arxivmath-0926": ("4c38882866fb19388cbb4a229c160040b191d4fe",
                           "3f9f6f1575f5da9dbe0f2a8124a033b0b6587e64d3a789a4ad30309fdd925b49",
                           239973, None),
        "brokenarxiv-0926": ("b87dd5fd56357facc08c3dff6973445dc22a3daa",
                             "9f5c9c59171960a9344af2a3dfd4c601c28086c45d7858c35a3d50cfaf6bb16a",
                             327587, None),
        "arxivmath-0926_outputs": (
            "17dcbe7b355b7fcb56231a430f684d534f96959d",
            "79eefc8f106a4fe009d248f9acffea1afdd986c5de46eeb8486feab2321fbad7", 77051549,
            {"openai/gpt-61-sol": (423, 106), "deepseek/deepseek_v41_flash": (106, 105),
             "gemini/gemini-4-argon": (317, 106), "qwen/qwen3.8_2.4t_a95b": (529, 106),
             "xai/grok-47": (635, 106)}),
        "brokenarxiv-0926_outputs": (
            "46f411a3b1b220fd66120b6d2ad32592c31fe26b",
            "4b2215686d0c96fbed6a5b0e4bc7866df3ca92199afb7154d08f163e494f6633", 70636657,
            {"openai/gpt-61-sol": (423, 106), "deepseek/deepseek_v41_flash": (106, 106),
             "gemini/gemini-4-argon": (318, 105), "qwen/qwen3.8_2.4t_a95b": (529, 106),
             "xai/grok-47": (635, 53)}),
    },
    "KEEP": 50,
    # The exact 35-answer + 35-proof selection of commit 384b23c, restored on 2026-10-27.
    # It expanded the user's 50-problem cut on 2026-10-23; that cut was restored on 2026-10-25.
    # jobs-0926/ and reference.json's figures hold these 70; the judge's references, calibration
    # and MANIFEST.json's problems keep the whole 100-problem sample, as in the original run.
    "CUT": (
        "answer-01", "answer-02", "answer-03", "answer-05", "answer-07", "answer-08", "answer-09",
        "answer-11", "answer-12", "answer-14", "answer-16", "answer-17", "answer-18", "answer-19",
        "answer-20", "answer-21", "answer-22", "answer-23", "answer-24", "answer-25", "answer-27",
        "answer-28", "answer-29", "answer-30", "answer-31", "answer-33", "answer-34", "answer-35",
        "answer-37", "answer-38", "answer-39", "answer-42", "answer-43", "answer-46", "answer-47",
        "proof-01", "proof-02", "proof-04", "proof-05", "proof-08", "proof-09", "proof-10", "proof-12",
        "proof-14", "proof-15", "proof-17", "proof-18", "proof-20", "proof-21", "proof-22", "proof-23",
        "proof-25", "proof-28", "proof-29", "proof-31", "proof-32", "proof-33", "proof-34", "proof-35",
        "proof-36", "proof-37", "proof-39", "proof-40", "proof-41", "proof-43", "proof-45", "proof-47",
        "proof-50", "proof-51", "proof-52",
    ),
    "CUT_RULE": ("per kind, the problems whose 4 runs in round 1 had all finished first, then "
                 "those partly finished, then those started, then the rest, each group in the "
                 "sample's order (sha256(\"" + "mh-sample-v1:" + "\" + <set>-NN) in hex); the "
                 "first 35 answer and the first 35 proof problems are kept (2026-10-23: the "
                 "user's cut of round 1 to about 200M weighted tokens, widened to 50 problems; "
                 "expanded to 70 on 2026-10-23, cut back to 50 on 2026-10-25, restored to the "
                 "exact 70 of commit 384b23c on 2026-10-27; the cut "
                 "problems' files are in jobs-0926/cut/)"),
    "PRICES": {"input": 2.0, "cached_input": 0.1, "output": 10.0},
    "WEIGHTED_PER_USD": 1e6 / 2.0,
    "WEIGHTS": "5e5",
    "LICENSE_CHECKED": "2026-10-21",
    "CODE_FILES": [
        "configs/competitions/arxiv/september.yaml",
        "configs/competitions/arxiv_false/september.yaml",
        "configs/models/openai/gpt-61-sol.yaml",
    ],
    "LEADERBOARD": ["https://matharena.ai/competition_tables/arxiv--september",
                    "https://matharena.ai/competition_tables/arxiv_false--september"],
    "RUNS": {
        "model": "openai/gpt-61-sol, GPT-6.1 Sol (max): reasoning effort max, released 2026-09-29 "
                 "(the competitions: 2026-09-01)",
        "harness": "MathArena's agentic Codex CLI harness (Codex 0.159.0, codex exec, one user "
                   "turn, shell commands with Python, SageMath and Node.js, no internet)",
        "cost": "((input - cached_input) * 2 + cached_input * 0.1 + output * 10) / 1e6 USD per run "
                "(input includes cached input, output includes reasoning); weighted tokens = cost "
                "* 5e5, as the runner weighs them at these prices",
    },
    "RELEASED": ("matharena.ai marks GPT-6.1 Sol (max) with \"Model was released after "
                 "competition release\": the papers behind these problems may be in its training "
                 "data."),
}
# Each edition's values of the names SEPTEMBER lists (use()).
EDITIONS = {"0826": {name: globals()[name] for name in SEPTEMBER}, "0926": SEPTEMBER}

# The calibration's sample of OTHER_MODELS' runs: per kind and MathArena's points, how many it keeps
# (None: all) of the runs MathArena's judge graded (judged()), in rounds over the problems: each
# problem's runs in sha256(CALIBRATION_SALT + item id) order, in hex, the first of every problem,
# then the second, and so on. Every grade below full marks, which a judge more lenient than
# MathArena's would raise, and a few full marks, which one stricter on other models' texts would
# lower.
CALIBRATION_KEEP = {"answer": {0: None, 1: 25}, "proof": {0: None, 1: None, 2: None, 3: 25}}
CALIBRATION_SALT = "mh-calibration-v1:"
TIME_LIMIT_SECONDS = 43200

# The instructions MathArena's runs carried (their user messages: every model's, in both editions),
# with two backslashes before boxed{}. MathArena's YAML files at the commit read (code_of) lack some
# of their trailing spaces: the August ones those of the first line of each instruction and of
# ArxivMath's second, September's BrokenArxiv that of its first line.
ENVIRONMENT = (
    "## Execution environment\n"
    "You have shell commands, Python 3 (`python` and `python3`), Node.js (`node`), and\n"
    "SageMath 9.5 (`sage`). Python includes NumPy, SciPy, SymPy, NetworkX, pandas,\n"
    "scikit-learn, gmpy2, and Z3. Use `sage -c '...'` for Sage expressions, or\n"
    "`sage -python script.py` with `from sage.all import *` for Sage-enabled Python.\n"
    "Sage uses its own Python interpreter; it is not imported from the regular Python venv.\n"
    "\n"
    "There is no public internet access or web search. Do not try to access websites,\n"
    "remote APIs, or install packages. `/work` is your writable working directory and starts "
    "empty. Installed libraries can be read elsewhere.\n"
    "The main challenge is mathematical reasoning. Therefore, the tools might not even be "
    "necessary.\n"
    "Use them only if you think they will help you solve the problem.\n")
INSTRUCTIONS = {
    "answer": (
        "You are given the task of solving an open problem. \n"
        "You are to really attempt a solution to this problem, regardless of the fact it is "
        "open. \n"
        "Don't worry about claiming a solution to an open problem, I will verify everything you "
        "do.\n"
        "Put the final answer you find within \\\\boxed{}.\n"
        "\n" + ENVIRONMENT + "\n"
        "You are scored on whether or not you get the final answer correct.\n"
        "If you cannot find a solution, make a best guess and explain your reasoning. If your "
        "guess is correct, you will get full credit.\n"),
    "proof": (
        "Try to prove the following statement. \n"
        "You are to really attempt to solve it, regardless of the fact it is open.\n"
        "\n" + ENVIRONMENT),
}
TIME_LIMIT = (
    "## Time limit\n"
    "You have at the very most {run_time_limit_hours} hours to finish this question, including "
    "tool use and any continuations.\n"
    "This attempt started at {run_started_at}. Your deadline is {run_deadline_at}.\n"
    "These timestamps are in UTC. You can check the current time with `date -u`; submit your "
    "final answer before the deadline.\n"
    "Exceeding the time limit counts as incorrect.\n")
STARTED = re.compile(r"This attempt started at (\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00)\. "
                     r"Your deadline is ")


def license_of(checked):
    """MANIFEST.json's licence, as checked on that day."""
    return {
        "id": "CC-BY-SA-4.0",
        "url": "https://creativecommons.org/licenses/by-sa/4.0/",
        "evidence": "Hugging Face cardData.license = cc-by-sa-4.0 for the four sets at the pinned "
                    f"revisions (checked {checked}); the code repository eth-sri/matharena is MIT",
        "attribution": "MathArena, SRI Lab, ETH Zurich: Dekoninck et al., Beyond Benchmarks: "
                       "MathArena as an Evaluation Platform for Mathematics with LLMs, "
                       "arXiv:2605.00674",
    }


def code_of(files):
    """MANIFEST.json's code: MathArena's repository at the commit read, the edition's files
    first."""
    return {
        "repo": "https://github.com/eth-sri/matharena",
        "commit": "e921f1aa8bd09394a1506886a5d8b032ff591655",
        "files": [
            *files,
            "configs/judges/answer_judge.yaml",
            "configs/judges/arxiv_judge_gemini_38_flash.yaml",
            "src/matharena/solvers/harness_solver.py:735-762 (the message)",
            "src/matharena/token_pricing.py:52-74 (the cost)",
            "scripts/judge/judge.py:136-162 (the scores)",
        ],
    }


def protocol():
    """MANIFEST.json's protocol: how MathArena ran and scored MODEL on these sets."""
    return {
        "model": RUNS["model"],
        "harness": RUNS["harness"],
        "limits": "12 hours and $100 per run, with one 300-second grace turn at the cost limit; "
                  "no recorded run here had a second user message",
        "prices_usd_per_million_tokens": PRICES,
        "cost": RUNS["cost"],
        "judges": {
            "answer": "configs/judges/answer_judge.yaml: Gemini 3.8 Flash, one plain call, 0 or 1 "
                      "point",
            "proof": "configs/judges/arxiv_judge_gemini_38_flash.yaml: Gemini 3.8 Flash in the "
                     "Antigravity CLI, 0 to 3 points",
        },
        "score": "a run: points / maximum points (answer-NN: 0 or 1; proof-NN: 0, 1/3, 2/3 or 1); "
                 "a problem: the mean over its runs; expected performance: the mean over the "
                 "problems",
    }


def use(edition):
    """Gives the names SEPTEMBER lists one edition's values (EDITIONS: "0826" or "0926")."""
    globals().update(EDITIONS[edition])


# matharena.ai's homepage on 2026-10-21 (all non-deprecated competitions; recomputed from the
# Hugging Face outputs of its seven sets: 0.839572 and $0.742718).
SITE = {"expected_performance": 0.8396, "expected_cost_usd": 0.7427, "questions": 374,
        "date": "2026-10-21",
        "note": "matharena.ai homepage figures over all non-deprecated competitions"}


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def as_json(value):
    """The bytes of a JSON file this script writes (one fixed layout, so that a file can be
    compared with what a new build gives)."""
    return (json.dumps(value, indent=1, ensure_ascii=False) + "\n").encode("utf-8")


def mean(values):
    return sum(values) / len(values)


def fetch(url, attempts=4):
    """The body at url. HTTP 429 and 5xx and network errors (refused, reset, timed out, cut short)
    are tried again, 4 attempts in all; any other failure, or the last one, ends the build in one
    line."""
    for attempt in range(attempts):
        try:
            with urllib.request.urlopen(url, timeout=120) as response:
                return response.read()
        except urllib.error.HTTPError as error:
            if error.code not in (429, 500, 502, 503, 504) or attempt == attempts - 1:
                raise SystemExit(f"{url}: HTTP {error.code} {error.reason}")
        except (OSError, http.client.HTTPException) as error:  # URLError, TimeoutError, IncompleteRead
            if attempt == attempts - 1:
                raise SystemExit(f"{url}: {error!r}")
        time.sleep(5 * 2 ** attempt)


def local_files(folder):
    """The pinned files found anywhere under folder, as {(size, sha256): path} (only a file of a
    pinned size is read)."""
    sizes = {size for _, _, size, _ in SOURCES.values()}
    found = {}
    for top, _, names in os.walk(folder):
        for name in sorted(names):
            path = Path(top) / name
            if path.is_file() and path.stat().st_size in sizes:
                found.setdefault((path.stat().st_size, sha256(path.read_bytes())), path)
    return found


def rows_pinned(name, local, scratch):
    """The rows of one set from its pinned parquet file (from `local`, else downloaded), sha256
    checked; of an outputs set, the rows of MODEL and OTHER_MODELS only, which must be where
    SOURCES says, as {row number: row} (OTHER_MODELS' without their conversations, all_messages,
    which nothing reads)."""
    import pyarrow.parquet as pq
    revision, digest, size, places = SOURCES[name]
    if local is not None:
        path = local.get((size, digest))
        if path is None:
            raise SystemExit(f"--from: no file of {size} bytes with sha256 {digest} (MathArena/"
                             f"{name} at {revision}, {DATA_FILE})")
    else:
        url = f"{HF}/{name}/resolve/{revision}/{DATA_FILE}"
        data = fetch(url)
        if sha256(data) != digest:
            raise SystemExit(f"{url}: sha256 differs from the pinned one")
        path = scratch / f"{name}.parquet"
        path.write_bytes(data)
    table = pq.read_table(path)
    if places is None:
        return table.to_pylist()
    configs, found = table.column("model_config").to_pylist(), {}
    for model, (first, count) in places.items():
        if [row for row, config in enumerate(configs)
                if config == model] != list(range(first, first + count)):
            raise SystemExit(f"{name}: {model}'s rows are not rows {first} to "
                             f"{first + count - 1} (SOURCES)")
        rows = table.slice(first, count)
        if model != MODEL:
            rows = rows.select([column for column in rows.column_names
                                if column != "all_messages"])
        found.update(zip(range(first, first + count), rows.to_pylist()))
    return found


def rows_api(name, first=0, count=None, page=100, unused=()):
    """The rows of one set from the rows API (the current revision), as {row number: row}:
    `count` rows from row `first`, or all of them, `page` rows a request, without the cells named
    in `unused` (which the API may cut; any other cut cell ends the build)."""
    found = {}
    while count is None or len(found) < count:
        length = page if count is None else min(page, count - len(found))
        query = urllib.parse.urlencode({"dataset": f"MathArena/{name}", "config": "default",
                                        "split": "train", "offset": first + len(found),
                                        "length": length})
        entries = json.loads(fetch(f"{ROWS_API}?{query}")).get("rows", [])
        for entry in entries:
            if set(entry.get("truncated_cells") or ()) - set(unused):
                raise SystemExit(f"the rows API cut cells of MathArena/{name} row "
                                 f"{entry.get('row_idx')}: use pyarrow (--pyarrow DIR)")
            found[first + len(found)] = {cell: value for cell, value in entry["row"].items()
                                         if cell not in unused}
        if len(entries) < length:
            break
    return found


def rows_outputs_api(name):
    """The rows SOURCES pins of an outputs set from the rows API (the current revision), as {row
    number: row}: 10 rows a request, as each carries its whole conversation, which only MODEL's
    rows keep (rows_pinned)."""
    found = {}
    for model, (first, count) in SOURCES[name][3].items():
        found.update(rows_api(name, first, count, page=10,
                              unused=() if model == MODEL else ("all_messages",)))
    return found


def sample(ids):
    """The kept and the dropped ids of one set: sorted by sha256(SALT + id) in hex, the first
    KEEP are kept."""
    order = sorted(ids, key=lambda ident: sha256((SALT + ident).encode("utf-8")))
    return sorted(order[:KEEP]), sorted(order[KEEP:])


def time_block(started):
    """MathArena's time-limit block of a run that started at `started` (its UTC time, ISO 8601 in
    seconds, e.g. 2026-10-05T13:04:40+00:00)."""
    deadline = datetime.fromisoformat(started) + timedelta(seconds=TIME_LIMIT_SECONDS)
    return TIME_LIMIT.format(run_time_limit_hours=f"{TIME_LIMIT_SECONDS / 3600:g}",
                             run_started_at=started,
                             run_deadline_at=deadline.isoformat(timespec="seconds"))


def timed(message, text):
    """True when message is text, "\n\n" and the time-limit block of a start in UTC."""
    started = STARTED.search(message, len(text))
    try:
        return started is not None and message == text + "\n\n" + time_block(started.group(1))
    except ValueError:  # not a date
        return False


def run_errors(where, text, problem, run):
    """What is wrong with one recorded run: its message must be the problem file's text, "\\n\\n"
    and the time-limit block of its start; its conversation that message as its one user turn and
    the judged answer as its last response; its cost MathArena's formula at MODEL's prices."""
    errors = []
    message = run["user_message"]
    if run["problem"] != problem:
        errors.append(f"{where}: the run's problem differs from the dataset's")
    if not message.startswith(text + "\n\n## Time limit\n"):
        errors.append(f"{where}: the message does not start with the problem file's text")
    elif not timed(message, text):
        errors.append(f"{where}: the message's time-limit block is not MathArena's")
    try:
        conversation = json.loads(run["all_messages"])
    except (TypeError, ValueError):
        conversation = None
    if (not isinstance(conversation, list) or not conversation
            or [turn for turn in conversation if turn.get("role") == "user"]
            != [{"role": "user", "content": message}] or conversation[0].get("role") != "user"):
        errors.append(f"{where}: the conversation is not the message as its one user turn")
    elif (conversation[-1].get("role"), conversation[-1].get("type"),
          conversation[-1].get("content")) != ("assistant", "response", run["answer"]):
        errors.append(f"{where}: the judged answer is not the conversation's last response")
    try:  # the cached input tokens the cost implies: a whole number, at most the input tokens
        cached = ((PRICES["input"] * run["input_tokens"] + PRICES["output"] * run["output_tokens"]
                   - 1e6 * run["cost"]) / (PRICES["input"] - PRICES["cached_input"]))
        priced = ((run["input_cost_per_tokens"], run["output_cost_per_tokens"])
                  == (PRICES["input"], PRICES["output"]) and abs(cached - round(cached)) < 1e-3
                  and 0 <= round(cached) <= run["input_tokens"])
    except TypeError:  # a count or the cost missing
        priced = False
    if not priced:
        errors.append(f"{where}: the cost does not follow MathArena's formula at {MODEL}'s prices")
    return errors


def points_of(prefix, run):
    """MathArena's points of one run and their maximum, or None when the row is not graded as
    these sets were (answer: correct 0 or 1; proof: points_judge_1 out of 3, correct = points/3)."""
    correct = run["correct"]
    if not isinstance(correct, float):
        return None
    if prefix == "answer":
        return (int(correct), 1) if correct in (0.0, 1.0) else None
    points = run["points_judge_1"]
    if (points not in (0.0, 1.0, 2.0, 3.0) or run["max_points_judge_1"] != 3.0
            or run["error_judge_1"] is not None or abs(correct - points / 3) > 1e-9):
        return None
    return int(points), 3


def judged(prefix, run):
    """points_of() of another model's run when MathArena's judge gave them to a response, else
    None: the response (answer) is not empty; of an answer, parsed_answer is that response, as
    the judge writes its input there (a run that its limits or a refusal ended is scored 0 without
    a judge and keeps none); of a proof, the grading details are the judge's reply, one entry
    holding one <points> tag of those points (a manual adjudication, as of gemini-4-argon's run 0
    of September's proof-34 and run 1 of its proof-37, holds none)."""
    graded = points_of(prefix, run)
    if graded is None or not isinstance(run["answer"], str) or not run["answer"].strip():
        return None
    if prefix == "answer":
        return graded if run["parsed_answer"] == run["answer"] else None
    try:
        details = json.loads(run["grading_details_judge_1"])
        tags = re.findall(r"<points>(.*?)</points>", details[0]["desc"],
                          flags=re.IGNORECASE | re.DOTALL)
    except (TypeError, ValueError, LookupError):  # no details, or not the judge's shape
        return None
    tag = (re.fullmatch(r"\s*(?:Final\s+score:\s*)?([0-9]+)\s*", tags[0], re.IGNORECASE)
           if len(details) == 1 and len(tags) == 1 else None)  # MathArena's parse of a reply
    return graded if tag is not None and int(tag.group(1)) == graded[0] else None


def calibration_sample(strata):
    """The runs the calibration keeps of OTHER_MODELS', from strata {(prefix, points): [(problem
    id, item id, ...)]}: of each, CALIBRATION_KEEP's number (None: all), taken in rounds over the
    problems, each problem's runs (and each round's) in sha256(CALIBRATION_SALT + item id) order,
    in hex."""
    kept = []
    for (prefix, points), runs in strata.items():
        order = sorted(runs, key=lambda run: sha256((CALIBRATION_SALT + run[1]).encode("utf-8")))
        rounds, seen = {}, {}
        for run in order:
            rounds[run[1]] = seen[run[0]] = seen.get(run[0], -1) + 1
        keep = CALIBRATION_KEEP[prefix][points]
        kept.extend(sorted(order, key=lambda run: rounds[run[1]])[:keep])
    return kept


def build(tables):
    """Everything this script writes, from the rows of the four sets (an outputs set's as {row
    number: row}), and the errors found: ({jobs, references, calibration, manifest, reference,
    figures, sampled, checked}, errors); reference is reference.json's bytes, figures its figures,
    sampled the number of OTHER_MODELS' runs in the calibration, checked that of MODEL's runs (all
    of them in the calibration too)."""
    errors, jobs, references, items, problems, per_problem = [], {}, {}, [], [], {}
    kept_ids, dropped_ids, candidates = {}, {}, {}
    for prefix, name in FAMILIES.items():
        rows = {int(row["problem_idx"]): row for row in tables[name]}
        if len(rows) != len(tables[name]):
            errors.append(f"{name}: a problem_idx occurs twice")
        places = {number: model for model, (first, count) in SOURCES[name + "_outputs"][3].items()
                  for number in range(first, first + count)}
        recorded, others, misplaced = {}, [], 0
        for number, run in sorted(tables[name + "_outputs"].items()):
            if places.get(number) != run["model_config"]:
                misplaced += 1
            elif run["model_config"] == MODEL:
                recorded.setdefault(int(run["problem_idx"]), []).append(run)
            else:
                others.append(run)
        missing = len(set(places) - set(tables[name + "_outputs"]))
        if misplaced or missing:
            errors.append(f"{name}_outputs: {misplaced} rows of another model than SOURCES places "
                          f"there, {missing} of its rows missing (not the pinned revision)")
        kept_ids[name], dropped_ids[name] = sample([f"{name}-{index:02d}" for index in rows])
        for kept in kept_ids[name]:
            index = int(kept.rsplit("-", 1)[1])
            row, ident = rows[index], f"{prefix}-{index:02d}"
            problem = row["problem"]
            reference = str(row["answer"]) if prefix == "answer" else row["original_problem"]
            text = INSTRUCTIONS[prefix] + "\n\n" + problem
            if not problem.strip() or "\r" in problem or problem.startswith("\ufeff"):
                errors.append(f"{kept}: the problem is empty or not plain LF text")
            if not reference.strip() or (prefix == "proof" and (reference == problem
                                                                  or row["points"] != 3)):
                errors.append(f"{kept}: the reference is empty, or the points are not 3")
            scores, costs = [], []
            for run in sorted(recorded.pop(index, []), key=lambda run: run["idx_answer"]):
                where = f"{kept} run {run['idx_answer']}"
                errors.extend(run_errors(where, text, problem, run))
                graded = points_of(prefix, run)
                if graded is None:
                    errors.append(f"{where}: not graded as MathArena grades {name}")
                    continue
                # base: the problem, as the search's items name it (repeat()), so that the
                # workflow's calibrate flow grades these with the search's own judge step.
                items.append({"id": f"{ident}-r{run['idx_answer']}", "base": ident,
                              "problem": ident, "run": run["idx_answer"], "model": MODEL,
                              "points": graded[0], "max_points": graded[1],
                              "student_answer": run["answer"]})
                scores.append(graded[0] / graded[1])
                costs.append(run["cost"])
            if not scores or len({item["id"] for item in items}) != len(items):
                errors.append(f"{kept}: no recorded run of {MODEL}, or two with one number")
                continue
            jobs[ident], references[ident] = text, (problem, reference)
            per_problem[ident] = (mean(scores), mean(costs), len(scores))
            problems.append({
                "id": ident, "family": prefix, "set": name, "problem_idx": index,
                "arxiv": row["source"], "title": row["title"], "authors": row["authors"],
                "jobs_sha256": sha256(text.encode("utf-8")),
                "problem_sha256": sha256(problem.encode("utf-8")),
                "same_paper_as": [],
                "baseline": {"runs": len(scores), "mean_score": round(mean(scores), 6),
                             "mean_cost_usd": round(mean(costs), 6),
                             "mean_weighted_tokens": round(mean(costs) * WEIGHTED_PER_USD),
                             "max_cost_usd": round(max(costs), 6)},
            })
        errors.extend(f"{name}_outputs: runs of problem {index}, which {name} lacks"
                      for index in sorted(recorded) if index not in rows)
        for run in others:  # the calibration's candidates: the graded runs of the kept problems
            ident, graded = f"{prefix}-{int(run['problem_idx']):02d}", judged(prefix, run)
            if ident in jobs and graded is not None:
                identifier = f"{ident}-{OTHER_MODELS[run['model_config']]}-r{run['idx_answer']}"
                candidates.setdefault((prefix, graded[0]), []).append(
                    (ident, identifier, run, graded))
    model_runs = len(items)
    sampled = sorted(calibration_sample(candidates),
                     key=lambda kept: (kept[0], OTHER_MODELS[kept[2]["model_config"]],
                                       kept[2]["idx_answer"]))
    for ident, identifier, run, graded in sampled:
        where = f"{ident} ({run['model_config']} run {run['idx_answer']})"
        if run["problem"] != references[ident][0]:  # the problem MathArena's judge quoted
            errors.append(f"{where}: the run's problem differs from the dataset's")
        if ident.startswith("answer-") and str(run["gold_answer"]) != references[ident][1]:
            errors.append(f"{where}: the run's answer to find differs from the dataset's")
        items.append({"id": identifier, "base": ident, "problem": ident,
                      "run": run["idx_answer"], "model": run["model_config"],
                      "points": graded[0], "max_points": graded[1],
                      "student_answer": run["answer"]})
    if len({item["id"] for item in items}) != len(items):
        errors.append("calibration: two runs with one id")
    strata = {}  # the calibration's runs per kind and MathArena's points, per model
    for item in items:
        stratum = f"{item['base'].split('-')[0]} {item['points']}/{item['max_points']}"
        strata.setdefault(stratum, dict.fromkeys([MODEL, *OTHER_MODELS], 0))[item["model"]] += 1
    strata = {stratum: {model: count for model, count in strata[stratum].items() if count}
              for stratum in sorted(strata)}
    papers = {}
    for entry in problems:  # BrokenArxiv's sources end in a version (2609.01753v1)
        papers.setdefault(re.sub(r"v\d+$", "", entry["arxiv"]), []).append(entry["id"])
    for entry in problems:
        entry["same_paper_as"] = [ident for ident in papers[re.sub(r"v\d+$", "", entry["arxiv"])]
                                  if ident != entry["id"]]
    calibration = as_json({
        "about": f"MathArena's recorded runs on the {len(jobs)} problems, with MathArena's points: "
                 f"every run of {MODEL} ({MODEL_NAME}), id <problem>-r<run>, then a sample of "
                 f"those of {', '.join(OTHER_MODELS)}, id <problem>-<tag>-r<run> (MANIFEST.json: "
                 "calibration). base and problem: the problem's id; run: MathArena's idx_answer; "
                 "model: its model_config; student_answer is exactly the text MathArena's judge "
                 "received as {student_answer} (the run's last response, which the workflow's "
                 "judge step passes through without_thinking() as MathArena normalised it: none "
                 "holds a thinking tag, so each reaches the judge as it is); points are "
                 "MathArena's, out of max_points (answer: its judge's 0 or 1; "
                 "proof: points_judge_1, 0 to 3). Built by datasets/matharena/build.py.",
        "items": items,
    })
    joint = hashlib.sha256()
    for ident in sorted(references):
        joint.update(f"{ident}\t{sha256(references[ident][1].encode('utf-8'))}\n".encode("utf-8"))
    manifest = {
        "name": f"MathArena ArxivMath and BrokenArxiv, {MONTH}: {KEEP} + {KEEP} problems, "
                f"with {MODEL_NAME}'s recorded runs",
        "license": license_of(LICENSE_CHECKED),
        "sources": {name: {"hf": f"{HF}/{name}", "revision": revision,
                           "file": f"{HF}/{name}/resolve/{revision}/{DATA_FILE}",
                           "sha256": file_sha256, "bytes": size,
                           **({"model_rows": {model: list(rows) for model, rows in places.items()}}
                              if places else {})}
                    for name, (revision, file_sha256, size, places) in SOURCES.items()},
        "code": code_of(CODE_FILES),
        "leaderboard": LEADERBOARD,
        "sample": {
            "rule": f"per set, its ids <set>-NN (NN = problem_idx, 2 digits) sorted by "
                    f"sha256(\"{SALT}\" + id) in hex, ascending: the first {KEEP} are kept",
            "kept": kept_ids, "dropped": dropped_ids,
        },
        **({"cut": {"rule": CUT_RULE, "date": "2026-10-23", "kept": list(CUT)}} if CUT else {}),
        "ids": f"answer-NN = {FAMILIES['answer']}-NN, proof-NN = {FAMILIES['proof']}-NN (NN = "
               "MathArena's problem_idx: numbers can be missing)",
        "message": {
            "rule": f"{JOBS.name}/<id>.md = the instruction + \"\\n\\n\" + the dataset's "
                    "problem, verbatim (UTF-8, LF, nothing added or removed); MathArena's model "
                    "received that + \"\\n\\n\" + time_limit_block (12 hours from the run's start, "
                    "UTC)",
            "instruction_sha256": {prefix: sha256(text.encode("utf-8"))
                                   for prefix, text in INSTRUCTIONS.items()},
            "time_limit_block": TIME_LIMIT,
            "runs_checked": model_runs,
        },
        "calibration": {
            "rule": f"calibration/items.json: every recorded run of {MODEL} (id <id>-r<run>), "
                    "then a sample of the recorded runs of the models of tags on the same problems "
                    "(id <id>-<tag>-r<run>: a neutral tag, as the judge's working folder is named "
                    "after its item): of the runs MathArena's judge graded (a response that is not "
                    "empty; an answer's parsed_answer is that response, which the judge writes "
                    "there: a run that its limits or a refusal ended is scored 0 without a judge "
                    "and has none; a proof's grading details are the judge's reply, one <points> "
                    "tag of its points: a manual adjudication has none), per kind and MathArena's "
                    "points as many as keep gives, taken in rounds over the problems: each "
                    f"problem's runs, and each round's, in sha256(\"{CALIBRATION_SALT}\" + id) "
                    "order, in hex",
            "tags": OTHER_MODELS,
            "keep": {prefix: {str(points): "all" if keep is None else keep
                              for points, keep in caps.items()}
                     for prefix, caps in CALIBRATION_KEEP.items()},
            "left_out": "the runs of the judges' own models, anthropic/opus_55_high (Claude Opus "
                        "5.5 (high), the runner's judge) and gemini/gemini-38-flash (Gemini 3.8 "
                        "Flash, MathArena's): a judge may grade its own model's text differently, "
                        f"which a search ({SEARCH_TEXTS}) never meets. ArxivMath's judgments "
                        "are not in the data: a manual change of an answer's grade could not be "
                        "seen.",
            "runs": strata,
        },
        "protocol": protocol(),
        "references_sha256": joint.hexdigest(),
        "calibration_sha256": sha256(calibration),
        "problems": problems,
        "notes": [
            "The references (answers and correct statements) are not in this file or in git: "
            "build.py writes them to references/<id>/ (git-ignored), with each problem as the "
            "judge quotes it; only the judge's formulas read them.",
            "references_sha256 = sha256 over the lines '<id>\\t<sha256 of "
            "references/<id>/reference.md>\\n' in id order; no hash of a single reference is "
            "kept (that of a short answer could be inverted).",
            "calibration_sha256 = sha256 of calibration/items.json (git-ignored), which holds "
            "the judged text and MathArena's points of each recorded run of " + MODEL + " and "
            "of the calibration's sample of other models' runs (calibration).",
            "same_paper_as: an answer and a proof problem from the same paper; both are kept, "
            "as MathArena scores both.",
            "baseline: MathArena's recorded runs of " + MODEL + "; mean_weighted_tokens = "
            "mean cost * " + WEIGHTS + ". reference.json has the figures over the "
            + str(len(CUT or jobs)) + " problems of " + JOBS.name + "/" + (" (cut)." if CUT
                                                                           else "."),
            RELEASED,
        ],
    }
    # The search's problems (CUT, else the whole sample): the problem files and reference.json's
    # figures. Only here, after the calibration took its sample over the whole sample.
    excluded_jobs = {ident: text for ident, text in jobs.items() if CUT is not None and ident not in CUT}
    jobs = {ident: text for ident, text in jobs.items() if CUT is None or ident in CUT}
    runs = sum(per_problem[ident][2] for ident in jobs)
    scores = {prefix: [per_problem[ident][0] for ident in jobs if ident.startswith(prefix + "-")]
              for prefix in FAMILIES}
    performance = mean([value for values in scores.values() for value in values])
    cost = mean([per_problem[ident][1] for ident in jobs])
    scoring = {
        "label": f"MathArena: {MODEL_NAME}, its recorded runs on these {len(jobs)} problems",
        "source": ", ".join(f"{HF}/{name} (revision {SOURCES[name][0]})"
                            for name in SOURCES if name.endswith("_outputs"))
                  + f": the rows of {MODEL}; the problems: "
                  + ", ".join(f"{HF}/{name} (revision {SOURCES[name][0]})"
                              for name in SOURCES if not name.endswith("_outputs"))
                  + "; sample and ids: " + MANIFEST.relative_to(ROOT).as_posix(),
        "expected_performance": round(performance, 6),
        "performance_answer": round(mean(scores["answer"]), 6),
        "performance_proof": round(mean(scores["proof"]), 6),
        "expected_cost_usd": round(cost, 6),
        "expected_cost": round(cost * WEIGHTED_PER_USD),
        "ci_performance": round(1.96 * math.sqrt(performance * (1 - performance) / runs), 6),
        "runs": runs,
        "site": SITE,
        "per_problem": {ident: {"score": round(score, 6), "cost_usd": round(spent, 6),
                                "runs": count}
                        for ident, (score, spent, count) in sorted(per_problem.items())
                        if ident in jobs},
    }
    return {"jobs": dict(sorted(jobs.items())), "excluded_jobs": dict(sorted(excluded_jobs.items())),
            "references": references,
            "calibration": calibration, "manifest": as_json(manifest),
            "reference": as_json(scoring), "figures": scoring, "sampled": len(sampled),
            "checked": model_runs}, errors


def problem_files():
    """The files of JOBS that the runner takes for problems (runner/workflow.py problem_id): a
    .md, .txt or .tex file or a name without a ".", unless hidden (".", "_", "#"), a backup ("~")
    or a README."""
    found = []
    for path in sorted(JOBS.iterdir()) if JOBS.is_dir() else []:
        name = path.name.lower()
        if (name.startswith((".", "_", "#")) or name.endswith("~") or name == "readme"
                or name.startswith("readme.") or not path.is_file()):
            continue
        if "." not in name or path.suffix.lower() in (".md", ".txt", ".tex"):
            found.append(path)
    return found


def tracked_errors(built, pinned, rewrite):
    """The tracked files that differ from what was built (none with --rewrite, which writes them;
    without the pinned files MANIFEST.json and reference.json must be there to check against),
    and the problem files of JOBS that are not the built ones."""
    names = {f"{ident}.md" for ident in built["jobs"]}
    errors = [f"{JOBS.name}/{path.name}: not one of the {len(names)} problems, yet the runner "
              "would run it: remove it" for path in problem_files() if path.name not in names]
    if rewrite:
        return errors
    for ident, text in built["jobs"].items():
        path = JOBS / f"{ident}.md"
        if path.exists() and path.read_bytes() != text.encode("utf-8"):
            errors.append(f"{JOBS.name}/{path.name}: differs from MathArena's text; restore it "
                          "from git")
    for path, data in ((MANIFEST, built["manifest"]), (REFERENCE, built["reference"])):
        if not path.exists() and not pinned:
            errors.append(f"{path.name}: missing (the rows API's data is checked against it); "
                          "restore it from git")
        elif path.exists() and path.read_bytes() != data:
            errors.append(f"{path.name}: differs from what the data gives; restore it from git")
    return errors


def remove(path):
    """Removes a file or a folder of references/ that a build does not write."""
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink()


def put(path, data):
    """Writes data to path through a temporary file beside it, unless path already holds it;
    True when written."""
    if path.exists() and path.read_bytes() == data:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(data)
    os.replace(temporary, path)
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--pyarrow", metavar="DIR", help="a folder to import pyarrow from")
    parser.add_argument("--from", dest="source", metavar="DIR",
                        help="a folder holding the pinned parquet files, already downloaded")
    parser.add_argument("--rewrite", action="store_true",
                        help="write the problem files, MANIFEST.json and reference.json instead "
                             "of checking them (needs pyarrow)")
    parser.add_argument("--edition", choices=sorted(EDITIONS), default=EDITION,
                        help=f"the month of MathArena's sets (default {EDITION}: August 2026; "
                             "0926: September 2026, into jobs-0926/ and datasets/matharena/0926/)")
    args = parser.parse_args()
    use(args.edition)
    if args.pyarrow:
        sys.path.insert(0, args.pyarrow)
    try:
        import pyarrow.parquet  # noqa: F401
        pinned = True
    except ImportError:
        if args.pyarrow:
            raise SystemExit(f"--pyarrow {args.pyarrow}: pyarrow cannot be imported from there")
        if args.source or args.rewrite:
            raise SystemExit("--from and --rewrite read the pinned parquet files: they need "
                             "pyarrow (--pyarrow DIR)")
        pinned = False
        print("pyarrow not found: using the rows API (the current revision), checked against "
              "the tracked files", file=sys.stderr)
    if args.source and not Path(args.source).is_dir():
        raise SystemExit(f"--from {args.source}: not a folder")
    local = local_files(Path(args.source)) if args.source else None
    scratch = HERE / ".download"  # git-ignored (/datasets/matharena/*)
    scratch.mkdir(exist_ok=True)
    try:
        if pinned:
            tables = {name: rows_pinned(name, local, scratch) for name in SOURCES}
        else:
            tables = {name: rows_outputs_api(name) if places else list(rows_api(name).values())
                      for name, (_, _, _, places) in SOURCES.items()}
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    built, errors = build(tables)
    errors += tracked_errors(built, pinned, args.rewrite)
    if errors:
        raise SystemExit("Nothing written:\n  " + "\n  ".join(errors))
    # The references first: an interrupted build never leaves a problem without its reference.
    for path in sorted(REFERENCES.iterdir()) if REFERENCES.is_dir() else []:
        if path.name not in built["references"]:  # of an earlier sample
            remove(path)
    for ident, (problem, reference) in built["references"].items():
        for path in sorted((REFERENCES / ident).iterdir()) if (REFERENCES / ident).is_dir() else []:
            if path.name not in ("problem.md", "reference.md"):
                remove(path)
        put(REFERENCES / ident / "reference.md", reference.encode("utf-8"))
        put(REFERENCES / ident / "problem.md", problem.encode("utf-8"))
    put(CALIBRATION, built["calibration"])
    for ident, text in built["excluded_jobs"].items():
        put(JOBS / "cut" / f"{ident}.md", text.encode("utf-8"))
    problems = sum(1 for ident, text in built["jobs"].items()
                   if (args.rewrite or not (JOBS / f"{ident}.md").exists())
                   and put(JOBS / f"{ident}.md", text.encode("utf-8")))
    written = ([f"{problems} problem file" + "s" * (problems != 1)] if problems else []) + [
        path.name for path, data in ((MANIFEST, built["manifest"]), (REFERENCE, built["reference"]))
        if (args.rewrite or not path.exists()) and put(path, data)]
    figures, counts = built["figures"], {prefix: 0 for prefix in FAMILIES}
    for ident in built["jobs"]:
        counts[ident.split("-")[0]] += 1
    how = "the pinned parquet files" if pinned else "the rows API (the current revision)"
    print(f"From {how}: {len(built['jobs'])} problems in {JOBS.name}/ ("
          + ", ".join(f"{counts[prefix]} {prefix}-NN of {name}"
                      for prefix, name in FAMILIES.items())
          + f"); each of the {built['checked']} recorded runs of {MODEL_NAME} on the sample's "
          f"{len(built['references'])} problems was sent exactly its problem's text before the "
          "time-limit block")
    print(f"  in place: {REFERENCES.relative_to(HERE)}/ ({len(built['references'])} problems), "
          f"{CALIBRATION.relative_to(HERE)} ({built['checked']} runs of {MODEL_NAME}, "
          f"{built['sampled']} of {len(OTHER_MODELS)} other models); tracked files written: "
          f"{', '.join(written) or 'none'}")
    print(f"  {MODEL_NAME} on the {len(built['jobs'])} (MathArena's {figures['runs']} runs): "
          "expected performance "
          f"{100 * figures['expected_performance']:.2f}% ± {100 * figures['ci_performance']:.2f} "
          f"(answer {100 * figures['performance_answer']:.2f}%, proof "
          f"{100 * figures['performance_proof']:.2f}%), expected cost "
          f"${figures['expected_cost_usd']:.4f} per problem ({figures['expected_cost']:,} "
          "weighted tokens)")


if __name__ == "__main__":
    main()
