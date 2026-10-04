"""Logged Codex/Claude Code calls, OS sandboxes, and sandboxed harness episodes. Stdlib only."""

from __future__ import annotations

import hashlib
import json
import os
import queue
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent
EFFORTS = {
    "codex": ("low", "medium", "high", "xhigh", "max"),
    "claude": ("low", "medium", "high", "xhigh", "max"),
}
ROLES = ("proposer", "student", "judge")
# Package managers and developer tools outside Codex's ":minimal" set: Python and the shell
# tools installed there fail to start in a sandbox that cannot read them.
TOOL_ROOTS = (
    "/opt/homebrew",
    "/opt/local",
    "/usr/local",
    "/Library/Developer/CommandLineTools",
    "/Applications/Xcode.app/Contents/Developer",
)
# Prefix trims from tcs-prover's cheap workflow: blocks and tools a proof writer never uses.
CODEX_TRIMS = {
    "agents.enabled": False,
    "features.multi_agent": False,
    "features.hooks": False,
    "features.memories": False,
    "features.apps": False,
    "features.plugins": False,
    "features.remote_plugin": False,
    "features.skill_mcp_dependency_install": False,
    "features.tool_suggest": False,
    "features.image_generation": False,
    "features.view_image": False,
    "personality": "none",
    "skills.include_instructions": False,
    "tools.update_plan.enabled": False,
}
COPY_LIMIT = 20 * 1024 * 1024  # bytes; larger work files are not copied into memory
FAILURE_GRACE = 30  # seconds a harness may go on after a failed call (the episode is unscored)
DONE_GRACE = 10  # seconds between the harness's result and its process exit
START_GRACE = 60  # seconds for the sandboxed interpreter to start (normally well under one)
EXIT_GRACE = 5  # seconds a harness interpreter may be gone or exiting before it counts as crashed
REAP_GRACE = 30  # seconds to wait for a killed process to be reaped (some get stuck exiting)
# A failed student call is tried again (a new call-NNN folder each time) up to CALL_RETRIES more
# times, after RETRY_DELAYS[i] seconds before retry i + 1 (the last delay repeats). The harness
# sees one llm() call; retries do not count against max_calls, their cost does. The waits add up
# to about 1.85 h (60 + 300 + 900 + 3 x 1800 s), so a provider outage of that length does not
# throw away hours of work in every running episode at once.
CALL_RETRIES = 6
RETRY_DELAYS = (60, 300, 900, 1800)
# Failures a retry cannot fix: the same request would fail again the same way.
PERMANENT_FAILURES = (
    "Evaluation cancelled",
    "Codex used an unexpected tool",
    "Claude Code tools were denied by policy",
    "Claude Code used an unexpected tool",
    "Claude Code loaded unexpected MCP servers or plugins",
    "Claude Code requires a Claude model",
    "for Claude Code before running",
    "Claude shell sandboxing is unavailable",
    "may not contain parentheses",
    "Sandbox paths must be absolute",
    "Refusing to reuse model output",
    "Unknown target backend",
    "Unknown Claude role",
    "Unknown Codex role",
    "the provider refused the request",
)
# HTTP statuses of a request the provider itself refuses (an unsupported model, an invalid
# request, no access): waiting does not change them. 401, 408, 409, 425, 429 and 5xx may pass.
CLIENT_ERRORS = (400, 403, 404, 422)


class InfrastructureError(RuntimeError):
    """An invocation failed; do not treat it as mathematical failure."""


def retryable(error):
    """Whether a failed student call is worth another attempt: an InfrastructureError that is not
    a cancellation, not the call's own timeout (target.timeout_seconds) and not one of the
    PERMANENT_FAILURES (policy and validation errors). When in doubt, retry."""
    if not isinstance(error, InfrastructureError):
        return False
    causes, cause = [], error
    while cause is not None and len(causes) < 10:
        causes.append(cause)
        cause = cause.__cause__ or cause.__context__
    if any(isinstance(cause, subprocess.TimeoutExpired) for cause in causes):
        return False
    text = " ".join(str(cause) for cause in causes)
    return not any(marker in text for marker in PERMANENT_FAILURES)


def foreign_plugins(plugins):
    """The plugins an init event lists that are not built into Claude Code itself. Since 2.1.289
    it reports its own (path "builtin", source "<name>@builtin"); anything else, or a value we
    cannot read, is not ours and not allowed."""
    if not plugins:
        return []
    if not isinstance(plugins, list):
        return [plugins]
    return [
        plugin
        for plugin in plugins
        if not (
            isinstance(plugin, dict)
            and plugin.get("path") == "builtin"
            and str(plugin.get("source", "")).endswith("@builtin")
        )
    ]


def stream_status(text):
    """The HTTP status in a provider error message (a JSON body or plain text), or None."""
    try:
        body = json.loads(text)
    except ValueError:
        body = None
    if isinstance(body, dict):
        status = body.get("status")
        if isinstance(status, int):
            return status
    match = re.search(r'"status"\s*:\s*(\d{3})\b', text) or re.search(
        r"\b(?:HTTP|API Error:?|status(?: code)?)[ :=]+(\d{3})\b", text
    )
    return int(match.group(1)) if match else None


def client_rejection(directory):
    """The provider's own 4xx refusal found in a failed call's event stream, or None.

    Codex reports it as a top-level error or turn.failed event whose message is the JSON body;
    Claude Code as a result event with is_error and api_error_status. Warnings that only look
    alike (item errors, reconnect notices) carry no status and do not count."""
    try:
        lines = (Path(directory) / "stdout.jsonl").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for line in lines.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        if kind == "result" and event.get("is_error"):
            status = event.get("api_error_status")
            text = str(event.get("result") or "")
            if status in CLIENT_ERRORS or (status is None and stream_status(text) in CLIENT_ERRORS):
                return text[:300] or f"HTTP {status}"
        elif kind in ("error", "turn.failed"):
            nested = event.get("error")
            message = event.get("message") or (
                nested.get("message") if isinstance(nested, dict) else ""
            )
            if isinstance(message, str) and stream_status(message) in CLIENT_ERRORS:
                try:
                    detail = json.loads(message)["error"]["message"]
                except (ValueError, KeyError, TypeError):
                    detail = message
                return str(detail)[:300]
    return None


def failure_text(error, directory):
    """'<type>: <error>; see <directory>', naming the folder once (execute's errors already do).

    A provider refusal found in the call's events (unsupported model, invalid request) is named,
    because the CLI's exit code alone says nothing, and makes the failure permanent."""
    text = f"{type(error).__name__}: {error}"
    rejection = client_rejection(directory)
    if rejection:
        text += f" (the provider refused the request: {rejection})"
    return text if f"see {directory}" in str(error) else f"{text}; see {directory}"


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


def stop_process(process):
    """Kill a process with its process group (its tree on Windows), then reap it."""
    if os.name == "nt":
        if process.poll() is None:
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
    else:
        # Our own group: the process was started with start_new_session and is not reaped yet.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except OSError:
            pass
    if process.poll() is None:
        process.kill()
    try:
        process.wait(timeout=REAP_GRACE)
    except subprocess.TimeoutExpired:
        pass  # Killed but stuck exiting (macOS can hold a process in state UE); do not hang.


def execute(command, directory, *, cwd, timeout=0, stdin="", cancel_event=None, env=None):
    """0 means unlimited. Always retain launch details, output, and failure details.

    `env` adds variables to the child's environment (the Claude proposer scrubs its shell's)."""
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
                env={
                    **os.environ,
                    "PYTHONIOENCODING": "utf-8",
                    "PYTHONDONTWRITEBYTECODE": "1",
                    **(env or {}),
                },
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
            stop_process(process)
        write_json(directory / "error.json", {"type": type(error).__name__, "error": str(error)})
        raise
    finally:
        if process is not None and os.name != "nt":
            # Tools the CLI started and left running (its own group, start_new_session) must not
            # outlive it: they would go on writing into the folder a retry or the next call uses.
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except OSError:
                pass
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


# --- OS sandboxes -------------------------------------------------------------------------


@dataclass(frozen=True)
class Access:
    """What a sandboxed process may touch beyond the system minimum and its working folder."""

    read: tuple = ()
    write: tuple = ()
    network: bool = False

    def describe(self):
        return {
            "read": [str(path) for path in self.read],
            "write": [str(path) for path in self.write],
            "network": bool(self.network),
        }


def sandbox_available():
    """Whether OS sandboxes work here: `codex` on PATH (profiles, `codex sandbox`), not Windows."""
    return os.name != "nt" and shutil.which("codex") is not None


def real(path):
    return Path(os.path.realpath(path))


def link_folders(path):
    """Folders that hold each symlink met while resolving path: exec needs to read them."""
    folders, parts = [], list(Path(os.path.abspath(path)).parts)
    current, hops = Path(parts.pop(0)), 0
    while parts:
        candidate = current / parts.pop(0)
        if candidate.is_symlink() and hops < 40:
            hops += 1
            folders.append(real(current))
            target = Path(os.readlink(candidate))
            parts = [*target.parts[1:], *parts] if target.is_absolute() else [*target.parts, *parts]
            current = Path(target.anchor) if target.is_absolute() else current
        else:
            current = candidate
    return folders


def codex_roots(executable="codex"):
    """Codex re-runs its own binary inside the sandbox: its PATH folder, links and package."""
    found = shutil.which(executable)
    if not found:
        return []
    roots = [real(Path(found).parent), *link_folders(found), real(found).parent.parent]
    return list(dict.fromkeys(roots))


def base_roots(executable="codex"):
    """Readable in every profile: tool roots that exist, this Python, and the Codex install."""
    roots = [real(path) for path in TOOL_ROOTS if Path(path).exists()]
    roots += [real(sys.base_prefix), *codex_roots(executable)]
    return list(dict.fromkeys(roots))


def granted(paths):
    """Absolute paths of an Access field; '' and '.' (a disabled setting) grant nothing."""
    result = []
    for path in paths:
        if path is None or str(path).strip() in ("", "."):
            continue
        if not Path(path).is_absolute():
            raise ValueError(f"Sandbox paths must be absolute: {path}")
        result.append(Path(path))
    return result


def profile_entries(access, *, workspace=None, executable="codex"):
    """The filesystem table of a Codex permission profile; paths are real and must exist."""
    entries = {":minimal": "read"}
    for path in base_roots(executable):
        entries[str(path)] = "read"
    for path in granted(access.read):
        if path.exists():
            entries[str(real(path))] = "read"
    for path in granted(access.write):
        path.mkdir(parents=True, exist_ok=True)
        entries[str(real(path))] = "write"
    if workspace:
        entries[":workspace_roots"] = {".": workspace}
    return entries


def toml_value(value):
    """TOML for a -c override: JSON-style quoted strings, inline tables, arrays, numbers."""
    if isinstance(value, dict):
        return (
            "{" + ", ".join(f"{toml_value(str(k))}={toml_value(v)}" for k, v in value.items()) + "}"
        )
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(toml_value(item) for item in value) + "]"
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")
    return json.dumps(value)


def profile_arguments(name, entries, network=False):
    """`-c` flags that define permission profile `name` and make it the default."""
    arguments = ["-c", f"permissions.{name}.filesystem={toml_value(entries)}"]
    if network:
        arguments += ["-c", f"permissions.{name}.network={{enabled=true}}"]
    return arguments + ["-c", f"default_permissions={toml_value(name)}"]


def hidden_paths(paths, workspace):
    """Paths to hide from a student; an ancestor of its workspace is replaced, level by level,
    by its other entries, so the workspace itself stays readable."""
    workspace, hidden = real(workspace), set()
    for path in granted(paths):
        path = real(path)
        if path == workspace or path in workspace.parents:
            current = path
            for part in workspace.relative_to(path).parts:
                keep = current / part
                hidden.update(child for child in current.iterdir() if child != keep)
                current = keep
        else:
            hidden.add(path)
    return sorted(hidden)


# --- Model calls --------------------------------------------------------------------------


def check_claude_target(model, role="target"):
    """Refuse an unspecified model or an unsupported shell-isolation configuration.

    `role` names the config section in the messages; the proposer always has a shell."""
    for key in ("model", "effort"):
        if not model.get(key, "").strip():
            raise ValueError(f"Choose {role}.{key} for Claude Code before running")
    if model["model"].startswith("gpt-"):
        raise ValueError(
            f"Claude Code requires a Claude model; choose {role}.model or use backend: codex"
        )
    # A Windows controller may launch the Linux CLI via an explicit wsl.exe command prefix.
    wsl = Path(model["command"][0]).name.lower() in {"wsl", "wsl.exe"}
    shell = role == "proposer" or (model.get("tools", True) and model.get("shell", False))
    if shell and sys.platform == "win32" and not wsl:
        raise ValueError(
            "Claude shell sandboxing is unavailable on native Windows. Use a WSL2 Claude command "
            f"or explicitly set {role}.shell: false; unsandboxed shell networking is not allowed."
            if role != "proposer"
            else "Claude shell sandboxing is unavailable on native Windows, and the Claude "
            "proposer always has a shell. Use a WSL2 Claude command or the Codex proposer; "
            "unsandboxed shell networking is not allowed."
        )


# Claude Code 2.1.269, as documented by the CLI itself (`claude --help`, the settings and
# sandboxing reference at code.claude.com/docs, and the strings of the binary). Nothing below was
# run against a live model; the stand-ins in tests/ pin the command line and settings only.
#   permissions.allow/deny rules: Read(...) and Edit(...) take gitignore patterns. `//abs/path` is
#     an absolute path (`/path` is relative to the settings source, so it is NOT absolute). A deny
#     rule beats an allow rule. A Read deny also blocks Write and Edit on that path; Edit rules
#     cover Write and every built-in editing tool. WebFetch(domain:*) allows every fetch AND opens
#     every host to the Bash sandbox's network; a bare `WebFetch` deny removes the tool.
#   sandbox.filesystem.{allowWrite,denyWrite,denyRead,allowRead}: plain paths ("/abs", "~/x",
#     "./rel"; no `//`). The Bash sandbox reads most of the machine by default and writes only the
#     working folder, the temp folder and --add-dir folders; denyWrite beats allowWrite. Read deny
#     and Edit rules are merged into denyRead/denyWrite, but only for settings sources that load:
#     we pass --settings (flag source), which --setting-sources '' does not exclude.
#   sandbox.network: allowedDomains rejects a bare "*" (and "*.com"); deniedDomains accepts "*".
#     In dontAsk mode a host outside the allowed domains is refused. strictAllowlist (accepted
#     from --settings) refuses it in every mode. A name that resolves only to a local address
#     (loopback, link-local such as the cloud metadata address) is refused after the allowlist.
#   --restricted confines the file tools (Read, Write, Edit, Glob, Grep) to the working folder and
#     --add-dir folders; --add-dir also lets the Bash sandbox write there.
#   Tool names: Agent (sub-agents; Task is its old name), Workflow (the ultracode orchestration
#     tool), TaskOutput and TaskStop (its background task), StructuredOutput (a sub-agent's forced
#     result), ToolSearch, WebSearch, WebFetch, Bash.
#   ultracode: including the keyword "ultracode" in a prompt opts that turn into the Workflow
#     tool (the keyword trigger is on by default). The `ultracode` settings key would instead
#     switch the session to xhigh effort, below the max we want, so it is not used.
#   CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1 strips most environment variables from Bash subprocesses.
CLAUDE_FILE_TOOLS = ["Read", "Write", "Edit", "Glob", "Grep"]
# ToolSearch loads the schemas of tools the CLI defers (the Workflow tool may be one of them);
# it can only load tools that are allowed, so it opens nothing else.
ULTRACODE_TOOLS = ["Agent", "Workflow", "TaskOutput", "TaskStop", "ToolSearch"]
# Tools the CLI itself may use whatever we allow.
CLAUDE_INTERNAL_TOOLS = {"EndConversation", "StructuredOutput"}
# Research hosts (a name also covers its subdomains) the Bash sandbox may reach even if the CLI
# ignores the bare WebFetch(domain:*).
PROPOSER_HOSTS = [
    "arxiv.org",
    "github.com",
    "githubusercontent.com",
    "openreview.net",
    "aclanthology.org",
    "semanticscholar.org",
    "huggingface.co",
    "doi.org",
    "pypi.org",
    "pythonhosted.org",
]
# Credentials a Claude proposer's shell could read: this machine's tokens for the other CLIs.
CREDENTIAL_PATHS = (
    "~/.ssh",
    "~/.aws",
    "~/.gnupg",
    "~/.config/gh",
    "~/.codex",
    "~/.claude",
    "~/.claude.json",
    "~/.netrc",
    "~/.docker",
    "~/.kube",
    "~/.npmrc",
    "~/.pypirc",
)


def rule_path(path):
    """A Read/Edit permission rule path: `//abs/path` is absolute. The rule is a gitignore
    pattern, so the pattern characters of a folder name are escaped (a backslash)."""
    text = re.sub(r"([*?\[\]\\])", r"\\\1", Path(path).as_posix())
    # A name that starts with # or ! would be read as a comment or a negation.
    return "/" + re.sub(r"(?<=/)([#!])", r"\\\1", text)


def check_rule_paths(paths):
    """A parenthesis in a path would end the permission rule early; refuse it, never guess."""
    for path in paths:
        if "(" in str(path) or ")" in str(path):
            raise ValueError(
                f"A Claude proposer folder name may not contain parentheses: {path}. Rename it."
            )


def path_forms(path):
    """A path as given and as the filesystem resolves it (a link or /tmp -> /private/tmp)."""
    return list(dict.fromkeys([Path(os.path.abspath(path)), real(path)]))


def proposer_paths(access, deny_read, workspace):
    """The folders a Claude proposer is confined by, resolved.

    hidden: no access at all (judge, controller code, the judge's run records); read_only: it
    reads but cannot change them (memory, answers, the problem set); writable: its research
    library; add_dirs: the extra folders its file tools may open.
    """
    hidden = [form for path in hidden_paths(deny_read, workspace) for form in path_forms(path)]
    read_only = [form for path in granted(access.read) for form in path_forms(path)]
    writable = []
    for path in granted(access.write):
        path.mkdir(parents=True, exist_ok=True)
        writable += path_forms(path)
    add_dirs = [path for path in read_only if path.is_dir()] + writable
    return {
        "hidden": list(dict.fromkeys(hidden)),
        "read_only": list(dict.fromkeys(read_only)),
        "writable": list(dict.fromkeys(writable)),
        "add_dirs": list(dict.fromkeys(real(path) for path in add_dirs)),
    }


def claude_call(
    model,
    prompt,
    directory,
    workspace,
    *,
    deny_read=(),
    cancel_event=None,
    role="student",
    access=None,
    ultracode=False,
):
    """One fresh, non-interactive Claude Code session; retain the full JSONL trajectory.

    role "student": file tools in the workspace, a shell only with model.shell. role "proposer":
    file tools, a Bash sandbox, WebSearch (model.web_search live), WebFetch and shell network
    (access.network), the extra folders of `access` (read-only unless in access.write) and no
    access to `deny_read`. ultracode (proposer only): also the sub-agent tools; the caller puts
    the `ultracode` keyword first in the prompt.
    """
    if role not in ("student", "proposer"):
        raise ValueError(f"Unknown Claude role: {role}")
    proposer = role == "proposer"
    if ultracode and not proposer:
        raise ValueError("ultracode is only for the proposer")
    directory, workspace = directory.resolve(), workspace.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    output = directory / "response.txt"
    if output.exists():
        raise InfrastructureError(f"Refusing to reuse model output: {output}")
    access = access or Access()
    local_tools = proposer or model.get("tools", True)
    shell = proposer or (local_tools and model.get("shell", False))
    network = proposer and access.network
    web = model.get("web_search", "live")
    allowed = list(CLAUDE_FILE_TOOLS) if local_tools else []
    if shell:
        allowed.append("Bash")
    if web == "live":
        allowed.append("WebSearch")
    if network:
        allowed.append("WebFetch")
    if ultracode:
        allowed += ULTRACODE_TOOLS
    # WebFetch is allowed for every domain, which also opens the shell sandbox's network.
    rules = ["WebFetch(domain:*)" if tool == "WebFetch" else tool for tool in allowed]
    denied = ["mcp__*", "Skill", "PowerShell"]
    if not network:
        denied.append("WebFetch")
    if not ultracode:
        denied += ["Agent", "Task"]
    plan = {"hidden": [], "read_only": [], "writable": [], "add_dirs": []}
    filesystem = {}
    if proposer:
        plan = proposer_paths(access, deny_read, workspace)
        for path in plan["hidden"]:
            denied += [
                f"{kind}({rule_path(path)}{tail})"
                for kind in ("Read", "Edit")
                for tail in ("", "/**")
            ]
        for path in plan["read_only"]:
            denied += [f"Edit({rule_path(path)}{tail})" for tail in ("", "/**")]
        credentials = [Path(path).expanduser() for path in CREDENTIAL_PATHS]
        # The sandbox mounts what exists; the permission rules above name paths that may not yet.
        no_read = [path for path in plan["hidden"] if path.exists()]
        no_read += [real(path) for path in credentials if path.exists()]
        filesystem = {
            "denyRead": [str(path) for path in dict.fromkeys(no_read)],
            "denyWrite": [
                str(path) for path in (*plan["hidden"], *plan["read_only"]) if path.exists()
            ],
            "allowWrite": [str(path) for path in plan["writable"]],
        }
    elif shell:
        # --restricted confines the file tools to the workspace; these rules also keep the
        # sandboxed Bash out of the hidden folders.
        for path in hidden_paths(deny_read, workspace):
            denied += [f"Read({rule_path(path)})", f"Read({rule_path(path)}/**)"]
    if network:
        net = {"allowedDomains": PROPOSER_HOSTS}
    else:
        net = {"allowedDomains": [], "deniedDomains": ["*"]}
        if proposer:
            net["strictAllowlist"] = True
    net |= {"allowAllUnixSockets": False, "allowUnixSockets": [], "allowLocalBinding": False}
    settings = {
        "disableAllHooks": True,
        "autoMemoryEnabled": False,
        "disableClaudeAiConnectors": True,
        "permissions": {
            "defaultMode": "dontAsk",
            # A student's sandboxed Bash is approved by autoAllowBashIfSandboxed in dontAsk mode.
            # The proposer's environment scrub makes Claude Code fall back to its default mode
            # (seen live: every cp/python3 call was "denied automatically, no approval surface"),
            # so its Bash is allowed outright; it still runs only inside the Bash sandbox.
            "allow": [rule for rule in rules if rule != "Bash" or proposer],
            "deny": denied,
        },
        "sandbox": {
            "enabled": shell,
            "failIfUnavailable": shell,
            "autoAllowBashIfSandboxed": True,
            "allowUnsandboxedCommands": False,
            "excludedCommands": [],
            **({"filesystem": filesystem} if proposer else {}),
            "network": net,
        },
    }
    if ultracode:
        settings["enableWorkflows"] = True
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
        *(["--add-dir", *map(str, plan["add_dirs"])] if plan["add_dirs"] else []),
        *(["--forward-subagent-text"] if ultracode else []),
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
    request = {
        "model": model,
        "role": role,
        "proposer": proposer,
        "backend": "claude",
        "tools": allowed,
        "deny_read": [str(path) for path in (plan["hidden"] if proposer else deny_read)]
        if shell
        else [],
        "requested_overrides": settings,
        "note": "Requested settings; managed policy may impose additional restrictions.",
    }
    if proposer:
        request |= {
            "ultracode": ultracode,
            "deny_rules": denied,
            "access": {
                "sandbox": "claude",
                "network": bool(network),
                "writable_roots": [str(workspace), *map(str, plan["writable"])],
                "add_dirs": [str(path) for path in plan["add_dirs"]],
                "read_only": [str(path) for path in plan["read_only"]],
                "hidden": [str(path) for path in plan["hidden"]],
                "requested": access.describe(),
            },
        }
    write_json(directory / "request.json", request)
    warnings = {}
    try:
        check_claude_target(model, role if proposer else "target")
        check_rule_paths([*plan["hidden"], *plan["read_only"], *plan["writable"]])
        execute(
            command,
            directory,
            cwd=workspace,
            timeout=model["timeout_seconds"],
            stdin=prompt,
            cancel_event=cancel_event,
            **({"env": {"CLAUDE_CODE_SUBPROCESS_ENV_SCRUB": "1"}} if proposer else {}),
        )
        events = []
        # Read line by line: an ultracode stream (sub-agent text, partial messages) is large.
        with open(directory / "stdout.jsonl", encoding="utf-8") as stream:
            for line in stream:
                if line.strip():
                    events.append(json.loads(line))
        if any(not isinstance(e, dict) or not isinstance(e.get("type"), str) for e in events):
            raise ValueError("Malformed Claude Code event")
        results = [e for e in events if e["type"] == "result"]
        # An ultracode run may end more than one turn (a background workflow wakes the session
        # again); the last result carries the session's totals.
        counted = results[-1:] if proposer else results
        write_json(
            directory / "usage.json",
            [
                {
                    key: result.get(key)
                    for key in ("usage", "modelUsage", "total_cost_usd", "num_turns")
                }
                for result in counted
            ],
        )
        if (
            not results
            or (not proposer and len(results) != 1)
            or results[-1].get("subtype") != "success"
            or results[-1].get("is_error") is not False
        ):
            raise InfrastructureError("Claude Code did not complete successfully")
        result = results[-1]
        denials = [
            denial
            for each in (results if proposer else [result])
            for denial in each.get("permission_denials") or []
        ]
        if denials:
            if not proposer:
                raise InfrastructureError("Claude Code tools were denied by policy")
            # A denied action is part of the trajectory, as for the Codex proposer.
            warnings["permission_denials"] = denials
        if len(results) > 1:
            # usage.json keeps the last result; whether its token counts are cumulative or per
            # turn is unverified, so the cost of every result is recorded for comparison.
            warnings["result_events"] = [
                {key: each.get(key) for key in ("total_cost_usd", "num_turns")} for each in results
            ]
        used = set()
        for event in events:
            if event["type"] == "error" or event.get("subtype") == "permission_denied":
                if not proposer:
                    raise InfrastructureError(
                        "Claude Code reported an invocation or permission error"
                    )
                if event["type"] == "error":
                    raise InfrastructureError("Claude Code reported an invocation error")
                warnings.setdefault("permission_events", []).append(event)
            if (
                event["type"] == "system"
                and event.get("subtype") == "init"
                and (event.get("mcp_servers") or foreign_plugins(event.get("plugins")))
            ):
                raise InfrastructureError("Claude Code loaded unexpected MCP servers or plugins")
            if ultracode and event["type"] == "system" and event.get("subtype") == "init":
                tools = event.get("tools")
                if isinstance(tools, list) and not {"Workflow", "Agent"} & set(tools):
                    warnings["ultracode_unavailable"] = (
                        "The session's tool list has neither Workflow nor Agent; "
                        "ultracode cannot run sub-agents."
                    )
            if event["type"] == "assistant":
                nested = bool(event.get("parent_tool_use_id"))
                if nested and not ultracode:
                    raise InfrastructureError(
                        "Claude Code reported an API error or unexpected subagent"
                    )
                if event.get("error"):
                    if not nested:
                        raise InfrastructureError(
                            "Claude Code reported an API error or unexpected subagent"
                        )
                    # A sub-agent that died on an API error is that agent's failure only.
                    warnings.setdefault("subagent_errors", []).append(event["error"])
                for block in event.get("message", {}).get("content", []):
                    if block.get("type") == "tool_use":
                        used.add(block.get("name"))
                    if block.get("type") == "tool_use" and block.get("name") not in {
                        *allowed,
                        *CLAUDE_INTERNAL_TOOLS,
                    }:
                        # --tools and the deny rules already refuse it. Only the proposer's own
                        # turn fails the call; a sub-agent's unlisted tool (an internal one we
                        # cannot know) is recorded. Every file and shell tool is allowed to the
                        # proposer, so none of those can land here.
                        if not nested:
                            raise InfrastructureError("Claude Code used an unexpected tool")
                        warnings.setdefault("subagent_unexpected_tools", []).append(
                            block.get("name")
                        )
        if ultracode and not used & {"Workflow", "Agent"}:
            warnings["ultracode_unused"] = (
                "The proposer never called the Workflow or Agent tool; the ultracode keyword "
                "may not have taken effect."
            )
        response = result.get("result")
        if not isinstance(response, str) or not response.strip():
            if not proposer:
                raise InfrastructureError("Claude Code returned no final response")
            # The proposer's deliverable is its files, which the caller checks.
            warnings["empty_final_response"] = True
            response = "(The proposer ended without a final message.)"
        output.write_text(response, encoding="utf-8")
        if warnings:
            write_json(directory / "warnings.json", warnings)
            if proposer:
                print(
                    "Warning: proposer completed with warnings (denied tool actions, sub-agent "
                    f"errors or ultracode notes); see {directory / 'warnings.json'}",
                    file=sys.stderr,
                    flush=True,
                )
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
        raise InfrastructureError(failure_text(error, directory)) from error
    finally:
        record_reasoning(
            directory, backend="claude", enabled=model.get("reasoning_summary", "auto") != "none"
        )


def target_call(
    model,
    prompt,
    directory,
    workspace,
    *,
    access=None,
    deny_read=(),
    sandbox=True,
    cancel_event=None,
):
    """One student call on either backend."""
    backend = model.get("backend", "claude")
    if backend == "claude":
        return claude_call(
            model, prompt, directory, workspace, deny_read=deny_read, cancel_event=cancel_event
        )
    if backend == "codex":
        return codex_call(
            model,
            prompt,
            directory,
            workspace,
            role="student",
            access=access,
            sandbox=sandbox,
            cancel_event=cancel_event,
        )
    raise InfrastructureError(f"Unknown target backend: {backend}")


def codex_call(
    model,
    prompt,
    directory,
    workspace,
    *,
    role="student",
    access=None,
    output_schema=None,
    sandbox=True,
    cancel_event=None,
):
    """A fresh Codex session per call; caller chooses whether the workspace persists.

    With an Access (and sandbox on, not Windows) the call runs under a Codex permission profile
    named after the role; otherwise under the legacy --sandbox flags.
    """
    if role not in ROLES:
        raise ValueError(f"Unknown Codex role: {role}")
    directory, workspace = directory.resolve(), workspace.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    workspace.mkdir(parents=True, exist_ok=True)
    output = directory / "response.txt"
    if output.exists():
        raise InfrastructureError(f"Refusing to reuse model output: {output}")
    local_tools = role == "proposer" or (role == "student" and model.get("tools", True))
    web = model.get("web_search", "disabled" if role == "proposer" else "live")
    overrides = {
        "approval_policy": "never",
        "history.persistence": "none",
        "check_for_update_on_startup": False,
        "features.shell_tool": local_tools,
        **CODEX_TRIMS,
        "web_search": web,
        "model_reasoning_effort": model["effort"],
        "model_reasoning_summary": model.get("reasoning_summary", "auto"),
        "hide_agent_reasoning": False,
    }
    if (model.get("compact_tokens") or 0) > 0:
        overrides["model_auto_compact_token_limit"] = model["compact_tokens"]
    if sys.platform == "win32":
        overrides["windows.sandbox"] = model.get("windows_sandbox", "unelevated")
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
    ]
    arguments = []
    if sandbox and access is not None and os.name != "nt":
        name = f"mh_{role}"
        entries = profile_entries(
            access,
            workspace="read" if role == "judge" else "write",
            executable=model["command"][0],
        )
        arguments = profile_arguments(name, entries, access.network)
        resolved = {
            "sandbox": "permission_profile",
            "profile": name,
            "filesystem": entries,
            "network": bool(access.network),
        }
    else:
        mode = "workspace-write" if local_tools else "read-only"
        writable = []
        for path in granted(access.write) if access else ():
            path.mkdir(parents=True, exist_ok=True)
            if real(path) != workspace:
                writable.append(str(real(path)))
        overrides["sandbox_workspace_write.network_access"] = bool(access and access.network)
        if writable:
            overrides["sandbox_workspace_write.writable_roots"] = writable
        command += ["--sandbox", mode]
        resolved = {
            "sandbox": mode,
            "writable_roots": [str(workspace), *writable] if mode != "read-only" else [],
            "network": bool(access and access.network) and mode != "read-only",
        }
    command += [
        "--model",
        model["model"],
        "--cd",
        str(workspace),
        "--output-last-message",
        str(output),
    ]
    if output_schema:
        command += ["--output-schema", str(Path(output_schema).resolve())]
    for key, value in overrides.items():
        command += ["-c", f"{key}={toml_value(value)}"]
    command += [*arguments, "-"]
    (directory / "prompt.txt").write_text(prompt, encoding="utf-8")
    write_json(
        directory / "request.json",
        {
            "model": model,
            "role": role,
            "proposer": role == "proposer",
            "backend": "codex",
            "access": {**resolved, "requested": access.describe() if access else None},
            "output_schema": str(output_schema) if output_schema else None,
            "requested_overrides": overrides,
            "note": "Requested settings; managed policy can further restrict permissions.",
        },
    )
    try:
        execute(
            command,
            directory,
            cwd=workspace,
            timeout=model["timeout_seconds"],
            stdin=prompt,
            cancel_event=cancel_event,
        )
        events = [
            json.loads(line)
            for line in (directory / "stdout.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        if any(not isinstance(event, dict) for event in events):
            raise ValueError("Malformed Codex event: expected an object")
        if any(not isinstance(event.get("type"), str) for event in events):
            raise ValueError("Malformed Codex event: expected a string type")
        completed = [e for e in events if e["type"] == "turn.completed"]
        write_json(directory / "usage.json", [e.get("usage", {}) for e in completed])
        if not completed or any(e["type"] == "turn.failed" for e in events):
            raise InfrastructureError("Codex did not complete successfully")
        allowed = {"agent_message", "reasoning", "todo_list", "error"}
        if local_tools:
            allowed |= {"command_execution", "file_change"}
        if web != "disabled":
            allowed |= {"web_search", "web_search_call"}
        # A top-level error event (e.g. "Reconnecting...") or an error item is not fatal when the
        # turn completes; keep them as warnings.
        errors = []
        for event in events:
            if event["type"] == "error":
                errors.append(event)
            elif event["type"].startswith("item."):
                item = event.get("item")
                if not isinstance(item, dict) or item.get("type") not in allowed:
                    raise InfrastructureError("Codex used an unexpected tool; inspect stdout.jsonl")
                if item["type"] == "error" and event["type"] == "item.completed":
                    errors.append(item)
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
        if not output.is_file() or not output.read_text(encoding="utf-8").strip():
            raise InfrastructureError("Codex returned no final response")
        if errors or policy_denials:
            # A sandboxed tool action that was denied is part of the trajectory, not a failure.
            write_json(
                directory / "warnings.json", {"errors": errors, "policy_denials": policy_denials}
            )
        if policy_denials and role == "proposer":
            warnings = directory / "warnings.json"
            print(
                f"Warning: proposer completed with denied tool actions; see {warnings}",
                file=sys.stderr,
                flush=True,
            )
        return output.read_text(encoding="utf-8")
    except (OSError, ValueError, InfrastructureError, subprocess.TimeoutExpired) as error:
        write_json(directory / "error.json", {"type": type(error).__name__, "error": str(error)})
        raise InfrastructureError(failure_text(error, directory)) from error
    finally:
        record_reasoning(directory)


# --- Usage and cost -----------------------------------------------------------------------


def count(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        return 0
    return int(value)


def read_events(path):
    events = []
    try:
        with path.open(encoding="utf-8", errors="replace") as stream:
            for line in stream:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if isinstance(event, dict):
                    events.append(event)
    except OSError:
        pass
    return events


def stream_usage(directory, backend):
    """Usage records rebuilt from stdout.jsonl, for a call that ended before usage.json."""
    events = read_events(directory / "stdout.jsonl")
    if backend == "codex":
        return [e.get("usage") or {} for e in events if e.get("type") == "turn.completed"]
    results = [e for e in events if e.get("type") == "result"]
    if results:
        return [{key: results[-1].get(key) for key in ("usage", "total_cost_usd")}]
    # No final result: sum each message's latest counts (snapshots only grow).
    messages, current = {}, None
    for event in events:
        usage, kind = None, event.get("type")
        if kind == "assistant" and isinstance(event.get("message"), dict):
            current = event["message"].get("id", current)
            usage = event["message"].get("usage")
        elif kind == "stream_event" and isinstance(event.get("event"), dict):
            part = event["event"]
            if part.get("type") == "message_start" and isinstance(part.get("message"), dict):
                current = part["message"].get("id")
                usage = part["message"].get("usage")
            elif part.get("type") == "message_delta":
                usage = part.get("usage")
        if isinstance(usage, dict):
            merged = messages.setdefault(current, {})
            for key, value in usage.items():
                merged[key] = max(count(merged.get(key)), count(value))
    return [{"usage": usage} for usage in messages.values()]


def usage_of(directory):
    """Token counts of one recorded call, in one shape for both backends.

    Codex counts are inclusive (input includes cached and cache-write tokens, output includes
    reasoning); Claude reports them separately, so input is their sum here.
    """
    directory = Path(directory)
    try:
        request = read_json(directory / "request.json")
    except (OSError, ValueError):
        request = {}
    backend = request.get("backend") or (
        "claude" if isinstance(request.get("tools"), list) else "codex"
    )
    profile = request.get("model") if isinstance(request.get("model"), dict) else {}
    usage = {
        "backend": backend,
        "model": profile.get("model"),
        "input": 0,
        "cached": 0,
        "cache_write": 0,
        "output": 0,
        "reasoning": 0,
        "reported_cost_usd": None,
    }
    try:
        records = read_json(directory / "usage.json")
    except (OSError, ValueError):
        records = None
    if not isinstance(records, list) or not records:
        # The call ended before reporting its usage (killed, timed out, no final event).
        records = stream_usage(directory, backend)
        usage["partial"] = True
    for record in records:
        if not isinstance(record, dict):
            continue
        if backend == "codex":
            usage["input"] += count(record.get("input_tokens"))
            usage["cached"] += count(record.get("cached_input_tokens"))
            usage["cache_write"] += count(record.get("cache_write_input_tokens"))
            usage["output"] += count(record.get("output_tokens"))
            usage["reasoning"] += count(record.get("reasoning_output_tokens"))
            continue
        tokens = record.get("usage") if isinstance(record.get("usage"), dict) else {}
        cached = count(tokens.get("cache_read_input_tokens"))
        written = count(tokens.get("cache_creation_input_tokens"))
        usage["input"] += count(tokens.get("input_tokens")) + cached + written
        usage["cached"] += cached
        usage["cache_write"] += written
        usage["output"] += count(tokens.get("output_tokens"))
        cost = record.get("total_cost_usd")
        if isinstance(cost, (int, float)) and not isinstance(cost, bool) and cost >= 0:
            usage["reported_cost_usd"] = (usage["reported_cost_usd"] or 0) + cost
    return usage


def price(usage, profile):
    """USD for a usage_of() record; Claude Code's own reported cost wins when present."""
    if usage["backend"] == "claude" and usage.get("reported_cost_usd") is not None:
        return float(usage["reported_cost_usd"])

    def rate(key):
        value = profile.get(key, 0)
        return float(value) if isinstance(value, (int, float)) else 0.0

    fresh = max(usage["input"] - usage["cached"] - usage["cache_write"], 0)
    return (
        fresh * rate("price_input")
        + usage["cached"] * rate("price_cached_input")
        + usage["cache_write"] * rate("price_cache_write")
        + usage["output"] * rate("price_output")
    ) / 1e6


def cost_of(directory, profile):
    """USD cost of one recorded call, priced with that call's profile."""
    return price(usage_of(directory), profile)


# --- Harness episodes ---------------------------------------------------------------------

# The child bootstrap. runtime.py writes it into the episode folder, so the child never needs
# to read the repository; __SETTINGS__ becomes a JSON string literal.
BOOT = r'''"""Harness bootstrap written by runtime.py: runs solve(problem, llm) for the parent."""

import importlib.util
import json
import os
import sys
import threading
import traceback

SETTINGS = json.loads(__SETTINGS__)


class Connection:
    """JSON lines to the parent; replies come back in any order, so each call waits on its id."""

    def __init__(self):
        # Private copies of the pipes; the harness and its subprocesses print to stderr
        # (harness.log) and read an empty stdin, so nothing they do can corrupt the protocol.
        self.reader = os.fdopen(os.dup(0), "r", encoding="utf-8")
        self.writer = os.fdopen(os.dup(1), "w", encoding="utf-8")
        empty = os.open(os.devnull, os.O_RDONLY)
        os.dup2(empty, 0)
        os.close(empty)
        os.dup2(2, 1)
        sys.stdin = open(os.devnull, encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace", line_buffering=True)
        sys.stdout = sys.stderr
        self.lock = threading.Lock()
        self.pending = {}
        self.last = 0
        self.closed = False
        threading.Thread(target=self.receive, daemon=True).start()

    def send(self, message):
        with self.lock:
            self.writer.write(json.dumps(message) + "\n")
            self.writer.flush()

    def receive(self):
        try:
            for line in self.reader:
                reply = json.loads(line)
                with self.lock:
                    slot = self.pending.pop(reply.get("id"), None)
                if slot is not None:
                    slot.append(reply)
                    slot[0].set()
        except (OSError, ValueError, AttributeError):
            pass
        with self.lock:
            self.closed = True
            slots, self.pending = list(self.pending.values()), {}
        for slot in slots:
            slot.append({"error": "The controller closed the connection", "kind": "infrastructure"})
            slot[0].set()

    def call(self, prompt, model, effort):
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("llm expects a nonempty string prompt")
        for name, value in (("model", model), ("effort", effort)):
            if value is not None and not isinstance(value, str):
                raise ValueError(f"llm {name} must be a string or None")
        slot = [threading.Event()]
        with self.lock:
            if self.closed:
                raise RuntimeError("The controller closed the connection")
            self.last += 1
            self.pending[self.last] = slot
            request = {"type": "call", "id": self.last, "prompt": prompt}
            request.update(model=model, effort=effort)
            self.writer.write(json.dumps(request) + "\n")
            self.writer.flush()
        slot[0].wait()
        reply = slot[1]
        if "error" not in reply:
            return reply["text"]
        if reply.get("kind") == "limit":
            raise RuntimeError("Target call limit exceeded")
        if reply.get("kind") == "invalid":
            raise ValueError(reply["error"])
        raise RuntimeError(reply["error"])


def main():
    connection = Connection()
    connection.send({"type": "ready", "pid": os.getpid()})

    def llm(prompt, model=None, effort=None):
        return connection.call(prompt, model, effort)

    llm.models = list(SETTINGS["models"])
    try:
        with open("problem.md", encoding="utf-8", newline="") as stream:
            problem = stream.read()
        source = os.path.abspath(sys.argv[1])
        sys.path.insert(0, os.path.dirname(source))
        spec = importlib.util.spec_from_file_location("harness", source)
        harness = importlib.util.module_from_spec(spec)
        sys.modules["harness"] = harness
        spec.loader.exec_module(harness)
        proof = harness.solve(problem, llm)
        if not isinstance(proof, str) or not proof.strip():
            raise ValueError("Harness returned an empty or non-string proof")
        done = {"type": "done", "status": "ok", "proof": proof}
    except BaseException as error:  # noqa: BLE001 -- generated code can raise SystemExit too.
        traceback.print_exc()
        done = {"type": "done", "status": "candidate_error"}
        done["error"] = f"{type(error).__name__}: {error}"
    connection.send(done)
    sys.stderr.flush()
    # The result is sent; threads the harness left running must not keep the process alive.
    os._exit(0)


main()
'''


def copy_files(source, target, limit=COPY_LIMIT):
    """Copy regular files of at most limit bytes; return the skipped ones (links, special files,
    larger or unreadable files). Only a failure to write the copy raises."""
    skipped = []
    for folder, folders, files in os.walk(source):
        here = Path(folder)
        relative = here.relative_to(source)
        (target / relative).mkdir(parents=True, exist_ok=True)
        for name in list(folders):
            if (here / name).is_symlink():
                folders.remove(name)
                skipped.append((relative / name).as_posix())
        for name in files:
            try:
                info = (here / name).lstat()
                if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
                    raise OSError("not copied")
                stream = (here / name).open("rb")
            except OSError:
                skipped.append((relative / name).as_posix())
                continue
            with stream, (target / relative / name).open("wb") as copy:
                shutil.copyfileobj(stream, copy)
    return skipped


def child_environment():
    """The harness child gets no API keys or tokens from the controller's environment."""
    names = {
        "PATH",
        "HOME",
        "USER",
        "LOGNAME",
        "SHELL",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "TZ",
        "CODEX_HOME",
        "SYSTEMROOT",
        "WINDIR",
        "COMSPEC",
        "PATHEXT",
        "TEMP",
        "TMP",
        "USERPROFILE",
    }
    environment = {key: value for key, value in os.environ.items() if key.upper() in names}
    return {**environment, "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"}


class Episode:
    """One harness run on one problem: a sandboxed child process, and the model calls it asks
    for, which this process makes, counts, limits and kills."""

    def __init__(self, source, problem, students, limits, directory, **options):
        self.source = Path(source).resolve()
        self.problem = problem
        self.students = {student["model"]: dict(student) for student in students}
        if not students or len(self.students) != len(students):
            raise ValueError("run_harness needs one or more students with distinct model names")
        self.names = list(self.students)
        self.max_calls = limits.get("max_calls", 0)
        self.timeout = limits.get("problem_timeout_seconds", 0)
        self.parallel = max(1, limits.get("max_parallel_calls") or 1)
        self.directory = Path(directory).resolve()
        self.sandbox_root = Path(options["sandbox_root"]).resolve()
        self.sandbox = options["sandbox"] and sandbox_available()
        self.cancel_event = options["cancel_event"]
        self.deny_read = [*options["deny_read"], ROOT, self.sandbox_root]
        self.warnings = []
        if options["sandbox"] and not self.sandbox:
            self.warnings.append(
                "No OS sandbox: codex is not on PATH or this is Windows; the harness ran "
                "unsandboxed"
            )
        elif not options["sandbox"]:
            self.warnings.append("OS sandbox disabled (search.sandbox: false)")
        self.events = queue.Queue()
        self.outbox = queue.Queue()
        self.stop = threading.Event()
        self.process = self.episode = self.work = None
        self.threads = []
        self.accepted = 0  # calls accepted for max_calls, started or waiting
        self.started = []  # (number, model name, profile) in start order, retries included
        self.numbers = threading.Lock()  # guards self.started: retries start in call threads
        self.waiting = deque()  # (child id, model name, profile, prompt)
        self.running = {}  # first attempt's number -> (child id, thread), until its reply
        self.retrying = {}  # first attempt's number -> why it waits to retry (call threads)
        self.failure = None
        self.failed_at = None
        self.ready = False
        self.outcome = None
        self.done_at = None
        self.broken = None
        self.launched_at = None
        self.child_pid = None  # the harness interpreter, from its ready message
        self.next_check = 0.0
        self.gone_at = None
        self.crashed = False

    def run(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        started = time.monotonic()
        interrupted, ending = None, None
        if self.cancel_event is not None and self.cancel_event.is_set():
            return self.record(("infrastructure_error", "Evaluation cancelled"), started)
        try:
            self.prepare()
            self.launch()
            ending = self.loop()
        except KeyboardInterrupt as error:
            interrupted, ending = error, ("infrastructure_error", "Interrupted")
        except (OSError, ValueError) as error:
            ending = ("infrastructure_error", f"{type(error).__name__}: {error}")
        finally:
            self.shutdown()
        if ending is None or (ending[0] == "timeout" and (self.failure or not self.ready)):
            # A failed call or a harness that never started leaves the episode unscored, even
            # when the deadline passed afterwards.
            ending = self.ending()
        result = self.record(ending, started)
        if interrupted is not None:
            raise interrupted
        return result

    def prepare(self):
        self.sandbox_root.mkdir(parents=True, exist_ok=True)
        self.episode = Path(
            tempfile.mkdtemp(prefix=f"{self.directory.name}-", dir=self.sandbox_root)
        ).resolve()
        shutil.copytree(
            self.source.parent,
            self.episode / "bundle",
            ignore=shutil.ignore_patterns(".work", "__pycache__"),
            symlinks=True,
        )
        self.work = self.episode / "work"
        self.work.mkdir()
        (self.work / "problem.md").write_text(self.problem, encoding="utf-8", newline="")
        settings = json.dumps({"models": self.names})
        boot = self.episode / "boot.py"
        boot.write_text(BOOT.replace("__SETTINGS__", repr(settings)), encoding="utf-8")

    def launch(self):
        boot, harness = self.episode / "boot.py", self.episode / "bundle" / self.source.name
        python = os.path.realpath(getattr(sys, "_base_executable", None) or sys.executable)
        command = [python, "-I", "-B", "-X", "utf8", str(boot), str(harness)]
        if self.sandbox:
            codex = shutil.which("codex")
            access = Access(read=(self.episode / "bundle", boot), write=(self.work,))
            profile = profile_arguments("mh_harness", profile_entries(access, executable=codex))
            command = [codex, "sandbox", "-P", "mh_harness", "-C", str(self.work), *profile]
            command += ["--", python, "-I", "-B", "-X", "utf8", str(boot), str(harness)]
        write_json(
            self.directory / "launch.json",
            {
                "command": command,
                "cwd": str(self.work),
                "episode": str(self.episode),
                "sandbox": "codex" if self.sandbox else "none",
                "students": [
                    {key: student.get(key) for key in ("model", "backend", "effort")}
                    for student in self.students.values()
                ],
                "limits": {
                    "max_calls": self.max_calls,
                    "problem_timeout_seconds": self.timeout,
                    "max_parallel_calls": self.parallel,
                },
            },
        )
        self.launched_at = time.monotonic()
        self.process = subprocess.Popen(
            command,
            cwd=self.work,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=os.name != "nt",
            env=child_environment(),
        )
        log = (self.directory / "harness.log").open("wb")
        # Each pipe belongs to one thread, which closes it when done.
        for target, arguments in (
            (self.read_child, ()),
            (self.write_child, ()),
            (self.copy_log, (log,)),
        ):
            thread = threading.Thread(target=target, args=arguments, daemon=True)
            thread.start()
            self.threads.append(thread)

    def read_child(self):
        with self.process.stdout as stream:
            for line in stream:
                self.events.put(("line", line))
        self.events.put(("eof", None))

    def write_child(self):
        with self.process.stdin as stream:
            while (message := self.outbox.get()) is not None:
                try:
                    stream.write((json.dumps(message) + "\n").encode("utf-8"))
                    stream.flush()
                except OSError:
                    return  # The child is gone.

    def copy_log(self, log):
        # A pipe, not an inherited file: the sandbox may refuse writes to files it cannot open.
        with log, self.process.stderr as stream:
            for chunk in iter(lambda: stream.read1(65536), b""):
                log.write(chunk)
                log.flush()

    def loop(self):
        """Serve the child until it exits; return an ending that overrides its own result."""
        deadline = self.launched_at + self.timeout if self.timeout else None
        while True:
            now = time.monotonic()
            if deadline is not None and now >= deadline:
                waiting = list(self.retrying.values())
                if waiting:
                    # A failed call leaves the episode unscored, also while it waits to retry.
                    return (
                        "infrastructure_error",
                        f"Whole-problem time limit exceeded while {waiting[0]}",
                    )
                return "timeout", "Whole-problem time limit exceeded"
            if self.cancel_event is not None and self.cancel_event.is_set():
                return "infrastructure_error", "Evaluation cancelled"
            if self.failure and now - self.failed_at > FAILURE_GRACE:
                return None
            if not self.ready and now - self.launched_at > START_GRACE:
                return None  # A sandbox that blocks the interpreter can leave it hanging.
            if self.broken or (self.outcome and now - self.done_at > DONE_GRACE):
                return None
            if self.ready and self.outcome is None and now >= self.next_check:
                # A crashed interpreter can sit in "exiting" for good while its pipes stay
                # open, so the end of the output never comes; without a deadline the episode
                # would wait forever.
                self.next_check = now + 2
                if not self.child_alive():
                    self.gone_at = self.gone_at or now
                elif self.gone_at is not None:
                    self.gone_at = None
            if self.gone_at is not None and now - self.gone_at > EXIT_GRACE:
                self.crashed = True
                return None
            try:
                kind, value = self.events.get(timeout=0.2)
            except queue.Empty:
                continue
            if kind == "eof":
                return None
            if kind == "line":
                self.receive(value)
            else:
                self.finish(*value)

    def receive(self, line):
        try:
            message = json.loads(line)
            kind = message["type"]
        except (ValueError, TypeError, KeyError):
            self.broken = "The harness process broke the llm protocol"
            return
        if kind == "ready":
            self.ready = True
            pid = message.get("pid")
            self.child_pid = pid if isinstance(pid, int) and pid > 0 else None
        elif kind == "done" and self.outcome is None:
            self.outcome, self.done_at = message, time.monotonic()
        elif kind == "call" and isinstance(message.get("id"), int):
            self.request(message)
        elif kind != "done":
            self.broken = "The harness process broke the llm protocol"

    def child_alive(self):
        """False once the harness interpreter has exited or is stuck exiting."""
        if self.process.poll() is not None:
            return False
        if self.child_pid is None or os.name == "nt":
            return True
        try:
            state = subprocess.run(
                ["ps", "-o", "stat=", "-p", str(self.child_pid)],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            ).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return True  # Cannot tell; the deadline, if any, still applies.
        return bool(state) and "E" not in state and "Z" not in state

    def reply(self, identifier, text=None, error=None, kind=None):
        message = {"type": "reply", "id": identifier}
        message.update({"text": text} if error is None else {"error": error, "kind": kind})
        self.outbox.put(message)

    def invalid(self, prompt, name, effort):
        if not isinstance(prompt, str) or not prompt.strip():
            return "llm expects a nonempty string prompt"
        try:
            prompt.encode("utf-8")
        except UnicodeEncodeError:
            return "llm prompt is not valid Unicode text"
        if name is not None and name not in self.students:
            return f"Unknown model {name!r}; llm.models is {self.names}"
        backend = self.students[name or self.names[0]].get("backend", "claude")
        efforts = EFFORTS.get(backend, ())
        if effort is not None and effort not in efforts:
            return f"Unknown effort {effort!r} for {backend}; choose one of {list(efforts)}"
        return None

    def request(self, message):
        identifier = message["id"]
        if self.failure or self.outcome is not None:
            error = self.failure or "The harness has already returned"
            self.reply(identifier, error=error, kind="infrastructure")
            return
        prompt, name, effort = message.get("prompt"), message.get("model"), message.get("effort")
        problem = self.invalid(prompt, name, effort)
        if problem:
            self.reply(identifier, error=problem, kind="invalid")
            return
        # The counter lives here, so a harness cannot bypass it.
        if self.max_calls and self.accepted >= self.max_calls:
            self.reply(identifier, error="Target call limit exceeded", kind="limit")
            return
        self.accepted += 1
        name = name or self.names[0]
        profile = {**self.students[name], **({"effort": effort} if effort else {})}
        self.waiting.append((identifier, name, profile, prompt))
        self.start_waiting()

    def start_waiting(self):
        while (
            self.waiting
            and len(self.running) < self.parallel
            and not self.stop.is_set()
            and self.outcome is None
        ):
            identifier, name, profile, prompt = self.waiting.popleft()
            number = self.number(name, profile)
            thread = threading.Thread(target=self.call, args=(number, name, profile, prompt))
            self.running[number] = (identifier, thread)
            thread.start()

    def number(self, name, profile):
        """The next call-NNN number, in start order; every attempt is a started call."""
        with self.numbers:
            number = len(self.started) + 1
            self.started.append((number, name, profile))
            return number

    def call(self, first, name, profile, prompt):
        """One llm() request: the first attempt (call `first`) and its retries, each in a new
        call-NNN folder. Runs in its own thread; the loop gets exactly one reply when it is
        settled, whatever happens here (the harness's llm() blocks until then)."""
        number, attempts, reply = first, 1, None
        try:
            while True:
                try:
                    text = target_call(
                        profile,
                        prompt,
                        self.directory / f"call-{number:03d}",
                        self.work,
                        access=Access(write=(self.work,)),
                        deny_read=self.deny_read,
                        sandbox=self.sandbox,
                        cancel_event=self.stop,
                    )
                    reply = (first, number, attempts, text, None)
                    return
                except BaseException as error:  # noqa: BLE001 -- every outcome reaches the loop.
                    detail = str(error) if isinstance(error, InfrastructureError) else repr(error)
                    reply = (first, number, attempts, None, detail)
                    if (
                        attempts > CALL_RETRIES
                        or not retryable(error)
                        or not self.retry_wait(first, number, attempts, detail)
                    ):
                        return
                if self.stop.is_set() or self.outcome is not None:
                    return
                failed = number
                number, attempts = self.number(name, profile), attempts + 1
                # Still a failed request until this attempt succeeds (see loop's deadline).
                self.retrying[first] = (
                    f"call-{number:03d} was retrying after call-{failed:03d} failed: {detail}"
                )
        except BaseException as error:  # noqa: BLE001 -- e.g. a failed write in retry_wait.
            if reply is None:
                reply = (first, number, attempts, None, repr(error))
        finally:
            self.retrying.pop(first, None)
            self.events.put(("reply", reply))

    def retry_wait(self, first, number, attempts, detail):
        """Wait before retrying a failed attempt; False if the episode ends meanwhile (a cancel,
        the deadline, an interrupt or another call's failure set self.stop)."""
        delay = RETRY_DELAYS[min(attempts - 1, len(RETRY_DELAYS) - 1)] if RETRY_DELAYS else 0
        message = (
            f"call-{number:03d} failed (attempt {attempts} of {CALL_RETRIES + 1}); retrying in "
            f"{delay:g} s: {detail}"
        )
        self.warnings.append(message)
        self.retrying[first] = f"call-{number:03d} was waiting to retry after: {detail}"
        try:
            print(f"Warning: {self.directory}: {message}", file=sys.stderr, flush=True)
        except (OSError, ValueError):
            pass  # A closed or full log must not stop the retry; result.json keeps the warning.
        deadline = time.monotonic() + delay
        while True:
            if self.stop.is_set() or self.outcome is not None:
                return False
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return True
            # Poll every second at most, so that a cancel or a deadline ends the wait.
            self.stop.wait(min(1.0, remaining))

    def finish(self, first, number, attempts, text, error):
        identifier, _ = self.running.pop(first)
        if self.outcome is not None:
            return  # The harness returned without this answer; it does not change the result.
        if error is None and not self.failure:
            self.reply(identifier, text=text)
        else:
            if not self.failure:
                # The episode is an infrastructure error now: stop paying for the others.
                tried = f" (after {attempts} attempts)" if attempts > 1 else ""
                self.failure = f"call-{number:03d} failed: {error}{tried}"
                self.failed_at = time.monotonic()
                self.stop.set()
                while self.waiting:
                    self.reply(self.waiting.popleft()[0], error=self.failure, kind="infrastructure")
            self.reply(identifier, error=self.failure, kind="infrastructure")
        self.start_waiting()

    def shutdown(self):
        """Kill the child's process group and every in-flight CLI call, then wait for them."""
        if self.process is not None:
            stop_process(self.process)
        self.stop.set()
        for _, thread in list(self.running.values()):
            thread.join()
        self.outbox.put(None)
        for thread in self.threads:
            # A process the harness detached from its group may hold the log pipe open; its
            # (daemon) thread then finishes the log later instead of holding up the result.
            thread.join(timeout=5)

    def ending(self):
        """Status and error when the child ended on its own."""
        if self.failure:
            return "infrastructure_error", self.failure
        code = self.process.returncode
        if not self.ready:
            return (
                "infrastructure_error",
                f"The harness process did not start (exit code {code}); see harness.log",
            )
        if self.broken:
            return "candidate_error", self.broken
        if self.outcome is None and self.crashed:
            return "candidate_error", "The harness process died without a result; see harness.log"
        if self.outcome is None:
            return (
                "candidate_error",
                f"The harness process exited without a result (exit code {code}); see harness.log",
            )
        proof = self.outcome.get("proof")
        if self.outcome.get("status") == "ok" and isinstance(proof, str) and proof.strip():
            return "ok", None
        return "candidate_error", str(self.outcome.get("error") or "The harness returned no proof")

    def usage(self):
        totals = {
            name: {
                "backend": student.get("backend", "claude"),
                "calls": 0,
                "input": 0,
                "cached": 0,
                "cache_write": 0,
                "output": 0,
                "reasoning": 0,
                "cost_usd": 0.0,
                "partial": False,
            }
            for name, student in self.students.items()
        }
        for number, name, profile in self.started:
            directory = self.directory / f"call-{number:03d}"
            if (
                not (directory / "reasoning.json").is_file()
                and (directory / "stdout.jsonl").exists()
            ):
                record_reasoning(directory, backend=totals[name]["backend"])
            usage, total = usage_of(directory), totals[name]
            total["calls"] += 1
            for key in ("input", "cached", "cache_write", "output", "reasoning"):
                total[key] += usage[key]
            total["cost_usd"] += price(usage, profile)
            total["partial"] = total["partial"] or bool(usage.get("partial"))
        for total in totals.values():
            total["cost_usd"] = round(total["cost_usd"], 6)
        return totals

    def record(self, ending, started):
        status, error = ending
        seconds = time.monotonic() - started
        copied = self.episode is None
        if self.work is not None and self.work.is_dir():
            try:
                skipped = copy_files(self.work, self.directory / "work")
                copied = True
                if skipped:
                    self.warnings.append(
                        f"Work files not copied (links, special or > 20 MB): {skipped}"
                    )
            except OSError as problem:
                self.warnings.append(f"Work folder not copied ({problem}); kept {self.episode}")
        if status == "ok":
            (self.directory / "proof.md").write_text(self.outcome["proof"], encoding="utf-8")
        usage = self.usage()
        result = {"status": status, **({"error": error} if error else {})}
        result.update(
            calls=len(self.started),
            seconds=round(seconds, 3),
            usage=usage,
            cost_usd=round(sum(total["cost_usd"] for total in usage.values()), 6),
            sandbox="codex" if self.sandbox else "none",
        )
        if self.warnings:
            result["warnings"] = self.warnings
        write_json(self.directory / "result.json", result)
        if copied and self.episode is not None:
            shutil.rmtree(self.episode, ignore_errors=True)
        return result


def run_harness(
    source,
    problem,
    students,
    limits,
    directory,
    *,
    sandbox_root,
    sandbox=True,
    cancel_event=None,
    deny_read=(),
):
    """Run solve(problem, llm) from the frozen source in a sandboxed child process.

    students: [target, target2?] profiles, default first; llm's model names are their "model".
    limits: max_calls, problem_timeout_seconds, max_parallel_calls. directory: the solver-NNN
    folder. deny_read: folders a Claude student's shell must not read (ROOT and sandbox_root are
    always added). Only this process writes result.json, so a harness cannot forge its result.
    """
    episode = Episode(
        source,
        problem,
        students,
        limits,
        directory,
        sandbox_root=sandbox_root,
        sandbox=sandbox,
        cancel_event=cancel_event,
        deny_read=deny_read,
    )
    return episode.run()
