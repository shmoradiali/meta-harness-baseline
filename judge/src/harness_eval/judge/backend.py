from __future__ import annotations

import copy
import json
import subprocess
import tempfile
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel

from harness_eval.judge.models import (
    FailureKind,
    ModelConfiguration,
    RequestKind,
    TokenUsage,
)


@dataclass(frozen=True, slots=True)
class BackendRequest:
    kind: RequestKind
    instructions: str
    serialized_payload: str
    response_schema: dict[str, Any]
    model_configuration: ModelConfiguration
    request_id: str


@dataclass(frozen=True, slots=True)
class BackendCallResult:
    parsed_output: object
    raw_output: object
    usage: TokenUsage
    latency_ms: float
    configured_model: str
    effective_model: str | None = None
    configured_service_tier: str = "default"
    effective_service_tier: str | None = None
    response_id: str | None = None
    refusal: bool = False
    incomplete: bool = False
    prohibited_tool_activity: bool = False


class BackendError(RuntimeError):
    def __init__(self, kind: FailureKind, message: str, *, retryable: bool) -> None:
        super().__init__(message)
        self.kind = kind
        self.safe_message = message
        self.retryable = retryable


class JudgeBackend(Protocol):
    name: str

    def call(self, request: BackendRequest) -> BackendCallResult: ...


class ScriptedJudgeBackend:
    """Deterministic backend used by tests and offline demonstrations."""

    name = "scripted"

    def __init__(self, script: Sequence[object]) -> None:
        self._script = list(script)
        self.requests: list[BackendRequest] = []

    def call(self, request: BackendRequest) -> BackendCallResult:
        self.requests.append(request)
        if not self._script:
            raise AssertionError("scripted backend received an unexpected request")
        step = self._script.pop(0)
        if isinstance(step, BaseException):
            raise step
        if isinstance(step, BackendCallResult):
            return step
        if isinstance(step, BaseModel):
            parsed: object = step.model_dump(mode="json")
        elif isinstance(step, Mapping):
            parsed = copy.deepcopy(dict(step))
        else:
            parsed = step
        return BackendCallResult(
            parsed_output=parsed,
            raw_output=copy.deepcopy(parsed),
            usage=TokenUsage.zero(),
            latency_ms=0.0,
            configured_model=request.model_configuration.model,
            effective_model=request.model_configuration.model,
            configured_service_tier=request.model_configuration.service_tier,
            effective_service_tier=request.model_configuration.service_tier,
            response_id=f"scripted-{len(self.requests):04d}",
        )

    @property
    def remaining_steps(self) -> int:
        return len(self._script)


class OpenAIResponsesJudgeBackend:
    """Fresh, stateless OpenAI Responses API backend with no tools exposed."""

    name = "openai"

    def __init__(self, client: Any | None = None) -> None:
        self._client = client

    def call(self, request: BackendRequest) -> BackendCallResult:
        started = time.perf_counter()
        try:
            client = self._client
            if client is None:
                from openai import OpenAI

                # The SDK reads OPENAI_API_KEY from the environment. No credential is
                # accepted from config, arguments, or persisted request metadata.
                client = OpenAI(max_retries=0)
            if hasattr(client, "with_options"):
                client = client.with_options(
                    timeout=request.model_configuration.timeout_seconds,
                    max_retries=0,
                )
            responses: Any = client.responses
            response: Any = responses.create(
                model=request.model_configuration.model,
                instructions=request.instructions,
                input=request.serialized_payload,
                text={"format": request.response_schema},
                reasoning={"effort": request.model_configuration.reasoning_effort},
                max_output_tokens=request.model_configuration.max_output_tokens,
                service_tier=request.model_configuration.service_tier,
                store=False,
                tools=[],
                tool_choice="none",
                parallel_tool_calls=False,
                truncation="disabled",
            )
        except Exception as exc:  # provider exception types vary by SDK release
            raise _safe_backend_error(exc) from exc

        elapsed_ms = (time.perf_counter() - started) * 1000
        response_dict = _to_jsonable(response)
        output_text = getattr(response, "output_text", None)
        if output_text is None and isinstance(response_dict, Mapping):
            output_text = response_dict.get("output_text")
        output_text = output_text if isinstance(output_text, str) else ""

        refusal, prohibited_tools = _inspect_output(response_dict)
        status = _value(response, response_dict, "status")
        incomplete_details = _value(response, response_dict, "incomplete_details")
        error = _value(response, response_dict, "error")
        incomplete = status != "completed" or incomplete_details is not None or error is not None

        try:
            parsed_output: object = json.loads(output_text)
        except json.JSONDecodeError:
            parsed_output = output_text

        usage = _extract_usage(_value(response, response_dict, "usage"))
        configured_model = request.model_configuration.model
        effective_model = _optional_string(_value(response, response_dict, "model"))
        effective_service_tier = _optional_string(_value(response, response_dict, "service_tier"))
        response_id = _optional_string(_value(response, response_dict, "id"))
        raw_output = {
            "output_text": output_text,
            "provider_response": _strip_hidden_reasoning(response_dict),
        }
        return BackendCallResult(
            parsed_output=parsed_output,
            raw_output=raw_output,
            usage=usage,
            latency_ms=elapsed_ms,
            configured_model=configured_model,
            effective_model=effective_model,
            configured_service_tier=request.model_configuration.service_tier,
            effective_service_tier=effective_service_tier,
            response_id=response_id,
            refusal=refusal,
            incomplete=incomplete,
            prohibited_tool_activity=prohibited_tools,
        )


class CodexCLIJudgeBackend:
    """Fresh, ephemeral Codex CLI backend constrained to structured read-only turns."""

    name = "codex"

    def __init__(self, executable: str = "codex") -> None:
        if not executable.strip():
            raise ValueError("Codex executable must not be blank")
        self.executable = executable

    def call(self, request: BackendRequest) -> BackendCallResult:
        if request.model_configuration.reasoning_effort == "none":
            raise BackendError(
                FailureKind.PROVIDER_FAILURE,
                "Codex CLI does not support reasoning effort 'none'",
                retryable=False,
            )

        started = time.perf_counter()
        with tempfile.TemporaryDirectory(prefix="harness-eval-codex-") as temporary_name:
            temporary = Path(temporary_name)
            workspace = temporary / "workspace"
            workspace.mkdir()
            schema_path = temporary / "response-schema.json"
            output_path = temporary / "final-response.json"
            schema_path.write_text(
                json.dumps(
                    _codex_output_schema(request.response_schema),
                    ensure_ascii=False,
                    allow_nan=False,
                    sort_keys=True,
                ),
                encoding="utf-8",
                errors="strict",
                newline="\n",
            )
            command = _codex_command(
                executable=self.executable,
                request=request,
                workspace=workspace,
                schema_path=schema_path,
                output_path=output_path,
            )
            try:
                completed = subprocess.run(
                    command,
                    check=False,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    input=request.instructions + request.serialized_payload,
                    timeout=request.model_configuration.timeout_seconds,
                    cwd=workspace,
                )
            except subprocess.TimeoutExpired as exc:
                raise BackendError(
                    FailureKind.TIMEOUT,
                    "Codex CLI request timed out",
                    retryable=True,
                ) from exc
            except OSError as exc:
                raise BackendError(
                    FailureKind.PROVIDER_FAILURE,
                    f"Codex CLI could not be launched ({type(exc).__name__})",
                    retryable=False,
                ) from exc

            if completed.returncode != 0:
                raise _safe_codex_backend_error(completed.stdout, completed.stderr)

            output_text = _read_codex_output(output_path)
            events, malformed_events = _parse_codex_events(completed.stdout)

        elapsed_ms = (time.perf_counter() - started) * 1000
        try:
            parsed_output: object = json.loads(output_text)
        except json.JSONDecodeError:
            parsed_output = output_text

        return BackendCallResult(
            parsed_output=parsed_output,
            raw_output={
                "output_text": output_text,
                "codex_events": _sanitize_codex_events(events),
                "stderr_present": bool(completed.stderr.strip()),
            },
            usage=_extract_codex_usage(events),
            latency_ms=elapsed_ms,
            configured_model=request.model_configuration.model,
            effective_model=_codex_effective_model(events),
            configured_service_tier=request.model_configuration.service_tier,
            effective_service_tier=_codex_effective_service_tier(events),
            response_id=_codex_thread_id(events),
            incomplete=(
                malformed_events
                or not output_text
                or not any(event.get("type") == "turn.completed" for event in events)
            ),
            prohibited_tool_activity=_codex_used_tool(events),
        )


def _codex_command(
    *,
    executable: str,
    request: BackendRequest,
    workspace: Path,
    schema_path: Path,
    output_path: Path,
) -> list[str]:
    model_configuration = request.model_configuration
    config_overrides = (
        'approval_policy="never"',
        "agents.enabled=false",
        "check_for_update_on_startup=false",
        "features.hooks=false",
        "features.memories=false",
        "features.multi_agent=false",
        "features.personality=false",
        "features.plugins=false",
        "features.remote_plugin=false",
        "features.shell_tool=false",
        "features.skill_mcp_dependency_install=false",
        'history.persistence="none"',
        "hide_agent_reasoning=true",
        f'model_reasoning_effort="{model_configuration.reasoning_effort}"',
        'model_reasoning_summary="none"',
        'personality="none"',
        f'service_tier="{model_configuration.service_tier}"',
        "tools.view_image=false",
        "tools.web_search=false",
        'web_search="disabled"',
    )
    command = [
        executable,
        "exec",
        "--ephemeral",
        "--ignore-user-config",
        "--ignore-rules",
        "--sandbox",
        "read-only",
        "--skip-git-repo-check",
        "--color",
        "never",
        "--json",
        "--model",
        model_configuration.model,
        "--cd",
        str(workspace),
        "--output-schema",
        str(schema_path),
        "--output-last-message",
        str(output_path),
    ]
    for override in config_overrides:
        command.extend(("--config", override))
    command.append("-")
    return command


def _codex_output_schema(response_schema: Mapping[str, Any]) -> object:
    schema = response_schema.get("schema")
    if not isinstance(schema, Mapping):
        raise BackendError(
            FailureKind.PROVIDER_FAILURE,
            "Codex CLI received an invalid response schema",
            retryable=False,
        )
    return _to_jsonable(schema)


def _read_codex_output(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="strict")
    except (OSError, UnicodeError):
        return ""


def _parse_codex_events(stdout: str) -> tuple[list[dict[str, Any]], bool]:
    events: list[dict[str, Any]] = []
    malformed = False
    for line in stdout.splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            malformed = True
            continue
        if not isinstance(event, dict):
            malformed = True
            continue
        events.append(event)
    return events, malformed


def _codex_used_tool(events: Sequence[Mapping[str, Any]]) -> bool:
    allowed_item_types = {"agent_message", "reasoning"}
    for event in events:
        if not str(event.get("type", "")).startswith("item."):
            continue
        item = event.get("item")
        if isinstance(item, Mapping):
            item_type = item.get("type")
            if isinstance(item_type, str) and item_type not in allowed_item_types:
                return True
    return False


def _extract_codex_usage(events: Sequence[Mapping[str, Any]]) -> TokenUsage:
    for event in reversed(events):
        if event.get("type") != "turn.completed":
            continue
        usage = event.get("usage")
        if not isinstance(usage, Mapping):
            continue
        input_tokens = _nonnegative_int(usage.get("input_tokens"))
        output_tokens = _nonnegative_int(usage.get("output_tokens"))
        reported_total = _nonnegative_int(usage.get("total_tokens"))
        return TokenUsage(
            input_tokens=input_tokens,
            cached_input_tokens=_nonnegative_int(usage.get("cached_input_tokens")),
            output_tokens=output_tokens,
            reasoning_output_tokens=_nonnegative_int(usage.get("reasoning_output_tokens")),
            total_tokens=reported_total or input_tokens + output_tokens,
        )
    return TokenUsage.zero()


def _codex_thread_id(events: Sequence[Mapping[str, Any]]) -> str | None:
    return _codex_event_string(events, event_type="thread.started", field="thread_id")


def _codex_effective_model(events: Sequence[Mapping[str, Any]]) -> str | None:
    return _codex_event_string(events, event_type="thread.started", field="model")


def _codex_effective_service_tier(events: Sequence[Mapping[str, Any]]) -> str | None:
    return _codex_event_string(events, event_type="thread.started", field="service_tier")


def _codex_event_string(
    events: Sequence[Mapping[str, Any]], *, event_type: str, field: str
) -> str | None:
    for event in events:
        if event.get("type") == event_type:
            return _optional_string(event.get(field))
    return None


def _sanitize_codex_events(events: Sequence[Mapping[str, Any]]) -> list[object]:
    return [_sanitize_codex_event(event) for event in events]


def _sanitize_codex_event(value: object) -> object:
    if isinstance(value, Mapping):
        event_type = value.get("type")
        if event_type in {"error", "turn.failed"}:
            return {"type": event_type}
        if event_type == "reasoning":
            return {
                str(key): _sanitize_codex_event(item)
                for key, item in value.items()
                if key in {"id", "status", "type"}
            }
        if isinstance(event_type, str) and event_type not in {
            "agent_message",
            "item.completed",
            "item.started",
            "item.updated",
            "thread.started",
            "turn.completed",
            "turn.started",
        }:
            return {
                str(key): _sanitize_codex_event(item)
                for key, item in value.items()
                if key in {"id", "status", "type"}
            }
        return {str(key): _sanitize_codex_event(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_sanitize_codex_event(item) for item in value]
    return value


def _safe_codex_backend_error(stdout: str, stderr: str) -> BackendError:
    diagnostic = f"{stdout}\n{stderr}".lower()
    transient_markers = (
        "connection",
        "network",
        "rate limit",
        "server error",
        "stream disconnected",
        "temporarily unavailable",
        "timed out",
    )
    if any(marker in diagnostic for marker in transient_markers):
        return BackendError(
            FailureKind.TRANSIENT_PROVIDER_FAILURE,
            "transient Codex CLI request failure",
            retryable=True,
        )
    return BackendError(
        FailureKind.PROVIDER_FAILURE,
        "Codex CLI request failed",
        retryable=False,
    )


def _safe_backend_error(exc: Exception) -> BackendError:
    name = type(exc).__name__
    if name in {"APITimeoutError", "TimeoutError"}:
        return BackendError(FailureKind.TIMEOUT, "provider request timed out", retryable=True)
    transient_names = {
        "APIConnectionError",
        "InternalServerError",
        "RateLimitError",
        "ServiceUnavailableError",
    }
    if name in transient_names:
        return BackendError(
            FailureKind.TRANSIENT_PROVIDER_FAILURE,
            f"transient provider failure ({name})",
            retryable=True,
        )
    return BackendError(
        FailureKind.PROVIDER_FAILURE,
        f"provider request failed ({name})",
        retryable=False,
    )


def _to_jsonable(value: object) -> object:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        return model_dump(mode="json")
    if isinstance(value, Mapping):
        return {str(key): _to_jsonable(item) for key, item in value.items()}
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return [_to_jsonable(item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return repr(value)


def _value(source: object, as_dict: object, field: str) -> object:
    value = getattr(source, field, None)
    if value is not None:
        return value
    if isinstance(as_dict, Mapping):
        return as_dict.get(field)
    return None


def _optional_string(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _inspect_output(response: object) -> tuple[bool, bool]:
    if not isinstance(response, Mapping):
        return False, False
    output = response.get("output", [])
    if not isinstance(output, list):
        return False, False
    refusal = False
    prohibited = False
    for item in output:
        if not isinstance(item, Mapping):
            continue
        item_type = item.get("type")
        if item_type not in {"message", "reasoning"}:
            prohibited = True
        content = item.get("content", [])
        if isinstance(content, list):
            for part in content:
                if isinstance(part, Mapping) and part.get("type") == "refusal":
                    refusal = True
    return refusal, prohibited


def _extract_usage(raw_usage: object) -> TokenUsage:
    usage = _to_jsonable(raw_usage)
    if not isinstance(usage, Mapping):
        return TokenUsage.zero()
    input_details = usage.get("input_tokens_details")
    output_details = usage.get("output_tokens_details")
    cached = input_details.get("cached_tokens", 0) if isinstance(input_details, Mapping) else 0
    reasoning = (
        output_details.get("reasoning_tokens", 0) if isinstance(output_details, Mapping) else 0
    )
    return TokenUsage(
        input_tokens=_nonnegative_int(usage.get("input_tokens")),
        cached_input_tokens=_nonnegative_int(cached),
        output_tokens=_nonnegative_int(usage.get("output_tokens")),
        reasoning_output_tokens=_nonnegative_int(reasoning),
        # Provider total already includes output/reasoning tokens. Do not add the
        # reasoning detail again.
        total_tokens=_nonnegative_int(usage.get("total_tokens")),
    )


def _nonnegative_int(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


def _strip_hidden_reasoning(value: object) -> object:
    if isinstance(value, Mapping):
        if value.get("type") == "reasoning":
            return {
                key: _strip_hidden_reasoning(item)
                for key, item in value.items()
                if key not in {"content", "encrypted_content", "summary"}
            }
        return {
            str(key): _strip_hidden_reasoning(item)
            for key, item in value.items()
            if key != "encrypted_content"
        }
    if isinstance(value, list):
        return [_strip_hidden_reasoning(item) for item in value]
    return value
