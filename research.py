"""The proposer's research library and a plain source-access report. No retrieval framework."""

import hashlib
import json
import shutil
from datetime import UTC, datetime
from pathlib import Path

from runtime import ROOT, read_json, write_json

WEB_TOOLS = {
    "WebSearch": "web_search",
    "WebFetch": "web_fetch",
    "web_search": "web_search",  # a hosted search, shown as a server_tool_use block
    "web_fetch": "web_fetch",
}
RESULT_CLIP = 2000  # characters of a tool result kept in the report
COVERAGE = (
    "Sources are proposer-reported, not verified. Web events are recorded separately; "
    "a search result does not prove a page was read. This is not a complete access audit."
)
INDEX = """# Research library

Ranked sources for building proof-writing harnesses: papers and open-source designs on proof
search, verification and critique, model diversity, and cost- and time-efficient reasoning.
Highest confidence first. One note per source in notes/<slug>.md; read the relevant notes
before building.

Confidence rubric: the sum of five parts, from 0 to 1: strength of evidence (a controlled
comparison with numbers 0.35; anecdote or claims only 0.1), relevance to research-level
natural-language proofs (0.25), independence, peer review or replication (0.15), recency and
model generation (0.1), open code or exact protocol (0.15). Bands: high at 0.60 or more, medium
0.45-0.59, low below 0.45. Write the confidence as "0.62 high"; insert a new row at its rank and
renumber; when a harness tests an idea, add the result to the evidence cell and rescore.

| rank | confidence | title | link | topics | key idea | evidence | how to apply | note |
|---|---|---|---|---|---|---|---|---|
"""


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def enabled(config):
    return bool(config["papers_dir"]) or config["web_search"] != "disabled"


def prepare_library(config):
    """Create the papers folder with a starter INDEX.md; an existing library is left as it is.

    The library grows during a run, so it is not part of the run's identity.
    """
    if not config["papers_dir"]:
        return None
    library = Path(config["papers_dir"])
    if library.exists() and not library.is_dir():
        raise ValueError(f"proposer.papers_dir is not a folder: {library}")
    (library / "notes").mkdir(parents=True, exist_ok=True)
    index = library / "INDEX.md"
    if not index.exists():
        index.write_text(INDEX, encoding="utf-8")
    return library


def begin(attempt, workspace, config):
    journal = workspace / "source_access" / f"{attempt.parent.name}-{attempt.name}.jsonl"
    journal.parent.mkdir(exist_ok=True)
    journal.touch(exist_ok=False)
    notes = workspace / "research.md"
    if not notes.exists():
        notes.write_text("# Research notes\n", encoding="utf-8")
    write_json(
        attempt / "research-session.json",
        {
            "journal": str(journal),
            "started_at": datetime.now(UTC).isoformat(),
        },
    )
    library = (
        f"{config['papers_dir']} (index: {Path(config['papers_dir']) / 'INDEX.md'}; "
        "notes go in its notes/ folder)"
        if config["papers_dir"]
        else "disabled"
    )
    return (
        (ROOT / "prompts" / "research.md").read_text(encoding="utf-8")
        + f"\nResearch library: {library}. "
        f"Hosted web search: {config['web_search']}. "
        f"Shell network access: {'on' if config.get('network') else 'off'}. "
        f"This proposal's journal: {journal.relative_to(workspace).as_posix()}.\n"
    )


def json_lines(path, warnings):
    if not path.exists():
        warnings.append(f"Missing {path.name}")
        return []
    values = []
    for line, text in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        if not text.strip():
            continue
        try:
            value = json.loads(text)
            if not isinstance(value, dict):
                raise TypeError("not an object")
            values.append({"line": line, "record": value})
        except (ValueError, TypeError):
            warnings.append(f"Malformed {path.name} line {line}; raw file retained")
    return values


def web_events(entries):
    """Web activity in a proposal's event stream: Codex web_search items, or the WebSearch and
    WebFetch tool calls of Claude Code (sub-agents' included), each with its input and, once the
    matching tool_result arrives, a clipped result."""
    web, calls = {}, {}
    for entry in entries:
        record = entry["record"]
        item = record.get("item", {})
        if isinstance(item, dict) and item.get("type") in {"web_search", "web_search_call"}:
            web[item.get("id") or str(entry["line"])] = entry
        message = record.get("message")
        if record.get("type") not in {"assistant", "user"} or not isinstance(message, dict):
            continue
        blocks = message.get("content")
        for block in blocks if isinstance(blocks, list) else []:
            if not isinstance(block, dict):
                continue
            if (
                block.get("type") in {"tool_use", "server_tool_use"}
                and block.get("name") in WEB_TOOLS
            ):
                key = block.get("id") or str(entry["line"])
                if key in calls:
                    # A repeated snapshot of the same call: keep the first line, take the
                    # fuller input.
                    if block.get("input"):
                        calls[key]["record"]["input"] = block["input"]
                    continue
                web[key] = calls[key] = {
                    "line": entry["line"],
                    "record": {
                        "type": WEB_TOOLS[block["name"]],
                        "tool": block["name"],
                        "id": block.get("id"),
                        "input": block.get("input"),
                        "sub_agent": bool(record.get("parent_tool_use_id")),
                    },
                }
            elif (
                block.get("type") in {"tool_result", "web_search_tool_result"}
                and block.get("tool_use_id") in calls
            ):
                content = block.get("content")
                if isinstance(content, list):
                    content = " ".join(
                        part.get("text", "") for part in content if isinstance(part, dict)
                    )
                if isinstance(content, str):
                    calls[block["tool_use_id"]]["record"]["result"] = content[:RESULT_CLIP]
    return web


def finish(attempt, workspace, status):
    """Snapshot even on failure. Resume recovers sessions without a completed snapshot."""
    session = read_json(attempt / "research-session.json")
    warnings = []
    journal = Path(session["journal"])
    if journal.exists():
        shutil.copyfile(journal, attempt / "source-access.jsonl")
    sources = json_lines(attempt / "source-access.jsonl", warnings)
    web = web_events(json_lines(attempt / "stdout.jsonl", warnings))
    if (workspace / "research.md").exists():
        shutil.copyfile(workspace / "research.md", attempt / "research.md")
    write_json(
        attempt / "research-sources.json",
        {
            "attempt": str(attempt),
            "status": status,
            "started_at": session["started_at"],
            "reported_sources": sources,
            "web_events": list(web.values()),
            "warnings": warnings,
        },
    )


def report(run_dir, workspace, candidates=None):
    reports = []
    if candidates is None:
        candidates = []
        identity = read_json(run_dir / "run.json")
        memory = Path(identity["identity"]["config"]["storage"]["memory_dir"])
        for pointer in sorted((run_dir / "rounds").glob("*.json")):
            candidates.append(memory / read_json(pointer)["harness"])
    sessions = [p for c in candidates for p in c.glob("proposal-*/research-session.json")]
    for session in sorted(sessions):
        path = session.parent / "research-sources.json"
        if not path.exists():
            finish(session.parent, workspace, "interrupted")
        reports.append(read_json(path))
    write_json(run_dir / "research_sources.json", {"coverage": COVERAGE, "proposals": reports})
    lines = ["Research sources", COVERAGE]
    for entry in reports:
        lines += ["", f"{entry['attempt']} — {entry['status']}", "Proposer-reported sources:"]
        lines += [json.dumps(s["record"], ensure_ascii=False) for s in entry["reported_sources"]]
        lines += ["Recorded web activity (the proposer's CLI events):"]
        lines += [json.dumps(s["record"], ensure_ascii=False) for s in entry["web_events"]]
        lines += [f"Warning: {w}" for w in entry["warnings"]]
    # Plain text deliberately avoids rendering untrusted source names as active markup.
    (run_dir / "research_sources.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
