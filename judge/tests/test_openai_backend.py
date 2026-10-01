from __future__ import annotations

from typing import Any

import pytest

from harness_eval.judge.backend import BackendRequest, OpenAIResponsesJudgeBackend
from harness_eval.judge.models import RequestKind, correctness_response_format
from tests.support import direct_pass, model_configuration


class FakeResponse:
    def __init__(self, *, output: list[dict[str, Any]] | None = None) -> None:
        self.id = "resp_123"
        self.model = "effective-model-snapshot"
        self.service_tier = "default"
        self.status = "completed"
        self.incomplete_details = None
        self.error = None
        self.output_text = direct_pass().model_dump_json()
        self.output = output or [
            {
                "type": "reasoning",
                "id": "reasoning_1",
                "summary": [{"type": "summary_text", "text": "do not persist"}],
                "encrypted_content": "secret-reasoning-material",
            },
            {
                "type": "message",
                "content": [{"type": "output_text", "text": self.output_text}],
            },
        ]
        self.usage = {
            "input_tokens": 5,
            "input_tokens_details": {"cached_tokens": 2},
            "output_tokens": 8,
            "output_tokens_details": {"reasoning_tokens": 6},
            "total_tokens": 13,
        }

    def model_dump(self, *, mode: str) -> dict[str, Any]:
        assert mode == "json"
        return {
            "id": self.id,
            "model": self.model,
            "service_tier": self.service_tier,
            "status": self.status,
            "incomplete_details": self.incomplete_details,
            "error": self.error,
            "output_text": self.output_text,
            "output": self.output,
            "usage": self.usage,
        }


class FakeResponses:
    def __init__(self, response: FakeResponse) -> None:
        self.response = response
        self.kwargs: dict[str, Any] | None = None

    def create(self, **kwargs: Any) -> FakeResponse:
        self.kwargs = kwargs
        return self.response


class FakeClient:
    def __init__(self, response: FakeResponse) -> None:
        self.responses = FakeResponses(response)
        self.options: dict[str, Any] | None = None

    def with_options(self, **kwargs: Any):
        self.options = kwargs
        return self


def _request(
    *, reasoning_effort: str = "high", timeout_seconds: float | None = 10.0
) -> BackendRequest:
    configuration = model_configuration("configured-model").model_copy(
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
def test_openai_backend_uses_fresh_stateless_structured_output_request(
    reasoning_effort: str,
    timeout_seconds: float | None,
) -> None:
    client = FakeClient(FakeResponse())
    result = OpenAIResponsesJudgeBackend(client=client).call(
        _request(reasoning_effort=reasoning_effort, timeout_seconds=timeout_seconds)
    )
    kwargs = client.responses.kwargs
    assert kwargs is not None
    assert kwargs["model"] == "configured-model"
    assert kwargs["instructions"] == "stable instructions\n"
    assert kwargs["input"] == '{"candidate_proof":"proof","problem_statement":"problem"}'
    assert kwargs["text"]["format"]["type"] == "json_schema"
    assert kwargs["text"]["format"]["strict"] is True
    assert kwargs["reasoning"] == {"effort": reasoning_effort}
    assert kwargs["store"] is False
    assert kwargs["tools"] == []
    assert kwargs["tool_choice"] == "none"
    assert kwargs["parallel_tool_calls"] is False
    assert kwargs["truncation"] == "disabled"
    assert "previous_response_id" not in kwargs
    assert "conversation" not in kwargs
    assert "metadata" not in kwargs
    assert "local-only-request-id" not in repr(kwargs)
    assert client.options == {"timeout": timeout_seconds, "max_retries": 0}
    assert result.parsed_output == direct_pass().model_dump(mode="json")
    assert result.effective_model == "effective-model-snapshot"
    assert result.response_id == "resp_123"


def test_usage_does_not_double_count_reasoning_tokens_and_raw_cot_is_removed() -> None:
    result = OpenAIResponsesJudgeBackend(client=FakeClient(FakeResponse())).call(_request())
    assert result.usage.input_tokens == 5
    assert result.usage.cached_input_tokens == 2
    assert result.usage.output_tokens == 8
    assert result.usage.reasoning_output_tokens == 6
    assert result.usage.total_tokens == 13
    raw = repr(result.raw_output)
    assert "secret-reasoning-material" not in raw
    assert "do not persist" not in raw


def test_refusal_and_prohibited_output_are_reported() -> None:
    response = FakeResponse(
        output=[
            {"type": "message", "content": [{"type": "refusal", "refusal": "no"}]},
            {"type": "web_search_call", "id": "tool_1"},
        ]
    )
    result = OpenAIResponsesJudgeBackend(client=FakeClient(response)).call(_request())
    assert result.refusal is True
    assert result.prohibited_tool_activity is True
