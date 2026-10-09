"""The command line of the meta-harness runner (SPEC_v2 5.8). It reads a workflow file and runs one
of its flows; everything a flow does is written in that file.

    run.py check  --config F [--json]          no model call, no write: the warnings, each flow's
                                               dry walk, its records' state and what Continue does
    run.py FLOW   --config F [--pause-after N] [--new]
                                               start or continue the flow FLOW of the file (search,
                                               research, ...): --pause-after N pauses once round N
                                               is over; --new starts a new session of a flow that
                                               keeps one folder per session
    run.py render --config F --text NAME [--values JSON]
                                               a text of the file with its {placeholders} filled

Exit codes: 0 finished, paused or blocked (the console says why and how to continue); 1 the file
cannot be read as YAML, another run.py works in the same records folder, or an unexpected error;
2 a wrong command line (a FLOW or a text the file does not have); 130 a second Ctrl+C.
"""

import argparse
import json
import shlex
import sys
from pathlib import Path

import engine
import steps
import workflow

ROOT = Path(__file__).resolve().parent.parent  # the repository: this file is in runner/


def note(text):
    print(f"Note: {text}", file=sys.stderr, flush=True)


def load(path, json_output=False):
    """The workflow file and its warnings (load and check); None when it cannot be read."""
    try:
        loaded, notes = workflow.load(path)
    except workflow.ParseError as error:
        if json_output:
            found = {"line": error.line, "column": error.column, "message": error.message}
            print(json.dumps({"ok": False, "error": found}))
        print(f"{error.path}:{error.line}:{error.column}: {error.message}", file=sys.stderr)
        return None, []
    except OSError as error:
        if json_output:
            found = {"line": None, "column": None, "message": str(error)}
            print(json.dumps({"ok": False, "error": found}))
        print(f"Cannot read {path}: {error}", file=sys.stderr)
        return None, []
    notes = list(notes) + list(workflow.check(loaded))
    unique, seen = [], set()
    for found in notes:
        key = (found.text, found.where, found.line)
        if key not in seen:
            seen.add(key)
            unique.append(found)
    return loaded, unique


def print_check(result):
    """`run.py check` in words."""
    print(f"Workflow: {result['workflow']} (version {result['version']})")
    warnings = result["warnings"]
    print(f"Warnings: {len(warnings)}")
    for warning in warnings:
        place = warning.get("where") or ""
        if warning.get("line"):
            place = f"line {warning['line']}" + (f", {place}" if place else "")
        print(f"Warning: {warning['text']}" + (f" ({place})" if place else ""))
    if result["changed_since_last_start"]:
        print("Note: the workflow file changed since the last start:")
        for line in result["changed_since_last_start"]:
            print(f"  {line}")
    for name, flow in result["flows"].items():
        print(f"Flow {name}: {flow['summary'] or '(no node)'}")
        if flow["records"]:
            each = " (a new folder per session)" if flow["new_folder_each_start"] else ""
            print(f"  records: {engine.shown_path(flow['records'])}{each}")
        for step, items in (flow.get("items") or {}).items():
            print(f"  {step}: {items['count']} items now ({items['formula']})")
        if flow["status"]:
            print(f"  {flow['status']}")
    if result.get("defaults"):
        print(f"Defaults used ({len(result['defaults'])} values the file does not give):")
        for line in result["defaults"]:
            print(f"  {line}")
    print("No model call was made: authentication, model access and web search are NOT tested.")


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="run.py", description="Run a flow of a workflow file (README.md, 'Quick start')."
    )
    parser.add_argument("command", metavar="check|render|FLOW", help="check, render, or a flow of the file")
    parser.add_argument("--config", type=Path, default=ROOT / "workflows" / "workflow.yaml")
    parser.add_argument("--json", action="store_true", help="check: print JSON (the web UI reads it)")
    parser.add_argument(
        "--pause-after", type=int, metavar="N", help="pause once round N is over (a flow with rounds)"
    )
    parser.add_argument(
        "--new", action="store_true", help="start a new session (a flow with new_folder_each_start)"
    )
    parser.add_argument("--text", metavar="NAME", help="render: the text (texts.NAME)")
    parser.add_argument("--values", metavar="JSON", default="{}", help="render: the values, as JSON")
    parser.add_argument("--resume", action="store_true", help=argparse.SUPPRESS)  # old habits
    args = parser.parse_args(argv)
    if args.resume:
        note("--resume is no longer needed: the same command starts or continues a flow")

    loaded, notes = load(args.config, json_output=args.command == "check" and args.json)
    if loaded is None:
        return 1

    if args.command == "check":
        result = engine.check(loaded, notes)
        result["defaults"] = [
            f"{path} = {json.dumps(value) if not isinstance(value, str) else value}"
            for path, value in workflow.defaults_used(loaded)
        ]
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        else:
            print_check(result)
        return 0

    if args.command == "render":
        name = (args.text or "").removeprefix("texts.")
        if name not in loaded.texts:
            missing = loaded.sections.get("texts", {}).get(name)
            if isinstance(missing, workflow.Missing):  # a prompt file that cannot be read
                parser.error(f"--text: {missing.reason}")
            parser.error(f"--text: the file has no text {name!r} (texts: {', '.join(loaded.texts)})")
        try:
            values = json.loads(args.values)
        except ValueError as error:
            parser.error(f"--values is not JSON: {error}")
        if not isinstance(values, dict):
            parser.error("--values must be a JSON object")
        sys.stdout.buffer.write(workflow.render(loaded.texts[name], values).encode("utf-8"))
        sys.stdout.flush()
        return 0

    flow = args.command
    if flow not in (loaded.flows or {}):
        flows = ", ".join(loaded.flows or {})
        parser.error(f"the file has no flow {flow!r} (its flows: {flows}; or check, render)")
    spec = loaded.flows[flow]
    if args.pause_after is not None and not engine.round_variable(spec):
        note(f"--pause-after is ignored: the flow {flow} has no rounds")
        args.pause_after = None
    elif args.pause_after is not None:
        note(
            f"the flow pauses at the first round boundary at or after round {args.pause_after} "
            "(for a round already over: at the next boundary)"
        )
    if args.new and not spec.get("new_folder_each_start"):
        note(f"--new is ignored: the flow {flow} keeps one records folder")
        args.new = False
    try:
        with engine.stop_on_signals():
            result = engine.run(loaded, flow, pause_after=args.pause_after, new=args.new, notes=notes)
    except engine.Locked as error:
        print(error, file=sys.stderr, flush=True)
        return 1
    except (workflow.FormulaError, steps.Blocked) as error:
        # Only the records folder is worked out before the lock: without it nothing can be kept.
        words = getattr(error, "message", None) or str(error)
        print(f"Cannot start the flow {flow}: its records folder: {words}", file=sys.stderr, flush=True)
        return 1
    except KeyboardInterrupt:
        print(
            "Stopped at once (a second Ctrl+C). What was saved stays; Continue goes on from there.",
            file=sys.stderr,
            flush=True,
        )
        return 130
    if result["state"] == "paused":
        command = f"run.py {flow} --config {shlex.quote(str(args.config))}"
        print(f"To continue: {command} (or Continue in the web UI).", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
