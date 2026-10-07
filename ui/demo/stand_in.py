"""What the offline demo's stand-in programs answer. fake_claude.py, fake_codex.py and
fake_appserver.py all use it.

Nothing here opens a network connection or calls a model. Every answer is canned text that follows
the protocol of what it answers, so the real runner (runner/run.py), the real seed harness
(seeds/goal) and the real judge step run unchanged on it.

A stand-in learns which part it plays from its working folder, as the repository's own test fakes
do (SPEC_v2 8.8). Before every session of an `ask` step with tools, the runner writes inputs.json
there: {"step": "<step name>", "values": {...}}.

* step "proposal": the proposer. proposal() reads what a real proposer reads (the paper library,
  the run index, the harness and the judge's verdicts of the last round) and writes src/ and
  rationale.md.
* step "find_papers": the researcher. research() writes a small library: index.md with a ranked
  table of values["keep_top"] sources, and one PDF per source.
* no inputs.json: a call of a harness to a base model. base_reply() answers by the prompt. A goal
  session of the seed (served by fake_appserver.py) takes one to three turns, by the difficulty of
  the problem, and ends with a proof; a check prompt of the demo harnesses ("Check the proof
  below") gets OK or a list of gaps; anything else gets a proof.
* a Codex call with --output-schema is the judge: judged() answers it.

A proposer or a researcher is a script: a list of steps (think, read, shell, search, fetch,
download, put, agent, limit) that fake_claude.py plays as Claude Code events and fake_codex.py as
Codex events. The files are written while the script plays, as a real session writes them.

A proof states its quality: for a plain call the number of calls its episode had made when it was
written, for a goal its number of turns (a hard one one less). The judge stand-in passes a proof
whose quality exceeds the problem's difficulty by two or more, passes it with a fix at one, and
rejects it otherwise. So the seed (a goal per problem) solves them all with many tokens, the first
harness the proposer writes (one call) solves few, and the later ones (a check and a revision, two
drafts at once) solve them all with a fraction of the seed's tokens.

MH_DEMO_SPEED scales every pause (0 = no pauses, as in the tests). MH_DEMO_SCENARIO holds
scenario words, separated by spaces; each rehearses one failure (N is a round number):

    failproposeN   the proposer of round N fails once with a provider outage (HTTP 529 for
                   Claude Code, 502 for Codex): the runner waits and tries again, or, when the
                   outage outlasts runner.retries.give_up_after_seconds, pauses (kind outage)
    invalidN       the harness of round N has the wrong signature (every problem: HARNESS_FAILURE)
    crashN         the harness of round N raises (every problem: HARNESS_FAILURE)
    usagelimit     the first goal session that reaches its second turn fails once with the usage
                   limit (fake_appserver.py)
    researchlimit  the researcher's first session ends at the usage limit, after some downloads
    noindex        the researcher's first session ends without writing index.md
"""

import hashlib
import json
import os
import re
import time
from pathlib import Path

# Difficulty 0-2 of the demo's own problems, found by a phrase of their statements; any other
# statement gets one from its hash.
DIFFICULTY = {
    "tournament": 0,
    "n - 1 edges": 1,
    "divides the other": 2,
    "is not regular": 1,
}
QUALITY = re.compile(r"Demo quality: (\d+)")
CHECK = "Check the proof below"
ULTRACODE = "ultracode"  # the first line the runner puts before a prompt that opens sub-agents
RETRY_MARK = "\n\nSTRUCTURED OUTPUT RECOVERY RETRY\n"  # prompts/judge_retry.md repeats the prompt
FIX = (
    "\n\nFix (demo judge): the case of the smallest instance was missing; it holds by direct "
    "inspection, so the argument above now covers every instance."
)
BUGS = (
    'Step 2 asserts that the potential "clearly decreases" but never shows it, and the conclusion '
    "depends on it: for the smallest instances the potential can stay the same. (Demo verdict; "
    "no real proof was checked.)"
)
PASSING = ("PASS", "PASS_WITH_FIX")  # the categories of a solved problem


def pause(seconds):
    try:
        scale = float(os.environ.get("MH_DEMO_SPEED", "1") or 0)
    except ValueError:
        scale = 1.0
    if scale > 0:
        time.sleep(seconds * scale)


def scenario(word):
    """Whether MH_DEMO_SCENARIO (words separated by spaces or commas) holds `word`."""
    return word in re.split(r"[\s,]+", os.environ.get("MH_DEMO_SCENARIO", ""))


def plain(text):
    return " ".join(str(text).split())


def difficulty(statement):
    text = plain(statement)
    for phrase, level in DIFFICULTY.items():
        if phrase in text:
            return level
    return int(hashlib.sha256(text.encode("utf-8")).hexdigest()[:8], 16) % 3


def quality(text):
    found = QUALITY.findall(text or "")
    return int(found[-1]) if found else 0


def next_call(folder):
    """This call's number within its episode, counted across both base models and parallel calls:
    each call claims the first free marker file in folder/.demo-calls."""
    marks = Path(folder) / ".demo-calls"
    marks.mkdir(exist_ok=True)
    number = 1
    while True:
        try:
            with (marks / str(number)).open("x"):
                return number
        except FileExistsError:
            number += 1


def proof(statement, level_of_care):
    """A canned proof of `statement` that says how much care went into it."""
    claim = plain(statement)
    claim = claim if len(claim) <= 90 else claim[:89] + "…"
    return (
        "**Proof** (offline demo: canned text, not mathematics).\n\n"
        "Fix an instance that satisfies every hypothesis of the statement.\n\n"
        "1. *Set-up.* Name the objects of the statement and the potential P of a configuration.\n"
        "2. *Key step.* Each move of the process lowers P by at least one, and P is never "
        "negative, so the process stops.\n"
        "3. *Conclusion.* When it stops, no move is possible, which is the required property. "
        f"This proves: {claim} ∎\n\n"
        f"Demo quality: {level_of_care}."
    )


def write(path, text):
    """Write a file (text, or bytes), making its folder; the path as text."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(text, bytes):
        path.write_bytes(text)
    else:
        path.write_text(text, encoding="utf-8")
    return str(path)


def without_ultracode(prompt):
    """The prompt of a base model with ultracode starts with the line `ultracode` and a blank
    line (the runner puts them there); the answer follows the prompt after them."""
    first, _, rest = prompt.partition("\n")
    return rest.lstrip("\n") if first.strip() == ULTRACODE else prompt


def base_reply(prompt, work):
    """The final message of one plain call of a harness to a base model, made in the episode's
    working folder `work`: a check verdict for a check prompt, else a proof."""
    prompt = without_ultracode(prompt)
    work = Path(work)
    call = next_call(work)
    problem = work / "problem.md"
    statement = problem.read_text(encoding="utf-8") if problem.is_file() else prompt
    level = difficulty(statement)
    if prompt.startswith(CHECK):
        if quality(prompt) - level >= 2:
            return "OK: every step is justified."
        return (
            "GAPS:\n1. Step 2 does not show that the potential decreases for the smallest "
            "instances.\n2. The conclusion does not say why no move is possible at the end."
        )
    return proof(statement, call)


def judged(prompt):
    """The judge's JSON answer to a filled-in prompts/judge.md: the statement follows the line
    "PROBLEM STATEMENT:", the submitted proof the line "SUBMITTED TEXT:", and the decision form
    starts with "DECISION: ". A retry prompt (prompts/judge_retry.md) repeats all of it first."""
    prompt = prompt.split(RETRY_MARK, 1)[0]
    head, found, rest = prompt.partition("\n\nSUBMITTED TEXT:\n")
    statement = head.rpartition("\nPROBLEM STATEMENT:\n")[2]
    candidate = rest.rpartition("\n\nDECISION: ")[0] or rest
    if not found:  # the prompt has other headings: look for the quality in all of it
        statement, candidate = prompt, prompt
    margin = quality(candidate) - difficulty(statement)
    if margin >= 2:
        answer = {"verdict": "pass", "edits": "none", "solution": "", "bugs": ""}
    elif margin == 1:
        answer = {"verdict": "pass", "edits": "applied", "solution": candidate + FIX, "bugs": ""}
    else:
        answer = {"verdict": "reject", "edits": "none", "solution": "", "bugs": BUGS}
    return json.dumps(answer, ensure_ascii=False)


# ------------------------------------------------------------------------------ files and inputs
def read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def read_text(path, cut=6000):
    """A file's text for a tool result, cut to `cut` characters; "" when it cannot be read."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""
    return text if len(text) <= cut else text[:cut] + "\n... (cut)"


def listing(folder):
    """The names in a folder, one per line, as `ls` prints them; "" for none or a missing folder."""
    try:
        names = [path.name + ("/" if path.is_dir() else "") for path in Path(folder).iterdir()]
    except OSError:
        return ""
    return "\n".join(sorted(names))


def read_inputs(work):
    """(step, values) of inputs.json in a working folder; (None, {}) when there is none."""
    data = read_json(Path(work) / "inputs.json")
    if not isinstance(data, dict) or not isinstance(data.get("step"), str):
        return None, {}
    values = data.get("values")
    return data["step"], values if isinstance(values, dict) else {}


# ------------------------------------------------------------------------------ the script steps
# A session's script is a list of these steps. The players (fake_claude.py, fake_codex.py) turn
# each into the events of their CLI; a tool that the session may not use is left out of the
# events, but a file is written all the same.
def think(text):
    return {"kind": "think", "text": text}


def read(path, why="", text=None):
    """The model reads a file: the tool returns the file's text (cut), or `text` for a file that
    this script writes first. `why` is its thought."""
    text = read_text(path) if text is None else text
    return {"kind": "read", "path": str(path), "text": text, "why": why}


def shell(command, output=""):
    return {"kind": "shell", "command": command, "output": output}


def search(query, results):
    return {"kind": "search", "query": query, "results": results}


def fetch(url, text):
    return {"kind": "fetch", "url": url, "text": text}


def download(url, path, data):
    """The model downloads a file (curl): the player writes `data` at `path`."""
    return {"kind": "download", "url": url, "path": str(path), "data": data}


def put(path, text):
    """The model writes a file with its file tool."""
    return {"kind": "write", "path": str(path), "text": text}


def agent(description, prompt, steps, report):
    """A sub-agent (ultracode) that does `steps` and reports. A player without sub-agents (Codex)
    does the steps itself."""
    return {
        "kind": "agent",
        "description": description,
        "prompt": prompt,
        "steps": steps,
        "report": report,
    }


def limit():
    """The session ends here, at the account's usage limit."""
    return {"kind": "limit"}


# ---------------------------------------------------------------------------------- the harnesses
# The harnesses the proposer writes, in turn. A design is its files (src/) and the words of its
# rationale.md. The proposer picks the design after the number of harnesses it has already written
# in this run (the seed is not one of them), as the run index shows: see next_design().
class Design:
    def __init__(self, name, summary, marker, files, idea, gadgets, expected):
        self.name = name
        self.summary = summary  # what a harness of this design does, in a few words
        self.marker = marker  # the words of harness.py's docstring that identify it
        self.files = files  # file name -> text, to be written in src/
        self.idea = idea
        self.gadgets = gadgets  # (title, where it is, where the idea comes from, goals)
        self.expected = expected


ONE_CALL = Design(
    name="one direct call",
    summary="one direct call by the default base model",
    marker="Demo harness (one call)",
    files={
        "harness.py": '''\
"""Demo harness (one call): the default base model writes the proof in one reply."""

from pathlib import Path

PROMPT = (Path(__file__).resolve().parent / "prove.md").read_text(encoding="utf-8")


def solve(problem, llm):
    return llm(PROMPT.replace("{statement}", problem.strip()))
''',
        "prove.md": (
            "Prove the statement below completely and rigorously, in one reply. Give only the "
            "proof.\n\nSTATEMENT:\n{statement}\n"
        ),
    },
    idea="The default base model writes the whole proof in one reply; there is no other step.",
    gadgets=[
        (
            "One direct call",
            "solve() in harness.py, with the prompt prove.md",
            "a new design",
            "goal 3 (fewer tokens and less time)",
        )
    ],
    expected=(
        "far fewer tokens and less time than a goal session, but it may solve fewer problems; "
        "the judge's rejections will show where one pass is not enough."
    ),
)
CHECKED = Design(
    name="draft, check, revise",
    summary="a draft, a check by the second base model and one revision",
    marker="Demo harness (draft, check, revise)",
    files={
        "harness.py": '''\
"""Demo harness (draft, check, revise): a draft, a check by another model, a revision."""

from pathlib import Path

HERE = Path(__file__).resolve().parent


def prompt(name, **values):
    text = (HERE / name).read_text(encoding="utf-8")
    for key, value in values.items():
        text = text.replace("{" + key + "}", value)
    return text


def solve(problem, llm):
    statement = problem.strip()
    draft = llm(prompt("draft.md", statement=statement))
    # The second base model (when there is one) checks the draft: another model family sees
    # other gaps.
    report = llm(prompt("check.md", statement=statement, proof=draft), model=llm.models[-1])
    if report.strip().upper().startswith("OK"):
        return draft
    return llm(prompt("revise.md", statement=statement, proof=draft, report=report))
''',
        "draft.md": (
            "Write a complete, rigorous proof of the statement below. Give only the proof.\n\n"
            "STATEMENT:\n{statement}\n"
        ),
        "check.md": (
            "Check the proof below line by line against the statement. Answer OK if every step is "
            "justified; otherwise answer GAPS and list each gap.\n\nSTATEMENT:\n{statement}\n\n"
            "PROOF:\n{proof}\n"
        ),
        "revise.md": (
            "Revise the proof so that every listed gap is closed. Give the complete revised proof."
            "\n\nSTATEMENT:\n{statement}\n\nPROOF:\n{proof}\n\nGAPS:\n{report}\n"
        ),
    },
    idea=(
        "A draft by the default base model, a check of the draft by the second base model (another "
        "model family), and one revision when the check finds gaps."
    ),
    gadgets=[
        (
            "Draft",
            "solve() in harness.py, with the prompt draft.md",
            "the single call of an earlier harness, kept",
            "goal 3",
        ),
        (
            "Check by the second base model",
            "solve() in harness.py, with the prompt check.md",
            "a second model family as the checker of a proof",
            "goals 1 and 2 (the proofs the judge rejects)",
        ),
        (
            "One revision when the check finds gaps",
            "solve() in harness.py, with the prompt revise.md",
            "draft, check and revise loops for informal proofs",
            "goals 1 and 2",
        ),
    ],
    expected="as many solved problems as the seed, with a fraction of its tokens.",
)
PARALLEL = Design(
    name="two drafts at once, combined",
    summary="two drafts made at the same time and combined",
    marker="Demo harness (two drafts at once)",
    files={
        "harness.py": '''\
"""Demo harness (two drafts at once): two models draft in parallel, one combines."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent


def prompt(name, **values):
    text = (HERE / name).read_text(encoding="utf-8")
    for key, value in values.items():
        text = text.replace("{" + key + "}", value)
    return text


def solve(problem, llm):
    statement = problem.strip()
    request = prompt("draft.md", statement=statement)
    with ThreadPoolExecutor(max_workers=2) as pool:
        drafts = [pool.submit(llm, request, model=name) for name in llm.models[:2]]
        texts = [draft.result() for draft in drafts]
    return llm(prompt("combine.md", statement=statement, first=texts[0], second=texts[-1]))
''',
        "draft.md": (
            "Write a complete, rigorous proof of the statement below. Give only the proof.\n\n"
            "STATEMENT:\n{statement}\n"
        ),
        "combine.md": (
            "Two drafts of a proof follow. Write one complete proof that keeps the sound steps of "
            "both and closes every gap.\n\nSTATEMENT:\n{statement}\n\nFIRST DRAFT:\n{first}\n\n"
            "SECOND DRAFT:\n{second}\n"
        ),
    },
    idea=(
        "Both base models write a draft at the same time (limits.max_parallel_calls allows two "
        "calls at once) and the default base model combines them."
    ),
    gadgets=[
        (
            "Two drafts at once",
            "solve() in harness.py, with the prompt draft.md",
            "running drafts in parallel and merging them",
            "goal 3 (time)",
        ),
        (
            "Combine the drafts",
            "solve() in harness.py, with the prompt combine.md",
            "a new design",
            "goals 1 and 2",
        ),
    ],
    expected="the same solved problems with about the same tokens, in less time.",
)
DESIGNS = (ONE_CALL, CHECKED, PARALLEL)
INVALID = "def solve(problem):\n    return 'this harness has the wrong signature'\n"
CRASH = (
    "def solve(problem, llm):\n    raise RuntimeError('demo: the harness crashed before calling "
    "a base model')\n"
)


def next_design(made):
    """The design of the next harness the proposer writes, when it has written `made`: the designs
    in turn, then the last two again and again (they solved everything), so that a long demo does
    not fall back to a weaker harness."""
    if made < len(DESIGNS):
        return DESIGNS[made]
    return DESIGNS[1 + (made - 1) % 2]


def design_files(design, number):
    """The files of `design` as the proposer writes them in round `number`: the scenarios
    invalidN and crashN replace harness.py by a broken one."""
    files = dict(design.files)
    if scenario(f"invalid{number}"):
        files["harness.py"] = INVALID
    if scenario(f"crash{number}"):
        files["harness.py"] = CRASH
    return files


def describe(source):
    """In a few words, what a harness does (the text of its harness.py)."""
    for design in DESIGNS:
        if design.marker in source:
            return design.summary
    return "one goal session per problem" if "goal=True" in source else "a design of its own"


def outage(work, number):
    """True the first time the proposer of round `number` is to fail with a provider outage
    (failproposeN); the marker file in its working folder keeps the retry from failing too."""
    marker = Path(work) / f".demo-failed-{number}"
    if scenario(f"failpropose{number}") and not marker.exists():
        marker.write_text("1", encoding="utf-8")
        return True
    return False


# ---------------------------------------------------------------------------------- the records
def earlier_rounds(records):
    """The rounds that the run index (records/index.json) lists as evaluated, oldest first. Each is
    {"number", "made_by" ("seed" or "proposal"), "harness" (its folder), "problems", "solved",
    "tokens" (weighted), "categories": {problem id: category}, "folders": {problem id: folder}}.
    A real proposer reads the same files."""
    index = read_json(Path(records) / "index.json")
    if not isinstance(index, dict):
        return []
    tables = index.get("tables") if isinstance(index.get("tables"), dict) else {}
    table = tables.get("evaluation") or next(iter(tables.values()), {})
    items = table.get("items") if isinstance(table, dict) else {}
    rounds = []
    for row in index.get("rounds") or []:
        steps = row.get("steps") or {}
        summary = (row.get("summary") or {}).get("evaluation")
        if "harness" not in steps or not isinstance(summary, dict):
            continue  # a round whose evaluation did not end
        number = str(row["round"])
        cells = {
            problem: by_round[number]
            for problem, by_round in (items or {}).items()
            if number in by_round
        }
        rounds.append(
            {
                "number": row["round"],
                "made_by": "seed" if "use_seed" in steps else "proposal",
                "harness": Path(records) / steps["harness"],
                "problems": summary.get("problems", len(cells)),
                "solved": summary.get("solved", 0),
                "tokens": summary.get("tokens_weighted"),
                "categories": {p: cell.get("category") or "unknown" for p, cell in cells.items()},
                "folders": {p: Path(records) / cell["folder"] for p, cell in cells.items()},
            }
        )
    return rounds


def solved_words(past):
    """ "solved 3 of 3 (PASS 2, PASS_WITH_FIX 1)" for one earlier round."""
    counts = {}
    for category in past["categories"].values():
        counts[category] = counts.get(category, 0) + 1
    detail = ", ".join(f"{name} {count}" for name, count in sorted(counts.items()))
    return f"solved {past['solved']} of {past['problems']} ({detail})"


def judgement(folder):
    """The file that says how a problem went: verdict.json, else result.json (no proof)."""
    return folder / ("verdict.json" if (folder / "verdict.json").is_file() else "result.json")


def rejected(past):
    """The problems of an earlier round that were not solved, with the judge's words for each
    (verdict.json's bugs, or the harness's error): [(problem id, file, words)]."""
    found = []
    for problem, category in sorted(past["categories"].items()):
        if category in PASSING:
            continue
        file = judgement(past["folders"][problem])
        record = read_json(file) or {}
        found.append((problem, file, plain(record.get("bugs") or record.get("error") or category)))
    return found


def heaviest(past):
    """The result.json of the problem that used the most weighted tokens in an earlier round."""

    def tokens(problem):
        record = read_json(past["folders"][problem] / "result.json") or {}
        return (record.get("tokens") or {}).get("weighted") or 0

    problem = max(past["folders"], key=tokens, default=None)
    return past["folders"][problem] / "result.json" if problem else None


def library_rows(index_file):
    """The sources in the table of the paper library's index.md, best first:
    [(rank, title, authors, year)]."""
    rows = []
    for line in read_text(index_file, 20000).splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) >= 4 and cells[0].isdigit():
            rows.append((cells[0], cells[1], cells[2], cells[3]))
    return rows


def answer_files(answers, problem):
    """The files of the reference answer of a problem (<id>.<extension>), if there is one."""
    folder = Path(answers)
    if not folder.is_dir():
        return []
    return sorted(path for path in folder.iterdir() if path.is_file() and path.stem == problem)


def problem_ids(problems):
    folder = Path(problems)
    paths = folder.glob("*") if folder.is_dir() else []
    return sorted(path.stem for path in paths if path.is_file())


def leaks(files, problems):
    """What of the problem folder shows in the files of src/: the id of a problem or the start of
    a statement. A harness must be generic, so the demo proposer checks this for real."""
    found = []
    folder = Path(problems)
    for path in sorted(folder.glob("*")) if folder.is_dir() else []:
        start = plain(read_text(path, 200))[:40]
        for name, text in files.items():
            if path.is_file() and (path.stem in text or (start and start in plain(text))):
                found.append(f"{name} mentions {path.stem}")
    return found


# --------------------------------------------------------------------------------- the proposer
def proposal(values, work, ultracode):
    """The script of the proposer's session: (steps, final message). It reads inputs.json, the
    paper library, the run index, and the harness and the judge's verdicts of the last round
    (in a sub-agent with ultracode), then writes src/ and rationale.md in `work`."""
    work = Path(work)
    number = int(values.get("round") or 1)
    records, papers = Path(values.get("records") or ""), Path(values.get("papers") or "")
    problems, answers = Path(values.get("problems") or ""), Path(values.get("answers") or "")
    past = earlier_rounds(records)
    last = past[-1] if past else None
    steps = [
        think(
            f"Round {number}. I read inputs.json, then the paper library, the run index and the "
            "records of the rounds before this one."
        ),
        read(work / "inputs.json"),
    ]
    library = []
    if (papers / "index.md").is_file():
        steps.append(read(papers / "index.md", "The library first: its table ranks the ideas."))
        library = library_rows(papers / "index.md")
    else:
        steps.append(shell(f"ls {papers}", listing(papers) or "(empty)"))
    if (records / "index.md").is_file():
        steps.append(read(records / "index.md", "The run index lists every round and problem."))
    unsolved = []
    if last:
        unsolved = [p for p in last["categories"] if not solved_before(past, p)]
        steps += study_last_round(last, answers, unsolved, ultracode)
    steps.append(
        search(
            "verification and revision loops for LLM proof writing",
            "Search results (offline demo: canned): 1. Draft, check and revise loops for informal "
            "proofs (https://example.org/demo/draft-check-revise). 2. A second model family as "
            "the checker of a proof (https://example.org/demo/second-family).",
        )
    )
    design = next_design(sum(1 for each in past if each["made_by"] == "proposal"))
    files = design_files(design, number)
    steps += [put(work / "src" / name, text) for name, text in sorted(files.items())]
    review, step = leakage_review(files, problems, work, ultracode)
    steps.append(step)
    text = rationale(number, past, design, library, review, unsolved, answers)
    steps += [put(work / "rationale.md", text), shell("python3 -m py_compile src/harness.py")]
    return steps, f"Wrote src/ ({', '.join(sorted(files))}) and rationale.md for round {number}."


def solved_before(past, problem):
    return any(each["categories"].get(problem) in PASSING for each in past)


def study_last_round(last, answers, unsolved, ultracode):
    """The steps that read the last round's harness, then what the judge said about it (in a
    sub-agent with ultracode), then the reference answers of the problems no round has solved."""
    steps = [
        read(last["harness"] / "harness.py", f"Round {last['number']}'s harness first."),
        shell(f"ls {last['harness']}", listing(last["harness"])),
    ]
    files = [file for _, file, _ in rejected(last)][:3] or [heaviest(last)]  # goal 3 if all passed
    study = [read(file) for file in files if file and file.is_file()]
    words = "; ".join(f"{p}: {w[:80]}" for p, _, w in rejected(last)[:3]) or "nothing was rejected"
    report = f"Sub-agent report (offline demo): the judge on round {last['number']}: {words}."
    if ultracode:
        task = agent("Study the judge's verdicts", "Why did the judge reject?", study, report)
        steps.append(task)
    else:
        steps += study
    for problem in unsolved:
        for path in answer_files(answers, problem):
            steps.append(read(path, "A reference answer: for guidance only, never for src/."))
    return steps


def leakage_review(files, problems, work, ultracode):
    """(the review in words, the step that does it): src/ is read against the problem folder."""
    found = leaks(files, problems)
    ids = problem_ids(problems)
    result = "no problem id and no statement text appears in it" if not found else "; ".join(found)
    review = f"src/ was read against the problem folder ({len(ids)} problems): {result}."
    if ultracode:
        reads = [read(work / "src" / name, text=files[name]) for name in sorted(files)]
        reads.append(shell(f"ls {problems}", listing(problems)))
        task = agent("Review src/ for leakage", "Read src/ against the problems.", reads, review)
        return review, task
    pattern = "|".join(ids) or "none"
    return review, shell(f"grep -rniE '{pattern}' src/ || echo none", "\n".join(found) or "none")


# ---------------------------------------------------------------------------------- rationale.md
def rationale(number, past, design, library, review, unsolved, answers):
    """rationale.md of a round, as the proposer prompt asks for it: where the harness comes from,
    the design, the library, what the earlier rounds measured and what the judge said, one entry
    per gadget, the effect of the gadgets an earlier round tried, what was removed, the leakage
    review and the offline test. It speaks of the rounds of this run only."""
    last = past[-1] if past else None
    blocks = [
        f"# Round {number} (offline demo)",
        started_from(last),
        f"Design: {design.name}. {design.idea}",
        library_words(library),
        measured_words(past, unsolved, answers),
        gadget_words(design, library, last),
        f"Expected effect: {design.expected}",
        earlier_effect(last),
        removed_words(last),
        f"## Leakage review\n\n{review} Nothing had to be changed.",
        offline_test(number),
    ]
    return "\n\n".join(blocks) + "\n"


def started_from(last):
    if not last:
        return "Started from: none. This is the first harness of the run."
    words = describe(read_text(last["harness"] / "harness.py"))
    return f"Started from: round {last['number']}'s harness ({words}), in {last['harness']}."


def library_words(library):
    head = "## The paper library\n\n"
    if not library:
        return head + "papers/index.md does not exist: the library is empty this round."
    rank, title, authors, year = library[0]
    return head + (
        f'papers/index.md lists {len(library)} sources; rank {rank} is "{title}" ({authors}, '
        f"{year}). The gadgets below cite the papers whose idea they use."
    )


def cited(source, library):
    """The idea of a gadget as the library names it, when a paper of the library has that title."""
    for rank, title, authors, year in library:
        if title.lower().startswith(source.lower()):
            return f'the paper "{title}" ({authors}, {year}), rank {rank} in the library'
    return source


def measured_words(past, unsolved, answers):
    lines = ["## What the earlier rounds measured", ""]
    if not past:
        lines.append("Nothing yet: this is the first round with a harness to write.")
    for each in past:
        tokens = "no token figure"
        if each["tokens"] is not None:
            tokens = f"{each['tokens']:,.0f} weighted tokens"
        who = "the seed" if each["made_by"] == "seed" else "written by the proposer"
        lines.append(f"- Round {each['number']} ({who}): {solved_words(each)}; {tokens}.")
    if past:
        last = past[-1]
        for problem, file, words in rejected(last):
            lines.append(f"- Round {last['number']}, {problem}: \"{words[:160]}\" ({file}).")
    for problem in unsolved:
        for path in answer_files(answers, problem):
            lines.append(f"- {problem} is unsolved: I read its answer {path.name} for guidance.")
    return "\n".join(lines)


def gadget_words(design, library, last):
    lines = ["## Gadgets", ""]
    for position, (title, where, source, goals) in enumerate(design.gadgets, 1):
        source = cited(source, library)
        if source == "a new design" and last:
            source += f"; evidence: the records of round {last['number']} above"
        lines += [
            f"{position}. {title}",
            f"   - What it does and where: {where}.",
            f"   - Idea from: {source}.",
            f"   - For: {goals}.",
        ]
    return "\n".join(lines)


def earlier_effect(last):
    head = "## The effect of the gadgets an earlier round tried\n\n"
    if not last:
        return head + "None: there is no earlier round."
    if last["made_by"] == "seed":
        tokens = f" at {last['tokens']:,.0f} weighted tokens" if last["tokens"] else ""
        return head + (
            f"- The seed's goal session: {solved_words(last)}{tokens}. The seed has no "
            "rationale.md to compare with; I keep what it solved as the aim."
        )
    text = read_text(last["harness"].parent / "proposal" / "rationale.md")
    expected = re.search(r"^Expected effect: (.+)$", text, re.MULTILINE)
    decision = "keep it" if last["solved"] == last["problems"] else "change it"
    return head + (
        f"- Round {last['number']} expected: {expected.group(1) if expected else 'no figure'} "
        f"Measured: {solved_words(last)}. Decision: {decision}."
    )


def removed_words(last):
    head = "## What I removed\n\n"
    if not last:
        return head + "Nothing: there is no earlier harness."
    words = describe(read_text(last["harness"] / "harness.py"))
    return head + (
        f"Round {last['number']}'s design ({words}) is replaced as a whole, because of what it "
        "measured (above); only the wish for a complete, rigorous proof is kept."
    )


def offline_test(number):
    lines = [
        "## Offline test",
        "",
        "`python3 -m py_compile src/harness.py` printed nothing: the file compiles. The demo "
        "proposer does not run solve().",
    ]
    for word, what in (("invalid", "the wrong signature"), ("crash", "a crash before any call")):
        if scenario(f"{word}{number}"):
            lines += ["", f"Note (scenario {word}{number}): this harness has {what} on purpose."]
    return "\n".join(lines)


# ------------------------------------------------------------------------------- the researcher
PDF = b"%PDF-1.4 demo\n"  # what each downloaded paper holds
# The sources of the demo's library: (title, authors, what it found, how it applies). They are
# made up, and the library says so.
CANNED = (
    (
        "Draft, check and revise loops for informal proofs",
        "A. Demo",
        "a separate check finds gaps the author missed",
        "check with the second base model, revise once",
    ),
    (
        "A second model family as the checker of a proof",
        "B. Demo",
        "another family sees other gaps",
        "let the second base model check",
    ),
    (
        "Running drafts in parallel and merging them",
        "C. Demo",
        "two drafts combined beat one",
        "draft with both base models at once",
    ),
    (
        "Goal sessions for long reasoning and their token use",
        "D. Demo",
        "long sessions solve more but use many tokens",
        "keep the goal session for the hardest problems",
    ),
    (
        "Finding gaps in natural-language proofs with a verifier",
        "E. Demo",
        "a verifier prompt lists unjustified steps",
        "use its list as the revision prompt",
    ),
    (
        "Token budgets for multi-step reasoning pipelines",
        "F. Demo",
        "most tokens go to the first draft",
        "keep the later steps short",
    ),
    (
        "Sampling and merging proofs",
        "G. Demo",
        "merging several drafts raises the pass rate",
        "combine two drafts",
    ),
    (
        "Prompt rules that keep strong models on the key step",
        "H. Demo",
        "short prompts suit strong models",
        "keep every prompt short",
    ),
    (
        "Small harnesses for large models",
        "I. Demo",
        "less scaffolding, the same accuracy",
        "remove steps that do not change the result",
    ),
    (
        "Proof-checking pipelines in practice (demo entry)",
        "J. Demo",
        "a small pipeline of draft, check and revise",
        "read it for the prompt layout",
    ),
)
HEADER = (
    "| rank | title | authors | year | venue | link | file | quality | relevance | date | total "
    "| found | applies |\n" + "|---" * 13 + "|"
)


def sources(keep, today):
    """`keep` made-up sources, best first: dicts with the columns of index.md. The total is
    quality + relevance + 2 x date, as prompts/research.md asks."""
    year = (today or "2026")[:4]
    found = []
    for position in range(keep):
        title, authors, finding, applies = CANNED[position % len(CANNED)]
        if position >= len(CANNED):
            title += f" (part {position // len(CANNED) + 1})"
        quality_score = max(5, 9 - position // 3)
        relevance = max(4, 9 - position // 2)
        date = 10 if position < 3 else 8 if position < 6 else 6 if position < 8 else 3
        words = re.findall(r"[a-z]+", title.lower())[:5]
        author = authors.split(".")[1].strip().lower()
        found.append(
            {
                "title": title,
                "authors": authors,
                "year": year,
                "venue": "Demo Workshop",
                "link": f"https://example.org/demo/{'-'.join(words)}",
                "file": f"{author}-{year}-{'-'.join(words)}.pdf",
                "quality": quality_score,
                "relevance": relevance,
                "date": date,
                "total": quality_score + relevance + 2 * date,
                "found": finding,
                "applies": applies,
            }
        )
    return sorted(found, key=lambda row: -row["total"])


def library_index(task, today, rows):
    """index.md of the demo's library: a summary, then one table of the ranked sources."""
    lines = [
        "# Research library (offline demo)",
        "",
        f"Task: {plain(task)[:200]}",
        "",
        f"Date: {today}. Offline demo: nothing was searched and nothing was downloaded; the "
        f"{len(rows)} sources below are made up. They are ranked by quality + relevance + 2 x date "
        "(at most 40). The first rows are about checking and revising a draft with a second model "
        "family; the later ones are about the size and the token use of a harness.",
        "",
        HEADER,
    ]
    for rank, row in enumerate(rows, 1):
        cells = [rank] + [
            row[key]
            for key in ("title", "authors", "year", "venue", "link", "file", "quality")
            + ("relevance", "date", "total", "found", "applies")
        ]
        lines.append("| " + " | ".join(str(cell) for cell in cells) + " |")
    return "\n".join(lines) + "\n"


def research(values, work):
    """The script of the researcher's session: (steps, final message). It searches, downloads one
    small PDF per source into values["papers_dir"] and writes index.md there. A folder that holds
    PDFs already means a resumed session: it downloads the rest. The scenarios researchlimit and
    noindex change the first session of a working folder."""
    work = Path(work)
    papers = Path(values.get("papers_dir") or work / "papers")
    keep = max(1, int(values.get("keep_top") or 10))
    today = str(values.get("date") or "")
    rows = sources(keep, today)
    have = {path.name for path in papers.glob("*.pdf")} if papers.is_dir() else set()
    todo = [row for row in rows if row["file"] not in have]
    thought = (
        "Informal mathematics only, and recent work counts double. I look for work on harnesses "
        f"that drive strong models, rank the sources and keep the top {keep}."
    )
    if have:
        thought += f" {len(have)} papers are already in {papers}: this is a resumed session."
    sweep = [
        search("LLM harness for research-level proofs, informal mathematics", "8 hits (demo)"),
        search("proof checking with a second model family", "6 hits (demo)"),
        fetch("https://example.org/demo/survey", "Survey page (offline demo: canned text)."),
    ]
    report = f"Sub-agent report (offline demo): {keep} sources are worth keeping."
    steps = [
        think(thought),
        agent("Search for work on harness designs", "Search, then report the best.", sweep, report),
        search("open-source libraries for proof pipelines", "4 hits (demo)"),
    ]
    marker = work / ".demo-research-limit"
    if scenario("researchlimit") and not marker.exists():
        marker.write_text("1", encoding="utf-8")
        todo = todo[: max(1, keep // 3)]  # some papers arrive, then the usage limit
        steps += [download(row["link"] + ".pdf", papers / row["file"], PDF) for row in todo]
        return steps + [limit()], ""
    steps += [download(row["link"] + ".pdf", papers / row["file"], PDF) for row in todo]
    marker = work / ".demo-no-index"
    if scenario("noindex") and not marker.exists():
        marker.write_text("1", encoding="utf-8")
        return steps, f"Downloaded {keep} papers into {papers}; index.md is still to be written."
    steps.append(put(papers / "index.md", library_index(values.get("task") or "", today, rows)))
    names = sorted([row["file"] for row in rows] + ["index.md"])
    steps.append(shell(f"ls {papers}", "\n".join(names)))
    return steps, f"Wrote index.md and {keep} papers in {papers}."
