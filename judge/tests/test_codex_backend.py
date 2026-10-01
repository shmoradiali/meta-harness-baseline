from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from harness_eval.judge.backend import BackendError, BackendRequest, CodexCLIJudgeBackend
from harness_eval.judge.models import FailureKind, RequestKind, correctness_response_format
from tests.support import direct_pass, model_configuration


def _request(
    *, reasoning_effort: str = "high", timeout_seconds: float | None = 10.0
) -> BackendRequest:
    configuration = model_configuration("configured-codex-model").model_copy(
        update={"reasoning_effort": reasoning_effort, "timeout_seconds": timeout_seconds}
    )
    return BackendRequest(
        kind=RequestKind.CORRECTNESS,
        instructions="stable instructions\n",
        serialized_payload='{"candidate_proof":"proof","problem_statement":"problem"}',
        response_schema=correctness_response_format(),
        model_configuration=configuration,
        request_id="local-only-request-id",
    )


@pytest.mark.parametrize(
    ("reasoning_effort", "timeout_seconds"),
    [("high", 10.0), ("max", None)],
)
def test_codex_backend_uses_ephemeral_read_only_structured_exec(
    monkeypatch, reasoning_effort: str, timeout_seconds: float | None
) -> None:
    request = _request(
        reasoning_effort=reasoning_effort,
        timeout_seconds=timeout_seconds,
    )
    output = direct_pass().model_dump_json()

    def fake_run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert command[:2] == ["test-codex", "exec"]
        assert command[-1] == "-"
        assert "--ephemeral" in command
        assert "--ignore-user-config" in command
        assert "--ignore-rules" in command
        assert _option_value(command, "--sandbox") == "read-only"
        assert _option_value(command, "--model") == "configured-codex-model"
        assert f'model_reasoning_effort="{reasoning_effort}"' in command
        assert 'service_tier="default"' in command
        assert "features.shell_tool=false" in command
        assert "features.multi_agent=false" in command
        assert "features.plugins=false" in command
        assert "agents.enabled=false" in command
        assert 'web_search="disabled"' in command
        assert "tools.web_search=false" in command
        assert kwargs["input"] == request.instructions + request.serialized_payload
        assert kwargs["timeout"] == timeout_seconds
        assert kwargs["capture_output"] is True
        assert kwargs["check"] is False

        schema_path = Path(_option_value(command, "--output-schema"))
        output_path = Path(_option_value(command, "--output-last-message"))
        assert (
            json.loads(schema_path.read_text(encoding="utf-8"))
            == (request.response_schema["schema"])
        )
        output_path.write_text(output, encoding="utf-8")
        events = [
            {
                "type": "thread.started",
                "thread_id": "thread-123",
                "model": "effective-codex-model",
                "service_tier": "default",
            },
            {"type": "turn.started"},
            {
                "type": "item.completed",
                "item": {"id": "reasoning-1", "type": "reasoning", "text": "secret"},
            },
            {
                "type": "item.completed",
                "item": {"id": "message-1", "type": "agent_message", "text": output},
            },
            {
                "type": "turn.completed",
                "usage": {
                    "input_tokens": 5,
                    "cached_input_tokens": 2,
                    "output_tokens": 8,
                    "reasoning_output_tokens": 6,
                },
            },
        ]
        stdout = "\n".join(json.dumps(event) for event in events) + "\n"
        return subprocess.CompletedProcess(command, 0, stdout=stdout, stderr="warning")

    monkeypatch.setattr(subprocess, "run", fake_run)

    result = CodexCLIJudgeBackend("test-codex").call(request)

    assert result.parsed_output == direct_pass().model_dump(mode="json")
    assert result.response_id == "thread-123"
    assert result.effective_model == "effective-codex-model"
    assert result.effective_service_tier == "default"
    assert result.usage.input_tokens == 5
    assert result.usage.cached_input_tokens == 2
    assert result.usage.output_tokens == 8
    assert result.usage.reasoning_output_tokens == 6
    assert result.usage.total_tokens == 13
    assert result.incomplete is False
    assert result.prohibited_tool_activity is False
    assert "secret" not in repr(result.raw_output)
    assert isinstance(result.raw_output, dict)
    assert result.raw_output["stderr_present"] is True


def test_codex_backend_reports_any_tool_event_as_prohibited(monkeypatch) -> None:
    output = direct_pass().model_dump_json()

    def fake_run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        del kwargs
        Path(_option_value(command, "--output-last-message")).write_text(output, encoding="utf-8")
        events = [
            {"type": "thread.started", "thread_id": "thread-123"},
            {
                "type": "item.completed",
                "item": {"id": "tool-1", "type": "command_execution", "command": "dir"},
            },
            {"type": "turn.completed", "usage": {}},
        ]
        return subprocess.CompletedProcess(
            command,
            0,
            stdout="\n".join(json.dumps(event) for event in events) + "\n",
            stderr="",
        )

    monkeypatch.setattr(subprocess, "run", fake_run)

    result = CodexCLIJudgeBackend("test-codex").call(_request())

    assert result.prohibited_tool_activity is True
    assert "dir" not in repr(result.raw_output)


def test_codex_backend_sanitizes_process_failures(monkeypatch) -> None:
    def fake_run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        del kwargs
        return subprocess.CompletedProcess(
            command,
            1,
            stdout="",
            stderr="authentication failed: secret account detail",
        )

    monkeypatch.setattr(subprocess, "run", fake_run)

    with pytest.raises(BackendError) as exc_info:
        CodexCLIJudgeBackend("test-codex").call(_request())

    assert exc_info.value.kind is FailureKind.PROVIDER_FAILURE
    assert exc_info.value.safe_message == "Codex CLI request failed"
    assert "secret" not in exc_info.value.safe_message


def test_codex_backend_rejects_unsupported_none_reasoning() -> None:
    with pytest.raises(BackendError, match="does not support reasoning effort"):
        CodexCLIJudgeBackend("test-codex").call(_request(reasoning_effort="none"))


def _option_value(command: list[str], option: str) -> str:
    return command[command.index(option) + 1]
