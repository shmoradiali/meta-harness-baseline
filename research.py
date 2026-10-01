"""Optional paper snapshots and a plain source-access report. No retrieval framework."""

import hashlib
import json
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from runtime import ROOT, read_json, write_json

COVERAGE = (
    "Sources are proposer-reported, not verified. Web events are recorded separately; "
    "a search result does not prove a page was read. This is not a complete access audit."
)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def enabled(config):
    return bool(config["papers_dir"]) or config["web_search"] != "disabled"


def paper_hashes(config, run_dir):
    if not config["papers_dir"]:
        return {}
    root = Path(config["papers_dir"]).resolve()
    if root.is_relative_to(run_dir) or run_dir.is_relative_to(root):
        raise ValueError("Paper and run directories must be separate and non-nested")
    if not root.is_dir():
        raise ValueError(f"Paper directory not found: {root}")
    hashes = {}
    for path in sorted(root.rglob("*")):
        if path.is_file() and path.suffix.lower() in {".pdf", ".md", ".txt"}:
            if not path.resolve().is_relative_to(root):
                raise ValueError(f"Paper symlink escapes its directory: {path}")
            hashes[path.relative_to(root).as_posix()] = digest(path)
    if not hashes:
        raise ValueError("No PDF, Markdown, or text papers found")
    if any(name.lower().endswith(".pdf") for name in hashes) and not shutil.which("pdftotext"):
        raise ValueError("PDF papers require pdftotext on PATH")
    return hashes


def prepare_papers(config, hashes, run_dir):
    if not hashes:
        return
    library = run_dir / "papers"
    index = library / "index.json"
    if index.exists():
        entries = read_json(index)
        if {e["name"]: e["sha256"] for e in entries} != hashes:
            raise ValueError("Paper snapshot index changed")
        for entry in entries:
            if (
                digest(library / entry["original"]) != entry["sha256"]
                or digest(library / entry["text"]) != entry["text_sha256"]
            ):
                raise ValueError(f"Paper snapshot changed: {entry['name']}")
        return
    entries = []
    for name, expected in hashes.items():
        original, text = library / "originals" / name, library / "text" / (name + ".txt")
        original.parent.mkdir(parents=True, exist_ok=True)
        text.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(Path(config["papers_dir"]) / name, original)
        if digest(original) != expected:
            raise ValueError(f"Paper changed while copying: {name}")
        if original.suffix.lower() == ".pdf":
            converted = subprocess.run(
                [shutil.which("pdftotext"), "-layout", "-enc", "UTF-8", str(original), "-"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=True,
            ).stdout
        else:
            converted = original.read_text(encoding="utf-8-sig")
        if not converted.strip():
            raise ValueError(f"No extractable text in {name}; supply a text version")
        text.write_text(converted, encoding="utf-8")
        entries.append(
            {
                "name": name,
                "original": original.relative_to(library).as_posix(),
                "text": text.relative_to(library).as_posix(),
                "sha256": expected,
                "text_sha256": digest(text),
            }
        )
    write_json(index, entries)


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
    return (
        (ROOT / "prompts" / "research.md").read_text(encoding="utf-8")
        + f"\nLocal papers: {'papers/index.json' if config['papers_dir'] else 'disabled'}. "
        f"Hosted web search: {config['web_search']}. "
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


def finish(attempt, workspace, status):
    """Snapshot even on failure. Resume recovers sessions without a completed snapshot."""
    session = read_json(attempt / "research-session.json")
    warnings = []
    journal = Path(session["journal"])
    if journal.exists():
        shutil.copyfile(journal, attempt / "source-access.jsonl")
    sources = json_lines(attempt / "source-access.jsonl", warnings)
    web = {}
    for entry in json_lines(attempt / "stdout.jsonl", warnings):
        item = entry["record"].get("item", {})
        if isinstance(item, dict) and item.get("type") in {"web_search", "web_search_call"}:
            web[item.get("id") or str(entry["line"])] = entry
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
        lines += ["Codex-recorded web activity:"]
        lines += [json.dumps(s["record"], ensure_ascii=False) for s in entry["web_events"]]
        lines += [f"Warning: {w}" for w in entry["warnings"]]
    # Plain text deliberately avoids rendering untrusted source names as active markup.
    (run_dir / "research_sources.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
