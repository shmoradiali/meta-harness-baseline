"""Seed harness: the tcs-prover author node, re-entered turn by turn in one working folder.

A port of the `author` node of tcs-prover (commit cac2744, workflows/author_critic_cheap.yaml, run by
goal_session in workflow_runner.py). Every llm() call is a fresh student session in the working
folder that all calls share, so the author's files there carry its work from turn to turn.
README.md maps each tcs-prover mechanism onto this loop and lists every prompt edit.
"""

import re
from pathlib import Path

MAX_AUTHOR_TURNS = 12  # author calls per problem (tcs-prover bounds its author by time instead)
MAX_SUBAGENTS = 3  # subagent calls per problem

PROMPTS = Path(__file__).resolve().parent
MARKER = "[STATEMENT]"
BRIEF_MARKER = "[BRIEF]"
BRIEF = "SUBAGENT_BRIEF.md"
REPORT = "SUBAGENT_REPORT.md"
CANDIDATE = "saved-candidate.md"
STATUS = re.compile(r"status\s*:\s*(complete|continue|subagent)\b", re.IGNORECASE)
# Controller notes for the next author turn (tcs-prover keeps its controller messages in code too).
REPORTED = f"The subagent you requested has reported; its report is in {REPORT} (rule 6)."
NO_SUBAGENT = "You ended your last turn with STATUS: SUBAGENT, but no subagent ran: {reason}."
SPENT = f"all {MAX_SUBAGENTS} subagents for this problem have run; work alone"
NO_BRIEF = f"{BRIEF} was missing or empty"
NO_PROOF = "No complete proof was found."


def load(name, marker=None):
    """A prompt file of this bundle; the marker, when given, must occur exactly once."""
    text = (PROMPTS / name).read_text(encoding="utf-8").strip()
    if marker and text.count(marker) != 1:
        raise ValueError(f"{name} must contain {marker} exactly once")
    return text


def read(path):
    """The stripped text of a working-folder file, or '' when there is none."""
    return path.read_text(encoding="utf-8", errors="replace").strip() if path.is_file() else ""


def parse_status(reply):
    """Return the reply's STATUS keyword (None without a status line) and the text after that line.

    The status line is the first line with text; case, surrounding whitespace and markdown marks
    such as **, `, # and > do not matter.
    """
    lines = reply.splitlines()
    for index, line in enumerate(lines):
        bare = re.sub(r"[*_`]", "", line).strip().lstrip("#>-+ \t")
        if not bare:
            continue
        match = STATUS.match(bare)
        if match:
            return match[1].upper(), "\n".join(lines[index + 1 :]).strip()
        break
    return None, reply.strip()


def solve(problem, llm):
    statement = problem.strip()
    author = load("author.md", MARKER)
    subagent = load("subagent.md", BRIEF_MARKER)
    # A later turn is a fresh session: the rules again (the author prompt without its STATEMENT
    # block), then tcs-prover's compaction message, which carries the statement, then its
    # continuation message, then any controller note.
    rules = author.split(MARKER)[0].rstrip().removesuffix("STATEMENT:").rstrip()
    compaction = load("compaction.md", "{statement}").replace("{statement}", statement)
    later = "\n\n".join([rules, compaction, load("continuation.md")])
    work = Path.cwd()
    replies, notes, subagents = [], [], 0
    try:
        for turn in range(1, MAX_AUTHOR_TURNS + 1):
            prompt = (
                author.replace(MARKER, statement, 1) if turn == 1 else "\n\n".join([later, *notes])
            )
            notes = []
            status, text = parse_status(llm(prompt))
            print(f"author turn {turn}: {status or 'no status line'}")
            if text:
                replies.append(text)
            if status == "COMPLETE" and text:
                (work / CANDIDATE).write_text(text + "\n", encoding="utf-8")
                return text
            # After the last author turn nobody would read a subagent's report.
            if status == "SUBAGENT" and turn < MAX_AUTHOR_TURNS:
                brief = read(work / BRIEF)
                if subagents == MAX_SUBAGENTS:
                    notes.append(NO_SUBAGENT.format(reason=SPENT))
                elif not brief:
                    notes.append(NO_SUBAGENT.format(reason=NO_BRIEF))
                else:
                    subagents += 1
                    (work / BRIEF).unlink()  # a later request needs a new brief
                    report = llm(subagent.replace(BRIEF_MARKER, brief, 1)).strip()
                    report = report or "The subagent returned no report."
                    (work / REPORT).write_text(report + "\n", encoding="utf-8")
                    print(f"subagent {subagents}: report saved to {REPORT}")
                    notes.append(REPORTED)
    except RuntimeError as error:
        # The call limit; after a failed call the episode fails whatever the harness returns.
        print(f"stopped: {error}")
    return read(work / CANDIDATE) or (replies[-1] if replies else NO_PROOF)
