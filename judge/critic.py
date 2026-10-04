"""The judge: tcs-prover's critic node (workflows/author_critic_cheap.yaml at cac2744), one call.

The critic reads the statement and the proof, fixes every bug it can, and rejects only for a bug it
cannot fix. Score 1 when it passes the proof (with or without fixes), 0 when it rejects it.

    python judge/critic.py --problem FILE --proof FILE --output DIR [--model --effort --timeout
                           --command --no-sandbox]
"""

import argparse
import json
import math
import os
import re
import shlex
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if __package__ in (None, ""):
    # `python judge/critic.py` puts judge/ on sys.path, not the folder that holds runtime.py.
    sys.path.insert(0, str(ROOT))

import runtime

HERE = Path(__file__).resolve().parent
PROMPTS = HERE / "prompts"
SCHEMA = json.loads((HERE / "schema.json").read_text(encoding="utf-8"))
ATTEMPTS = 2  # tcs-prover STRUCTURED_MAX_ATTEMPTS
RETRY_OUTPUT_CHARS = 12000  # tcs-prover STRUCTURED_RETRY_OUTPUT_CHARS
UNUSABLE = (
    "The critic did not return its decision in usable form; re-check the whole proof for gaps "
    "before resubmitting."
)
EFFORTS = ("low", "medium", "high", "xhigh", "max")
DEFAULTS = {
    "command": ["codex"],
    "model": "gpt-6.1-sol",
    "effort": "max",
    "reasoning_summary": "auto",
    "timeout_seconds": 3600,
    "web_search": "live",
}
PLACEHOLDER = re.compile(r"\{(instructions|statement|solution)\}")


def render_prompt(statement, proof):
    """critic_input.md with {instructions}, {statement} and {solution} filled in.

    One pass, like tcs-prover's render_template: inserted text is never searched for placeholders,
    so braces in a statement or proof (even a literal "{solution}") stay as written.
    """
    values = {
        # tcs-prover's _instructions strips each instruction prompt.
        "instructions": (PROMPTS / "critic.md").read_text(encoding="utf-8").strip(),
        "statement": statement,
        "solution": proof,
    }
    template = (PROMPTS / "critic_input.md").read_text(encoding="utf-8")
    return PLACEHOLDER.sub(lambda match: values[match.group(1)], template)


def retry_prompt(prompt, raw):
    """tcs-prover's structured_retry_prompt: one recovery after an empty or invalid answer."""
    previous = raw.strip()
    if not previous:
        previous = "(empty: the previous attempt produced no final message)"
    elif len(previous) > RETRY_OUTPUT_CHARS:
        half = RETRY_OUTPUT_CHARS // 2
        previous = (
            previous[:half] + "\n...[middle of previous output omitted]...\n" + previous[-half:]
        )
    schema = json.dumps(SCHEMA, ensure_ascii=False, sort_keys=True)
    return (
        f"{prompt}\n\nSTRUCTURED OUTPUT RECOVERY RETRY\n"
        "The previous attempt did not produce one valid final JSON object. "
        "Do not discuss the formatting failure or return a placeholder. "
        "Re-evaluate the task, using web search if needed, and return the "
        "complete substantive answer as exactly one JSON object matching this "
        f"schema:\n{schema}\n\nPREVIOUS INVALID OUTPUT:\n{previous}"
    )


def normalized_text(value):
    """tcs-prover's normalized_text: LF line ends, no trailing spaces, no outer blank lines."""
    lines = str(value).replace("\r\n", "\n").replace("\r", "\n").split("\n")
    lines = [line.rstrip() for line in lines]
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines)


def decoded_json_object(raw):
    """tcs-prover's decoded_json_object: the answer's JSON object, or the last complete one in it."""
    value = raw.strip()
    if not value:
        raise ValueError("The model completed without a final structured response.")
    if value.startswith("```") and value.endswith("```"):
        lines = value.splitlines()
        if len(lines) >= 3:
            value = "\n".join(lines[1:-1]).strip()
    try:
        result = json.loads(value)
    except json.JSONDecodeError:
        pass
    else:
        if not isinstance(result, dict):
            raise TypeError("The model returned a structured value that is not an object.")
        return result
    decoder, objects, offset = json.JSONDecoder(), [], 0
    while (start := value.find("{", offset)) >= 0:
        try:
            candidate, length = decoder.raw_decode(value[start:])
        except json.JSONDecodeError:
            offset = start + 1
            continue
        if isinstance(candidate, dict):
            objects.append(candidate)
        offset = start + max(length, 1)
    if objects:
        return objects[-1]
    raise ValueError("The model returned malformed structured JSON.")


def checked(answer):
    """Hold the answer to schema.json: exactly its four string fields, enums respected."""
    extra = sorted(set(answer) - set(SCHEMA["properties"]))
    if extra:
        raise ValueError(f"Structured output contains unsupported properties: {extra}")
    for name in SCHEMA["required"]:
        if name not in answer:
            raise ValueError(f"Structured output field $.{name} is missing")
    for name, rule in SCHEMA["properties"].items():
        if not isinstance(answer[name], str):
            raise TypeError(f"Structured output field $.{name} is not a string")
        if "enum" in rule and answer[name] not in rule["enum"]:
            raise ValueError(f"Structured output field $.{name} is not one of {rule['enum']}")
    return answer


def normalize(answer, proof):
    """The critic node's `normalize`, applied as tcs-prover's runner applies it.

    The four expressions run in YAML order (edits, verdict, bugs, solution) and each reads the
    values the earlier ones already normalized. `result` is the answer, `state.solution` the proof.
    """
    result, strip = dict(answer), str.strip
    result["edits"] = (
        "none"
        if result["verdict"] == "reject"
        or normalized_text(result["solution"]) == normalized_text(proof)
        else (
            "applied"
            if result["edits"] == "applied"
            or (
                strip(result["solution"])
                and len(strip(result["solution"])) >= 0.9 * len(strip(proof))
                and len(strip(result["solution"])) + 200 >= len(strip(proof))
            )
            else "none"
        )
    )
    result["verdict"] = (
        "reject"
        if result["verdict"] == "pass"
        and result["edits"] == "applied"
        and len(strip(result["solution"])) < 0.5 * len(strip(proof))
        else result["verdict"]
    )
    result["bugs"] = (
        ""
        if result["verdict"] == "pass"
        else (result["bugs"] if strip(result["bugs"]) else UNUSABLE)
    )
    result["solution"] = (
        "" if result["verdict"] == "reject" or result["edits"] == "none" else result["solution"]
    )
    return result


def category(report):
    if report["verdict"] != "pass":
        return "REJECT"
    return "PASS_WITH_FIX" if report["edits"] == "applied" else "PASS"


def review(statement, proof, directory, settings, *, sandbox=True, cancel_event=None):
    """Judge one proof; write directory/result.json and return it.

    settings is the workflow's judge section. A second attempt, with tcs-prover's recovery prompt,
    follows only an unusable first answer or a failed first call; two failures raise
    runtime.InfrastructureError (the proof stays unscored).
    """
    # tcs-prover keeps the statement, and in a critic-only job the proof, stripped (its text()).
    statement, proof = statement.strip(), proof.strip()
    if not statement or not proof:
        raise ValueError("The judge needs a nonempty statement and proof")
    directory = Path(directory).resolve()
    if (directory / "result.json").exists() or any(directory.glob("attempt-*")):
        raise ValueError(f"Judge folder already holds a review: {directory}")
    workspace = directory / "scratch"
    workspace.mkdir(parents=True, exist_ok=True)
    runtime.write_json(directory / "schema.json", SCHEMA)
    profile = {**DEFAULTS, **settings}
    prompt = render_prompt(statement, proof)
    raw, failures = "", []
    for attempt in range(1, ATTEMPTS + 1):
        if cancel_event is not None and cancel_event.is_set():
            raise runtime.InfrastructureError("Evaluation cancelled")
        call = directory / f"attempt-{attempt}"
        call.mkdir()
        # Each attempt folder is a complete record, including the schema its call enforced.
        runtime.write_json(call / "schema.json", SCHEMA)
        try:
            raw = runtime.codex_call(
                profile,
                prompt if attempt == 1 else retry_prompt(prompt, raw),
                call,
                workspace,
                role="judge",
                access=runtime.Access() if sandbox else None,
                output_schema=call / "schema.json",
                cancel_event=cancel_event,
            )
        except runtime.InfrastructureError as error:
            # A timeout or CLI failure: retry with no previous output, as tcs-prover does.
            raw = ""
            failures.append({"attempt": attempt, "error": str(error)})
            continue
        try:
            report = normalize(checked(decoded_json_object(raw)), proof)
        except (TypeError, ValueError) as error:
            failures.append({"attempt": attempt, "error": str(error)})
            continue
        result = {
            "score": 1 if report["verdict"] == "pass" else 0,
            "category": category(report),
            "verdict": report["verdict"],
            "edits": report["edits"],
            "bugs": report["bugs"],
            # The fixed proof as tcs-prover adopts it (stripped); empty unless PASS_WITH_FIX.
            "solution": report["solution"].strip(),
            "attempts": attempt,
            "model": profile["model"],
            "effort": profile["effort"],
            "failed_attempts": failures,
        }
        runtime.write_json(directory / "result.json", result)
        return result
    message = "; ".join(f"attempt {f['attempt']}: {f['error']}" for f in failures)
    runtime.write_json(
        directory / "error.json",
        {"type": "InfrastructureError", "error": message, "failed_attempts": failures},
    )
    raise runtime.InfrastructureError(f"The judge failed twice; see {directory}. {message}")


def command_argument(value):
    """A JSON list (exact argv) or a shell-style string."""
    command = json.loads(value) if value.lstrip().startswith("[") else shlex.split(value)
    if not command or not all(isinstance(part, str) and part for part in command):
        raise argparse.ArgumentTypeError("expected a command such as codex or a JSON list")
    if os.sep in command[0] or "/" in command[0]:
        # The call runs inside the judge folder, so a relative program path would move. No
        # resolve(): a virtual environment's python is a symlink that must stay as named.
        command[0] = os.path.abspath(command[0])
    return command


def seconds(value):
    number = float(value)
    if not math.isfinite(number) or number < 0:
        raise argparse.ArgumentTypeError("expected a number of seconds >= 0")
    return int(number) if number.is_integer() else number


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Judge one proof with tcs-prover's critic: score 1 if it passes (with or "
        "without fixes), 0 if it is rejected. Prints the result JSON."
    )
    parser.add_argument("--problem", required=True, type=Path, help="problem statement file")
    parser.add_argument("--proof", required=True, type=Path, help="proof file to judge")
    parser.add_argument(
        "--output", required=True, type=Path, help="new folder for result.json and call records"
    )
    parser.add_argument("--model", default=DEFAULTS["model"])
    parser.add_argument("--effort", default=DEFAULTS["effort"], choices=EFFORTS)
    parser.add_argument(
        "--timeout",
        type=seconds,
        default=DEFAULTS["timeout_seconds"],
        help="seconds per attempt; 0 = unlimited (default %(default)s)",
    )
    parser.add_argument(
        "--command",
        type=command_argument,
        default=DEFAULTS["command"],
        help="Codex command, a shell-style string or a JSON list (default codex)",
    )
    parser.add_argument(
        "--no-sandbox", action="store_true", help="run Codex without the read-only judge profile"
    )
    args = parser.parse_args(argv)
    if shutil.which(args.command[0]) is None:
        parser.error(f"{args.command[0]} is not on PATH")
    settings = {
        **DEFAULTS,
        "command": args.command,
        "model": args.model,
        "effort": args.effort,
        "timeout_seconds": args.timeout,
    }
    try:
        result = review(
            args.problem.read_text(encoding="utf-8-sig"),
            args.proof.read_text(encoding="utf-8-sig"),
            args.output,
            settings,
            sandbox=not args.no_sandbox,
        )
    except KeyboardInterrupt:
        print("Stopped.", file=sys.stderr)
        return 130
    except (OSError, ValueError, runtime.InfrastructureError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
