"""What the offline demo's stand-in models answer; shared by fake_codex.py and fake_claude.py.

Nothing here opens a network connection or calls a model. Every answer is canned text that follows
the protocol of the prompt it answers, so the real run.py, the real seed harness (seeds/tcs_prover)
and the real judge code (judge/critic.py) run unchanged:

* an author turn of the seed gets STATUS: CONTINUE, STATUS: SUBAGENT or STATUS: COMPLETE and a
  proof, so the seed finishes a problem in two to four calls, writing PROOF_STATE.md, LEMMAS.md
  and SUBAGENT_BRIEF.md in the working folder as its prompt asks;
* a check prompt of the demo harnesses ("Check the proof below") gets OK or a list of gaps;
* anything else gets a proof.

A proof states its quality: the number of calls its episode had made when it was written. The
judge stand-in passes a proof whose quality exceeds the problem's difficulty by two or more,
passes it with a fix at one, and rejects it otherwise. MH_DEMO_SPEED scales every pause (0 = no
pauses, as in the tests).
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
FIX = (
    "\n\nFix (demo judge): the case of the smallest instance was missing; it holds by direct "
    "inspection, so the argument above now covers every instance."
)
BUGS = (
    'Step 2 asserts that the potential "clearly decreases" but never shows it, and the conclusion '
    "depends on it: for the smallest instances the potential can stay the same. (Demo verdict; "
    "no real proof was checked.)"
)


def pause(seconds):
    try:
        scale = float(os.environ.get("MH_DEMO_SPEED", "1") or 0)
    except ValueError:
        scale = 1.0
    if scale > 0:
        time.sleep(seconds * scale)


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
    """This call's number within its episode, counted across both students and parallel calls:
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
    path.write_text(text, encoding="utf-8")
    return str(path)


def author_turn(work, call, statement, level):
    """One author turn of the seed: (reply, files written). It keeps its state in PROOF_STATE.md,
    as rule 4 of the seed's author prompt asks."""
    state_file = work / "PROOF_STATE.md"
    state = state_file.read_text(encoding="utf-8") if state_file.is_file() else ""
    found = re.search(r"Checkpoints: (\d+)", state)
    checkpoints = int(found.group(1)) if found else 0
    claim = plain(statement)[:200]
    if checkpoints == 0 or (
        level >= 2 and checkpoints == 1 and not (work / "SUBAGENT_REPORT.md").is_file()
    ):
        written = [
            write(
                state_file,
                f"# Proof state\n\nStatement: {claim}\n\nEstablished: L1 (the potential is never "
                "negative).\nMissing step: the potential decreases with every move.\n"
                f"Stall count: {checkpoints}\nCheckpoints: {checkpoints + 1}\n",
            )
        ]
        lemmas = work / "LEMMAS.md"
        if not lemmas.is_file():
            written.append(
                write(lemmas, "# Lemmas\n\nL1. The potential is never negative: a sum of sizes.\n")
            )
        if checkpoints == 0:
            reply = (
                "STATUS: CONTINUE\nMissing step: the potential decreases with every move; next, "
                "compare the potential before and after one move."
            )
            return reply, written
        written.append(
            write(
                work / "SUBAGENT_BRIEF.md",
                f"Statement: {claim}\nEstablished: L1.\nMissing step: the potential decreases with "
                "every move. Tried: a direct comparison, which fails for the smallest instances. "
                "Untried family: an exchange argument. Ask: a complete argument for the step, or a "
                "precise obstruction.\n",
            )
        )
        reply = "STATUS: SUBAGENT\nThe decrease step is stalled; I wrote SUBAGENT_BRIEF.md."
        return reply, written
    return "STATUS: COMPLETE\n" + proof(statement, call), []


def student(prompt, work):
    """The final message of one student call in the episode's working folder `work`:
    (reply, heavy, files written). Heavy calls are the seed's long author and subagent turns."""
    work = Path(work)
    call = next_call(work)
    problem = work / "problem.md"
    statement = problem.read_text(encoding="utf-8") if problem.is_file() else prompt
    level = difficulty(statement)
    if "first line is exactly STATUS: CONTINUE" in prompt:  # an author turn of the seed
        reply, written = author_turn(work, call, statement, level)
        return reply, True, written
    if prompt.startswith("You are a fresh subagent"):
        report = (
            "Report: the step holds. An exchange argument shows that every move lowers the "
            "potential by at least one; the smallest instances need a separate line, written out "
            f"below.\n\n{proof(statement, call)}"
        )
        return report, True, []
    if prompt.startswith(CHECK):
        if quality(prompt) - level >= 2:
            return "OK: every step is justified.", False, []
        gaps = (
            "GAPS:\n1. Step 2 does not show that the potential decreases for the smallest "
            "instances.\n2. The conclusion does not say why no move is possible at the end."
        )
        return gaps, False, []
    return proof(statement, call), False, []


def judged(prompt):
    """The critic's JSON answer to a filled-in judge/prompts/critic_input.md."""
    head, _, rest = prompt.partition("\n\nCANDIDATE PROOF:\n")
    statement = head.rpartition("\nSTATEMENT:\n")[2]
    candidate = rest.rpartition("\n\nDECISION: ")[0] or rest
    margin = quality(candidate) - difficulty(statement)
    if margin >= 2:
        answer = {"verdict": "pass", "edits": "none", "solution": "", "bugs": ""}
    elif margin == 1:
        answer = {"verdict": "pass", "edits": "applied", "solution": candidate + FIX, "bugs": ""}
    else:
        answer = {"verdict": "reject", "edits": "none", "solution": "", "bugs": BUGS}
    return json.dumps(answer, ensure_ascii=False)


# ---------------------------------------------------------------------------- the proposer
# The harnesses the proposer writes from round 2 on, in turn: (files of src/, rationale).
ONE_CALL = (
    {
        "harness.py": '''"""Demo harness (one call): the default student writes the whole proof in one reply."""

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
    (
        "The seed spends two to four long author turns on every problem, and almost all of its cost "
        "is in those turns. This harness tests the cheapest possible design: one direct call.\n\n"
        "Expected effect: far cheaper and faster, but it may solve fewer problems; the judge's "
        "rejections will show where one pass is not enough."
    ),
)
CHECKED = (
    {
        "harness.py": '''"""Demo harness (draft, check, revise): a draft, a check by the second student, one revision."""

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
    # The second student (when there is one) checks the draft: another model family sees other gaps.
    report = llm(
        prompt("check.md", statement=statement, proof=draft), model=llm.models[-1], effort="medium"
    )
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
            "Revise the proof so that every listed gap is closed. Give the complete revised proof.\n\n"
            "STATEMENT:\n{statement}\n\nPROOF:\n{proof}\n\nGAPS:\n{report}\n"
        ),
    },
    (
        "The one-call harness was rejected on the harder problems: the judge found unjustified key "
        "steps. This harness keeps short prompts but adds a check by the second student (another "
        "model family, at medium effort) and one revision when the check finds gaps.\n\n"
        "Expected effect: as many solved problems as the seed, at a fraction of its cost."
    ),
)
PARALLEL = (
    {
        "harness.py": '''"""Demo harness (two drafts at once): both students draft in parallel, then one combines."""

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
    (
        "The incumbent makes its calls one after another. This harness asks both students for a "
        "draft at the same time (limits.max_parallel_calls allows two calls at once) and lets the "
        "default student combine them.\n\n"
        "Expected effect: the same solved problems at about the same cost, in less time."
    ),
)
DESIGNS = (ONE_CALL, CHECKED, PARALLEL)
NOTE = """# Verify-and-revise loops for proof writing (demo entry)

Offline demo: nothing was fetched or read; this note only shows where the proposer keeps one.

- Key idea: a separate check call, ideally by another model family, finds gaps the author missed;
  one revision closes most of them.
- How to apply: draft, check with the second student at a lower effort, revise only when the
  check finds gaps.
"""
ROW = (
    "| 1 | 0.50 medium | Verify-and-revise loops for proof writing (demo entry) | "
    "https://example.org/demo-reference | verification, model diversity | a separate check finds "
    "gaps the author missed | demo only: nothing was read | check with the second student, revise "
    "once | notes/demo-verify-and-revise.md |\n"
)


def library(papers):
    """The demo's entry in the research library (papers_dir): a note and a row of INDEX.md."""
    if not papers:
        return []
    folder = Path(papers)
    note = folder / "notes" / "demo-verify-and-revise.md"
    if note.exists():
        return []
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text(NOTE, encoding="utf-8")
    index = folder / "INDEX.md"
    text = index.read_text(encoding="utf-8") if index.is_file() else ""
    index.write_text(
        text + ("" if text.endswith("\n") or not text else "\n") + ROW, encoding="utf-8"
    )
    return [str(note), str(index)]


def design(iteration, scenario):
    """(files of src/, rationale) the demo proposer writes in round `iteration` (2 or later).

    `scenario` is MH_DEMO_SCENARIO: invalidN gives round N's harness the wrong signature, crashN makes
    it raise."""
    files, rationale = DESIGNS[(iteration - 2) % len(DESIGNS)]
    files = dict(files)
    if f"invalid{iteration}" in scenario:
        files["harness.py"] = (
            "def solve(problem):\n    return 'this candidate has the wrong signature'\n"
        )
    if f"crash{iteration}" in scenario:
        files["harness.py"] = (
            "def solve(problem, llm):\n    raise RuntimeError('demo: the harness crashed before "
            "calling a student')\n"
        )
    return files, rationale


def outage(workspace, iteration, scenario):
    """True the first time round `iteration` is to fail with a simulated provider outage
    (failproposeN in MH_DEMO_SCENARIO); the marker file keeps the retry from failing too."""
    marker = Path(workspace) / f".demo-failed-{iteration}"
    if f"failpropose{iteration}" in scenario and not marker.exists():
        marker.write_text("1", encoding="utf-8")
        return True
    return False


def journal(workspace, prompt):
    """When research is on, the prompt names the proposal's journal: add the demo's one web entry."""
    found = re.search(r"This proposal's journal: ([^\n]+)\.\n", prompt)
    if found:
        with (Path(workspace) / found.group(1)).open("a", encoding="utf-8") as stream:
            stream.write(
                json.dumps(
                    {
                        "kind": "web",
                        "source": "https://example.org/demo-reference",
                        "title": "Demo reference (offline demo: nothing was fetched)",
                        "access": "search_result",
                        "ideas": "a separate check call; another model family as the checker",
                        "used_in_harness": True,
                    }
                )
                + "\n"
            )
