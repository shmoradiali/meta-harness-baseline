#!/usr/bin/env python3
"""Offline check of the request this harness makes Codex send (no model call, no network).

It runs harness.py (beside this file) on a problem against the real Codex CLI and a local mock
Responses server: a custom provider at http://127.0.0.1:<port>/v1 with a dummy key, one canned
answer, a private CODEX_HOME, and (unless --no-isolation) a network namespace of its own
(`bwrap --unshare-net`). As the evaluator lays a run out, the harness works in work/ and gets its
problem and output in io/ beside it. It records every request and checks the first one: the one-line
instructions, exactly one user message equal to the harness's message, the tools exec_command and
write_stdin, reasoning {effort, summary auto}, no text.verbosity, parallel_tool_calls true; and the
context window Codex counts in its session (model_context_window), which must be the one the
harness's selected account metadata puts in effect (model_context_window, of which Codex counts
effective_context_window_percent).

Every check passes with or without the evaluator: the harness's own settings leave out the
permissions text, the environment context and the request_user_input tool. With --runner DIR
--workflow FILE it launches Codex as the evaluator would (DIR/cli_episode.py, CliEpisode.command:
the workflow's runner.codex_settings, the base model's fixed settings and the evaluator's own) and
also reports whether DIR/cli_policy.py accepts the harness's arguments; the mock provider then
replaces the evaluator's. Run it with a Python that has the runner's dependencies.
"""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
PROBLEM = ("Let $n$ be the least positive integer with $n^2 \\equiv 1 \\pmod{8}$ and $n > 1$. "
           "Find $n$.\n")
ANSWER = "The least such integer is $n=3$, so the answer is $\\boxed{3}$."
KEY = "MH_PROBE_API_KEY"


def sse(events):
    return "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events)


def reply(number):
    """One canned response: an assistant message with the answer, then completion with usage."""
    ident = f"resp_probe_{number}"
    return sse([
        {"type": "response.created", "response": {"id": ident}},
        {"type": "response.output_item.done", "output_index": 0, "item": {
            "type": "message", "role": "assistant", "id": f"msg_probe_{number}",
            "content": [{"type": "output_text", "text": ANSWER, "annotations": []}]}},
        {"type": "response.completed", "response": {"id": ident, "usage": {
            "input_tokens": 100, "input_tokens_details": {"cached_tokens": 0},
            "output_tokens": 20, "output_tokens_details": {"reasoning_tokens": 10},
            "total_tokens": 120}}},
    ])


def serve(log):
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            try:
                parsed = json.loads(body)
            except ValueError:
                parsed = body.decode("utf-8", "replace")
            headers = {k: ("<redacted>" if k.lower() == "authorization" else v)
                       for k, v in self.headers.items()}
            log.append({"method": "POST", "path": self.path, "headers": headers, "body": parsed})
            if not self.path.rstrip("/").endswith("/responses"):
                self.send_error(404)
                return
            data = reply(len(log)).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            log.append({"method": "GET", "path": self.path})
            self.send_error(404)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def wrap(argv):
    """Stand in for `codex` in the harness: launch the real Codex with the probe's provider."""
    config = json.loads(Path(os.environ["MH_PROBE_CONFIG"]).read_text(encoding="utf-8"))
    note = {"argv": argv, "cwd": os.getcwd()}
    try:
        command = launch(config, argv, note)
    except Exception as error:  # reported in the record, as the evaluator's refusal would be
        note["error"] = f"{type(error).__name__}: {error}"
        command = None
    with Path(config["record"]).open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(note) + "\n")
    if command is None:
        raise SystemExit(78)
    environment = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": config["home"],
                   "CODEX_HOME": config["home"], "TMPDIR": config["temp"], "LANG": "C.UTF-8",
                   KEY: "probe-dummy-key"}
    os.execve(command[0], command, environment)


def launch(config, argv, note):
    """The real Codex command for the harness's argv: the evaluator's when the runner is given."""
    cwd = Path.cwd()
    boundary = argv.index("--") if "--" in argv else len(argv)
    if config.get("runner"):
        sys.path.insert(0, config["runner"])
        import cli_episode
        import cli_policy
        import engine
        import workflow
        loaded, _ = workflow.load(Path(config["workflow"]))
        engine.configure_runtime(loaded)
        model = {**loaded.models[config["model_name"]], "name": config["model_name"],
                 "model_provider": "openai"}
        try:
            cli_policy.FixedPolicy(model).validate_argv(list(argv), cwd, Path(config["work"]),
                                                        io=Path(config["io"]))
            note["policy"] = "accepted"
        except ValueError as error:
            note["policy"] = f"refused: {error}"
        episode = cli_episode.CliEpisode.__new__(cli_episode.CliEpisode)
        # What CliEpisode.command reads, without the namespace of a work_mount (the request is the
        # same: the model is told no folder).
        episode.__dict__.update(
            model=model, work=Path(config["work"]), io=Path(config["io"]),
            temp=Path(config["temp"]), network=False,
            parallel=1, sandbox=False, policy=cli_policy.FixedPolicy(model, 1),
            home=Path(config["home"]), work_mount=None, bwrap=None,
            cli_environment=SimpleNamespace(command=[config["codex"]], provider="openai"))
        command, _ = cli_episode.CliEpisode.command(episode, list(argv), cwd, Path(config["temp"]),
                                                    transport="exec")
        boundary = len(command) - 1 - command[::-1].index("--")
    else:
        command = [config["codex"], *argv]
        boundary += 1
    # The mock provider comes last before the prompt: Codex keeps the last value of a -c key.
    command = [*command[:boundary], *config["provider"], *command[boundary:]]
    note["command"] = command
    return command


def checks(request, message, effort, instructions, model=None):
    body = request.get("body") if isinstance(request.get("body"), dict) else {}
    tools = [tool.get("name") for tool in body.get("tools") or []]
    items = [{key: value for key, value in item.items() if key != "id"}  # Codex's own item ids
             for item in body.get("input") or [] if isinstance(item, dict)]
    expected_input = [{"type": "message", "role": "user",
                       "content": [{"type": "input_text", "text": message}]}]
    found = {
        "instructions are the one line": body.get("instructions") == instructions,
        "input is exactly one user message, the message": items == expected_input
                                                           and len(body["input"]) == 1,
        "tools are exec_command and write_stdin": tools == ["exec_command", "write_stdin"],
        "reasoning is {effort, summary auto}": body.get("reasoning") == {"effort": effort,
                                                                         "summary": "auto"},
        "no text.verbosity": "verbosity" not in (body.get("text") or {}),
        "parallel_tool_calls is true": body.get("parallel_tool_calls") is True,
    }
    if model is not None:
        found["the request uses the selected model"] = body.get("model") == model
    return found


def counted_window(home):
    """The context window Codex counted for the session (the model_context_window of the first
    task_started event in the session files of its home), or None."""
    for path in sorted((home / "sessions").rglob("*.jsonl")):
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            payload = event.get("payload") if isinstance(event, dict) else None
            if isinstance(payload, dict) and payload.get("type") == "task_started":
                return payload.get("model_context_window")
    return None


def expected_window(harness, catalog):
    """The context window the harness's settings put in effect: its model_context_window, at most
    its catalog's max_context_window, of which Codex counts effective_context_window_percent."""
    entry = catalog["models"][0]
    window = harness.context_window(catalog)
    return window * entry["effective_context_window_percent"] // 100


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--codex", default="codex", help="the real Codex CLI (default: on PATH)")
    parser.add_argument("--model", help="defaults to the workflow's selected base model")
    parser.add_argument("--reasoning-effort", help="defaults to the workflow's base-model effort")
    parser.add_argument("--model-catalog", help="public model metadata for a standalone probe")
    parser.add_argument("--problem", help="a problem file (default: a short sample problem)")
    parser.add_argument("--runner", help="the evaluator's runner folder")
    parser.add_argument("--workflow", help="the workflow file whose settings the evaluator applies")
    parser.add_argument("--base-model", default="base_model", help="its base model's name")
    parser.add_argument("--out", help="write the full record (requests, commands, checks) here")
    parser.add_argument("--no-isolation", action="store_true",
                        help="run without a network namespace of its own (bwrap --unshare-net)")
    if argv is None and sys.argv[1:2] == ["--wrap"]:
        wrap(sys.argv[2:])
        return 0
    args = parser.parse_args(argv)
    if bool(args.runner) != bool(args.workflow):
        parser.error("--runner and --workflow go together")
    selected, resolved = None, None
    if args.workflow:
        sys.path.insert(0, str(Path(args.runner).resolve()))
        import cli_environment
        import workflow
        loaded, _ = workflow.load(Path(args.workflow))
        selected = loaded.models[args.base_model]
        args.model = args.model or selected["model"]
        args.reasoning_effort = args.reasoning_effort or selected["effort"]
        resolved = cli_environment.resolve(selected)
    if not args.model or not args.reasoning_effort:
        parser.error("--model and --reasoning-effort are required without --workflow")
    codex = shutil.which(args.codex)
    if codex is None:
        parser.error(f"Codex not found: {args.codex}")
    if not args.no_isolation and os.environ.get("MH_PROBE_ISOLATED") != "1":
        bwrap = shutil.which("bwrap")
        if bwrap is None:
            parser.error("bwrap not found (or run with --no-isolation)")
        command = [bwrap, "--unshare-net", "--dev-bind", "/", "/", "--", sys.executable, "-I",
                   str(Path(__file__).resolve()), *(sys.argv[1:] if argv is None else argv)]
        os.execve(bwrap, command, {**os.environ, "MH_PROBE_ISOLATED": "1"})
    sys.dont_write_bytecode = True  # leave the harness's folder as it is
    spec = importlib.util.spec_from_file_location("probed_harness", HERE / "harness.py")
    harness = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(harness)
    # One attempt: a failure is reported, not retried (in the same session or a fresh one).
    harness.Run.next_attempt = lambda run: run.fail("the probe makes one attempt")
    log = []
    server = serve(log)
    with tempfile.TemporaryDirectory(prefix="request-probe-") as folder:
        folder = Path(folder).resolve()
        work, io, home, temp = (folder / "work", folder / "io", folder / "codex-home",
                                folder / "tmp")
        for path in (work, io, home, temp):
            path.mkdir()
        problem = io / "problem.md"
        problem.write_bytes(Path(args.problem).read_bytes() if args.problem else PROBLEM.encode())
        if args.model_catalog:
            os.environ["MH_MODEL_CATALOG"] = str(Path(args.model_catalog).resolve())
        elif selected is not None:
            metadata = resolved.model_metadata({**selected, "model": args.model})
            catalog = io / "model-catalog.json"
            catalog.write_text(json.dumps({"models": [metadata] if metadata else []}), encoding="utf-8")
            os.environ["MH_MODEL_CATALOG"] = str(catalog)
        config = {"codex": codex, "home": str(home), "work": str(work), "io": str(io),
                  "temp": str(temp),
                  "record": str(folder / "commands.jsonl"), "model_name": args.base_model,
                  "runner": args.runner and str(Path(args.runner).resolve()),
                  "workflow": args.workflow and str(Path(args.workflow).resolve()),
                  "provider": ["-c", 'model_provider="mh_probe"',
                               "-c", 'model_providers.mh_probe.name="probe"',
                               "-c", f'model_providers.mh_probe.base_url='
                                     f'"http://127.0.0.1:{server.server_address[1]}/v1"',
                               "-c", 'model_providers.mh_probe.wire_api="responses"',
                               "-c", f'model_providers.mh_probe.env_key="{KEY}"']}
        (folder / "config.json").write_text(json.dumps(config), encoding="utf-8")
        wrapper = folder / "codex"
        wrapper.write_text(f'#!/bin/sh\nexec "{sys.executable}" -I "{Path(__file__).resolve()}" '
                           f'--wrap "$@"\n', encoding="utf-8")
        wrapper.chmod(0o755)
        os.environ["MH_PROBE_CONFIG"] = str(folder / "config.json")
        output = io / "ANSWER.md"
        before = os.getcwd()
        os.chdir(work)  # the harness starts in its working folder, as the evaluator starts it
        try:
            code = harness.main(["--problem", str(problem), "--output", str(output),
                                 "--model", args.model, "--reasoning-effort", args.reasoning_effort,
                                 "--codex", str(wrapper)])
        finally:
            os.chdir(before)
        server.shutdown()
        kept = io / ".ANSWER.md.harness"

        def text(path):
            return path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""

        state = json.loads(text(kept / "state.json"))
        commands = [json.loads(line) for line in text(folder / "commands.jsonl").splitlines()]
        found = checks(log[0], state["message"], args.reasoning_effort,
                       harness.INSTRUCTIONS, args.model) if log else {"a request was made": False}
        window = expected_window(harness, json.loads(text(kept / "catalog.json")))
        found[f"the context window in effect is {window:,}"] = counted_window(home) == window
        found["the harness exited 0"] = code == 0
        found["the output is the answer"] = output.is_file() and output.read_text(
            encoding="utf-8") == harness.final_answer(ANSWER)
        if args.runner:
            found["the policy accepts the harness's arguments"] = bool(commands) and all(
                command.get("policy") == "accepted" for command in commands)
        record = {"checks": found, "requests": log, "commands": commands,
                  "events": text(kept / "events.jsonl").splitlines(),
                  "stderr": text(kept / "stderr.log")}
    if args.out:
        Path(args.out).write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n",
                                  encoding="utf-8")
    body = log[0]["body"] if log and isinstance(log[0].get("body"), dict) else {}
    print(json.dumps({"checks": found, "requests": [(x["method"], x["path"]) for x in log],
                      "request keys": sorted(body),
                      "policy": [command.get("policy") for command in commands],
                      "errors": [command["error"] for command in commands if "error" in command],
                      "stderr tail": record["stderr"][-1500:] if not all(found.values()) else ""},
                     indent=2))
    return 0 if all(found.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
