"""Logged Codex/Claude Code calls and the generated-harness worker. Stdlib only."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent


class InfrastructureError(RuntimeError):
    """An invocation failed; do not treat it as mathematical failure."""


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def bundle_hashes(directory, *, exclude=()):
    """Hash every regular file; reject links instead of following them outside a bundle."""
    if directory.is_symlink() or (hasattr(directory, "is_junction") and directory.is_junction()):
        raise ValueError(f"Links are not supported in source/reference directories: {directory}")
    hashes = {}
    for folder, directories, files in os.walk(directory):
        parent = Path(folder)
        if parent == directory:
            directories[:] = [name for name in directories if name not in exclude]
            files = [name for name in files if name not in exclude]
        for name in directories + files:
            path = parent / name
            if path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction()):
                raise ValueError(f"Links are not supported in source/reference directories: {path}")
        for name in files:
            path = parent / name
            if path.is_file() and name != ".gitkeep" and "__pycache__" not in path.parts:
                hashes[path.relative_to(directory).as_posix()] = hashlib.sha256(
                    path.read_bytes()
                ).hexdigest()
    return dict(sorted(hashes.items()))


def source_hashes(directory):
    """Runtime scratch is retained separately from the frozen harness code/prompts."""
    return bundle_hashes(directory, exclude=(".work",))


def execute(command, directory, *, cwd, timeout=0, stdin="", cancel_event=None):
    """0 means unlimited. Always retain launch details, output, and failure details."""
    directory.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    write_json(
        directory / "launch.json",
        {
            "command": command,
            "cwd": str(cwd),
            "timeout_seconds": timeout,
        },
    )
    process = None
    try:
        with (
            (directory / "stdout.jsonl").open("w", encoding="utf-8") as out,
            (directory / "stderr.txt").open("w", encoding="utf-8") as err,
        ):
            if cancel_event is not None and cancel_event.is_set():
                raise InfrastructureError("Evaluation cancelled")
            process = subprocess.Popen(
                command,
                cwd=cwd,
                stdin=subprocess.PIPE,
                stdout=out,
                stderr=err,
                text=True,
                encoding="utf-8",
                start_new_session=os.name != "nt",
                env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"},
            )
            if cancel_event is None:
                process.communicate(stdin, timeout=timeout or None)
            else:
                # Poll only parallel jobs so cancellation also works with unlimited deadlines.
                while True:
                    if cancel_event.is_set():
                        raise InfrastructureError("Evaluation cancelled")
                    remaining = timeout - (time.monotonic() - started) if timeout else 0.2
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(command, timeout)
                    try:
                        process.communicate(stdin, timeout=min(0.2, remaining))
                        break
                    except subprocess.TimeoutExpired:
                        stdin = None  # communicate retains pending input across retries.
        if process.returncode:
            raise InfrastructureError(f"Process exited {process.returncode}; see {directory}")
    except BaseException as error:
        # Stop child processes too, so an expired deadline does not leave tools running.
        if process is not None and process.poll() is None:
            if os.name == "nt":
                subprocess.run(
                    ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    check=False,
                )
            else:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            if process.poll() is None:
                process.kill()
            process.wait()
        write_json(directory / "error.json", {"type": type(error).__name__, "error": str(error)})
        raise
    finally:
        write_json(
            directory / "process.json",
            {
                "elapsed_seconds": time.monotonic() - started,
                "exit_code": process.returncode if process else None,
            },
        )


def record_reasoning(directory, *, backend="codex", enabled=True):
    """Extract exposed summaries from CLI events, including interrupted calls."""
    try:
        summaries, warnings = {}, []
        claude_message, claude_blocks = None, {}
        with (directory / "stdout.jsonl").open(encoding="utf-8", errors="replace") as stream:
            for line_number, line in enumerate(stream, 1):
                if not line.strip():
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    warnings.append(f"Skipped malformed JSON at stdout.jsonl:{line_number}")
                    continue
                if not enabled:
                    continue
                if backend == "claude":
                    try:
                        claude_message = capture_claude_reasoning(
                            event, line_number, summaries, claude_message, claude_blocks
                        )
                    except (TypeError, AttributeError):
                        warnings.append(
                            f"Skipped malformed reasoning at stdout.jsonl:{line_number}"
                        )
                    continue
                if not isinstance(event, dict) or event.get("type") not in (
                    "item.started",
                    "item.updated",
                    "item.completed",
                ):
                    continue
                item = event.get("item")
                if not isinstance(item, dict) or item.get("type") != "reasoning":
                    continue
                text = item.get("text")
                if not isinstance(text, str) or not text.strip():
                    continue
                identifier = item.get("id")
                identifier = identifier if isinstance(identifier, str) else None
                # CLI updates are snapshots, not deltas. Retain the latest text per item.
                key = ("id", identifier) if identifier else ("line", line_number)
                summaries[key] = {
                    "item_id": identifier,
                    "event": event["type"],
                    "line": line_number,
                    "text": text,
                }
        records = list(summaries.values())
        write_json(
            directory / "reasoning.json",
            {
                "source": "stdout.jsonl",
                "backend": backend,
                "summaries": records,
                "warnings": warnings,
            },
        )
        blocks = [
            "# Reasoning summaries",
            (
                "Model-provided reasoning text exposed by the CLI, not hidden internal reasoning. "
                "These may be incomplete; no additional model call generated this report."
            ),
        ]
        if not records:
            blocks.append(
                "No reasoning summaries were emitted in the captured events. "
                "This does not mean the model did not reason."
            )
        if not enabled:
            blocks.append("Derived reasoning capture disabled. The raw event stream is retained.")
        for index, record in enumerate(records, 1):
            state = (
                "completed item"
                if record["event"] in {"item.completed", "assistant"}
                else "partial item"
            )
            blocks += [
                f"## Summary {index} ({state}; stdout.jsonl:{record['line']})",
                record["text"],
            ]
        if warnings:
            blocks += ["## Capture warnings", "\n".join(warnings)]
        (directory / "reasoning.md").write_text("\n\n".join(blocks) + "\n", encoding="utf-8")
    except (OSError, ValueError, TypeError, AttributeError) as error:
        # Bookkeeping must not hide the invocation's original result or exception.
        print(f"Warning: reasoning report incomplete in {directory}: {error}", file=sys.stderr)


def capture_claude_reasoning(event, line, summaries, message_id, blocks):
    """Keep exposed thinking blocks, including partial deltas; never decode redacted blocks."""
    if not isinstance(event, dict) or event.get("parent_tool_use_id"):
        return message_id
    if event.get("type") == "stream_event":
        part = event.get("event", {})
        if not isinstance(part, dict):
            return message_id
        kind, index = part.get("type"), part.get("index")
        if kind == "message_start":
            message_id = part.get("message", {}).get("id") or f"line-{line}"
            blocks.clear()
        elif (
            kind == "content_block_start"
            and part.get("content_block", {}).get("type") == "thinking"
        ):
            thinking = part["content_block"].get("thinking", "")
            if isinstance(thinking, str):
                blocks[index] = thinking
        elif (
            kind == "content_block_delta" and part.get("delta", {}).get("type") == "thinking_delta"
        ):
            thinking = part["delta"].get("thinking", "")
            if isinstance(thinking, str):
                blocks[index] = blocks.get(index, "") + thinking
        if blocks.get(index):
            summaries[(message_id, index)] = {
                "item_id": f"{message_id}:{index}",
                "event": "stream_event",
                "line": line,
                "text": blocks[index],
            }
    elif event.get("type") == "assistant":
        message = event.get("message", {})
        for index, block in enumerate(message.get("content", [])):
            if (
                isinstance(block, dict)
                and block.get("type") == "thinking"
                and isinstance(block.get("thinking"), str)
                and block["thinking"].strip()
            ):
                identifier = message.get("id") or f"line-{line}"
                summaries[(identifier, index)] = {
                    "item_id": f"{identifier}:{index}",
                    "event": "assistant",
                    "line": line,
                    "text": block["thinking"],
                }
    return message_id


def check_claude_target(model):
    """Refuse an unspecified model or an unsupported shell-isolation configuration."""
    for key in ("model", "effort"):
        if not model.get(key, "").strip():
            raise ValueError(f"Choose target.{key} for Claude Code before running")
    if model["model"].startswith("gpt-"):
        raise ValueError(
            "Claude Code requires a Claude model; choose target.model or use backend: codex"
        )
    # A Windows controller may launch the Linux CLI via an explicit wsl.exe command prefix.
    wsl = Path(model["command"][0]).name.lower() in {"wsl", "wsl.exe"}
    if (
        model.get("tools", True)
        and model.get("shell", False)
        and sys.platform == "win32"
        and not wsl
    ):
        raise ValueError(
            "Claude shell sandboxing is unavailable on native Windows. Use a WSL2 Claude command "
            "or explicitly set target.shell: false; unsandboxed shell networking is not allowed."
        )


def claude_call(model, prompt, directory, workspace):
    """One fresh, non-interactive Claude Code session; retain the full JSONL trajectory."""
    directory, workspace = directory.resolve(), workspace.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    output = directory / "response.txt"
    if output.exists():
        raise InfrastructureError(f"Refusing to reuse model output: {output}")
    local_tools = model.get("tools", True)
    shell = local_tools and model.get("shell", False)
    web = model.get("web_search", "live")
    allowed = ["Read", "Write", "Edit", "Glob", "Grep"] if local_tools else []
    if shell:
        allowed.append("Bash")
    if web == "live":
        allowed.append("WebSearch")
    settings = {
        "disableAllHooks": True,
        "autoMemoryEnabled": False,
        "disableClaudeAiConnectors": True,
        "permissions": {
            "defaultMode": "dontAsk",
            "allow": [tool for tool in allowed if tool != "Bash"],
            "deny": ["WebFetch", "mcp__*", "Agent", "Task", "Skill", "PowerShell"],
        },
        "sandbox": {
            "enabled": shell,
            "failIfUnavailable": shell,
            "autoAllowBashIfSandboxed": True,
            "allowUnsandboxedCommands": False,
            "excludedCommands": [],
            "network": {
                "allowedDomains": [],
                "deniedDomains": ["*"],
                "allowAllUnixSockets": False,
                "allowUnixSockets": [],
                "allowLocalBinding": False,
            },
        },
    }
    # Safe mode preserves subscription authentication; --bare would require API-key auth.
    command = [
        *model["command"],
        "--print",
        "--output-format",
        "stream-json",
        "--verbose",
        "--include-partial-messages",
        "--no-session-persistence",
        "--safe-mode",
        "--restricted",
        "--setting-sources",
        "",
        "--settings",
        json.dumps(settings),
        "--strict-mcp-config",
        "--mcp-config",
        '{"mcpServers":{}}',
        "--disable-slash-commands",
        "--no-chrome",
        "--permission-mode",
        "dontAsk",
        "--permission-prompts",
        "none",
        "--tools",
        ",".join(allowed),
        "--model",
        model["model"],
        "--effort",
        model["effort"],
    ]
    (directory / "prompt.txt").write_text(prompt, encoding="utf-8")
    write_json(
        directory / "request.json",
        {
            "model": model,
            "proposer": False,
            "backend": "claude",
            "tools": allowed,
            "requested_overrides": settings,
            "note": "Requested settings; managed policy may impose additional restrictions.",
        },
    )
    try:
        check_claude_target(model)
        execute(command, directory, cwd=workspace, timeout=model["timeout_seconds"], stdin=prompt)
        events = [
            json.loads(line)
            for line in (directory / "stdout.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        if any(not isinstance(e, dict) or not isinstance(e.get("type"), str) for e in events):
            raise ValueError("Malformed Claude Code event")
        results = [e for e in events if e["type"] == "result"]
        write_json(
            directory / "usage.json",
            [
                {
                    key: result.get(key)
                    for key in ("usage", "modelUsage", "total_cost_usd", "num_turns")
                }
                for result in results
            ],
        )
        if (
            len(results) != 1
            or results[0].get("subtype") != "success"
            or results[0].get("is_error") is not False
        ):
            raise InfrastructureError("Claude Code did not complete successfully")
        result = results[0]
        if result.get("permission_denials"):
            raise InfrastructureError("Claude Code tools were denied by policy")
        for event in events:
            if event["type"] == "error" or event.get("subtype") == "permission_denied":
                raise InfrastructureError("Claude Code reported an invocation or permission error")
            if (
                event["type"] == "system"
                and event.get("subtype") == "init"
                and (event.get("mcp_servers") or event.get("plugins"))
            ):
                raise InfrastructureError("Claude Code loaded unexpected MCP servers or plugins")
            if event["type"] == "assistant":
                if event.get("error") or event.get("parent_tool_use_id"):
                    raise InfrastructureError(
                        "Claude Code reported an API error or unexpected subagent"
                    )
                for block in event.get("message", {}).get("content", []):
                    if block.get("type") == "tool_use" and block.get("name") not in {
                        *allowed,
                        "EndConversation",
                    }:
                        raise InfrastructureError("Claude Code used an unexpected tool")
        response = result.get("result")
        if not isinstance(response, str) or not response.strip():
            raise InfrastructureError("Claude Code returned no final response")
        output.write_text(response, encoding="utf-8")
        return response
    except (
        OSError,
        ValueError,
        TypeError,
        AttributeError,
        InfrastructureError,
        subprocess.TimeoutExpired,
    ) as error:
        write_json(directory / "error.json", {"type": type(error).__name__, "error": str(error)})
        raise InfrastructureError(f"{type(error).__name__}: {error}; see {directory}") from error
    finally:
        record_reasoning(
            directory, backend="claude", enabled=model.get("reasoning_summary", "auto") != "none"
        )


def target_call(model, prompt, directory, workspace):
    backend = model.get("backend", "claude")
    if backend == "claude":
        return claude_call(model, prompt, directory, workspace)
    if backend == "codex":
        return codex_call(model, prompt, directory, workspace)
    raise InfrastructureError(f"Unknown target backend: {backend}")


def codex_call(model, prompt, directory, workspace, *, proposer=False):
    """A fresh context each time; caller chooses whether the workspace persists."""
    directory, workspace = directory.resolve(), workspace.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    output = directory / "response.txt"
    if output.exists():
        raise InfrastructureError(f"Refusing to reuse model output: {output}")
    local_tools = proposer or model.get("tools", True)
    web = model.get("web_search", "disabled" if proposer else "live")
    overrides = {
        "approval_policy": "never",
        "agents.enabled": False,
        "history.persistence": "none",
        "check_for_update_on_startup": False,
        "features.shell_tool": local_tools,
        "features.multi_agent": False,
        "features.hooks": False,
        "features.memories": False,
        "features.apps": False,
        "features.plugins": False,
        "features.remote_plugin": False,
        "features.skill_mcp_dependency_install": False,
        "tools.view_image": False,
        "web_search": web,
        "sandbox_workspace_write.network_access": False,
        "model_reasoning_effort": model["effort"],
        "model_reasoning_summary": model.get("reasoning_summary", "auto"),
        "hide_agent_reasoning": False,
    }
    if sys.platform == "win32":
        overrides["windows.sandbox"] = model["windows_sandbox"]
    command = [
        *model["command"],
        "exec",
        "--ephemeral",
        "--ignore-user-config",
        "--ignore-rules",
        "--skip-git-repo-check",
        "--json",
        "--color",
        "never",
        "--sandbox",
        "workspace-write" if local_tools else "read-only",
        "--model",
        model["model"],
        "--cd",
        str(workspace),
        "--output-last-message",
        str(output),
    ]
    for key, value in overrides.items():
        command += ["-c", f"{key}={json.dumps(value)}"]
    command.append("-")
    (directory / "prompt.txt").write_text(prompt, encoding="utf-8")
    write_json(
        directory / "request.json",
        {
            "model": model,
            "proposer": proposer,
            "requested_overrides": overrides,
            "note": "Requested settings; managed policy can further restrict permissions.",
        },
    )
    try:
        execute(command, directory, cwd=workspace, timeout=model["timeout_seconds"], stdin=prompt)
        events = [
            json.loads(line)
            for line in (directory / "stdout.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        if any(not isinstance(event, dict) for event in events):
            raise ValueError("Malformed Codex event: expected an object")
        if any(not isinstance(event.get("type"), str) for event in events):
            raise ValueError("Malformed Codex event: expected a string type")
        completed = [e for e in events if e.get("type") == "turn.completed"]
        write_json(directory / "usage.json", [e.get("usage", {}) for e in completed])
        if not completed or any(e.get("type") in {"turn.failed", "error"} for e in events):
            raise InfrastructureError("Codex did not complete successfully")
        allowed = {"agent_message", "reasoning"}
        if local_tools:
            allowed |= {"command_execution", "file_change", "plan"}
        if web != "disabled":
            allowed |= {"web_search", "web_search_call"}
        for event in events:
            if event.get("type", "").startswith("item."):
                item = event.get("item")
                if not isinstance(item, dict) or item.get("type") not in allowed:
                    raise InfrastructureError("Codex used an unexpected tool; inspect stdout.jsonl")
        stderr = (directory / "stderr.txt").read_text(encoding="utf-8", errors="replace")
        policy_denials = [
            line
            for line in stderr.splitlines()
            if "codex_core::tools::" in line
            and "error=" in line
            and any(
                marker in line
                for marker in (
                    "blocked by policy",
                    "writing is blocked by read-only",
                    "rejected by user approval settings",
                )
            )
        ]
        if policy_denials and not proposer:
            raise InfrastructureError("Codex tools were denied by sandbox/approval policy")
        if not output.is_file() or not output.read_text(encoding="utf-8").strip():
            raise InfrastructureError("Codex returned no final response")
        if policy_denials:
            # A completed proposer can recover from a denied optional tool action.
            # run.py still requires a new harness and validates it before evaluation.
            write_json(directory / "warnings.json", {"policy_denials": policy_denials})
            print(
                f"Warning: proposer completed with denied tool actions; see {directory / 'warnings.json'}",
                file=sys.stderr,
                flush=True,
            )
        return output.read_text(encoding="utf-8")
    except (OSError, ValueError, InfrastructureError, subprocess.TimeoutExpired) as error:
        write_json(directory / "error.json", {"type": type(error).__name__, "error": str(error)})
        raise InfrastructureError(f"{type(error).__name__}: {error}; see {directory}") from error
    finally:
        record_reasoning(directory)


def run_harness(source, problem, target, limits, directory, *, cancel_event=None):
    """Supervise the entire episode; the worker owns individual target calls."""
    directory = directory.resolve()
    payload = {
        "source": str(source.resolve()),
        "directory": str(directory),
        "problem": problem,
        "target": target,
        "max_calls": limits["max_calls"],
    }
    try:
        # Each evaluation owns a fresh writable directory inside its source bundle.
        # The controller's logs remain outside it; parallel problems share no scratch.
        work_root = source.resolve().parent / ".work"
        if work_root.is_symlink() or (
            hasattr(work_root, "is_junction") and work_root.is_junction()
        ):
            raise ValueError(f"Scratch directory must not be a link: {work_root}")
        work_root.mkdir(exist_ok=True)
        workspace = Path(tempfile.mkdtemp(prefix="episode-", dir=work_root))
        write_json(directory / "workspace.json", {"path": str(workspace)})
        execute(
            [sys.executable, "-B", str(ROOT / "runtime.py"), "--worker"],
            directory,
            cwd=workspace,
            timeout=limits["problem_timeout_seconds"],
            stdin=json.dumps(payload),
            cancel_event=cancel_event,
        )
        result = read_json(directory / "result.json")
    except subprocess.TimeoutExpired:
        result = {"status": "timeout", "error": "Whole-problem time limit exceeded"}
    except (OSError, ValueError, InfrastructureError) as error:
        result = {"status": "infrastructure_error", "error": str(error)}
    finally:
        # An outer timeout can kill the worker before its model-call finally runs.
        for log in directory.glob("call-*/stdout.jsonl"):
            if not all(
                (log.parent / name).is_file() for name in ("reasoning.json", "reasoning.md")
            ):
                record_reasoning(
                    log.parent,
                    backend=target.get("backend", "claude"),
                    enabled=target.get("backend") == "codex"
                    or target.get("reasoning_summary", "auto") != "none",
                )
    result["calls"] = len(list(directory.glob("call-*/request.json")))
    write_json(directory / "result.json", result)
    return result


def worker():
    task = json.load(sys.stdin)
    directory = Path(task["directory"])
    workspace = Path.cwd()
    calls, failed_call = 0, None

    def llm(prompt):
        nonlocal calls, failed_call
        if failed_call:
            raise InfrastructureError(failed_call)
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("llm expects a nonempty string")
        if task["max_calls"] and calls >= task["max_calls"]:
            raise ValueError("Target call limit exceeded")
        calls += 1
        try:
            return target_call(task["target"], prompt, directory / f"call-{calls:03d}", workspace)
        except InfrastructureError as error:
            failed_call = str(error)
            raise

    try:
        spec = importlib.util.spec_from_file_location("candidate", task["source"])
        candidate = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(candidate)
        proof = candidate.solve(task["problem"], llm)
        if not isinstance(proof, str) or not proof.strip():
            raise ValueError("Harness returned an empty or non-string proof")
        result = {"status": "ok"}
        if not failed_call:
            (directory / "proof.md").write_text(proof, encoding="utf-8")
    except BaseException as error:  # noqa: BLE001 -- generated code can raise SystemExit too.
        result = {"status": "candidate_error", "error": f"{type(error).__name__}: {error}"}
    # A candidate catching Exception must not conceal a failed provider invocation.
    if failed_call:
        result = {"status": "infrastructure_error", "error": failed_call}
    write_json(directory / "result.json", {**result, "calls": calls})


if __name__ == "__main__":
    if sys.argv[1:] != ["--worker"]:
        raise SystemExit("Internal worker; use run.py.")
    worker()
