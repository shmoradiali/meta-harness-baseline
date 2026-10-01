from __future__ import annotations

import json

import pytest

from harness_eval.judge.backend import BackendError
from harness_eval.judge.models import (
    CallStatus,
    FailureKind,
    ReasonCode,
    RequestKind,
    TerminalCategory,
)
from harness_eval.judge.validation import proof_hash
from tests.support import (
    backend_result,
    direct_pass,
    invalid_input,
    major_scope,
    minor_scope,
    reject,
    repair,
    run_script,
)


def test_direct_pass(tmp_path) -> None:
    result, backend, _ = run_script(tmp_path, [direct_pass()])
    assert result.category is TerminalCategory.DIRECT_PASS
    assert result.score == 1
    assert result.ever_repaired is False
    assert len(backend.requests) == 1


@pytest.mark.parametrize(
    "reason,category",
    [
        (ReasonCode.MAJOR_DEFECT, TerminalCategory.MAJOR_REJECT),
        (ReasonCode.UNVERIFIABLE_DEFECT, TerminalCategory.UNVERIFIABLE_REJECT),
        (ReasonCode.MINOR_REPAIR_FAILED, TerminalCategory.MINOR_REPAIR_FAILED),
    ],
)
def test_reject_categories(tmp_path, reason: ReasonCode, category: TerminalCategory) -> None:
    result, _, _ = run_script(tmp_path, [reject(reason)])
    assert result.category is category
    assert result.score == 0


def test_one_repair_then_pass_and_cumulative_minor(tmp_path) -> None:
    revised = "By the definition of two, 1 + 1 = 2."
    result, backend, _ = run_script(
        tmp_path,
        [repair(revised), minor_scope(), direct_pass(), minor_scope()],
    )
    assert result.category is TerminalCategory.MINOR_REVISION_PASS
    assert result.score == 0.5
    assert result.ever_repaired is True
    assert result.repair_rounds == 1
    assert len(result.repair_ledger) == 1
    assert result.calls[0].proposed_revised_proof_hash == proof_hash(revised)
    assert [request.kind for request in backend.requests] == [
        RequestKind.CORRECTNESS,
        RequestKind.SCOPE,
        RequestKind.CORRECTNESS,
        RequestKind.SCOPE,
    ]
    second_judge_payload = json.loads(backend.requests[2].serialized_payload)
    assert second_judge_payload == {
        "problem_statement": "Prove that 1 + 1 = 2.",
        "candidate_proof": revised,
    }
    cumulative_payload = json.loads(backend.requests[3].serialized_payload)
    assert cumulative_payload["audit_kind"] == "CUMULATIVE"
    assert cumulative_payload["original_proof"] == "By arithmetic, 1 + 1 = 2."
    assert cumulative_payload["final_proof"] == revised
    assert len(cumulative_payload["repair_ledger"]) == 1


def test_two_repairs_then_pass(tmp_path) -> None:
    result, _, _ = run_script(
        tmp_path,
        [
            repair("proof v1"),
            minor_scope(),
            repair("proof v2"),
            minor_scope(),
            direct_pass(),
            minor_scope(),
        ],
    )
    assert result.category is TerminalCategory.MINOR_REVISION_PASS
    assert result.score == 0.5
    assert result.repair_rounds == 2
    assert len(result.proof_versions) == 3


def test_third_requested_repair_exhausts_budget(tmp_path) -> None:
    result, backend, _ = run_script(
        tmp_path,
        [
            repair("proof v1"),
            minor_scope(),
            repair("proof v2"),
            minor_scope(),
            repair("proof v3"),
        ],
    )
    assert result.category is TerminalCategory.REPAIR_BUDGET_EXHAUSTED
    assert result.score == 0
    assert result.repair_rounds == 2
    assert len(backend.requests) == 5


@pytest.mark.parametrize("revised", ["", "   ", "By arithmetic, 1 + 1 = 2."])
def test_empty_or_unchanged_repair_fails_without_scope_call(tmp_path, revised: str) -> None:
    result, backend, _ = run_script(tmp_path, [repair(revised)])
    assert result.category is TerminalCategory.MINOR_REPAIR_FAILED
    assert result.score == 0
    assert len(backend.requests) == 1


def test_repair_cycle_detects_previously_seen_hash(tmp_path) -> None:
    result, backend, _ = run_script(
        tmp_path,
        [repair("proof B"), minor_scope(), repair("proof A")],
        proof="proof A",
    )
    assert result.category is TerminalCategory.MINOR_REPAIR_FAILED
    assert result.repair_rounds == 1
    assert len(backend.requests) == 3


def test_per_round_scope_major_rejects_without_adoption(tmp_path) -> None:
    result, _, _ = run_script(tmp_path, [repair("proof B"), major_scope()], proof="proof A")
    assert result.category is TerminalCategory.REPAIR_SCOPE_REJECT
    assert result.score == 0
    assert result.repair_rounds == 0
    assert result.ever_repaired is False


def test_contradictory_minor_scope_fields_are_treated_as_major(tmp_path) -> None:
    contradictory = minor_scope(strategy_preserved=False)
    result, _, _ = run_script(tmp_path, [repair("proof B"), contradictory], proof="proof A")
    assert result.category is TerminalCategory.REPAIR_SCOPE_REJECT
    assert result.repair_rounds == 0


def test_cumulative_scope_major_rejects_passed_repair(tmp_path) -> None:
    result, _, _ = run_script(
        tmp_path,
        [repair("proof B"), minor_scope(), direct_pass(), major_scope()],
        proof="proof A",
    )
    assert result.category is TerminalCategory.CUMULATIVE_SCOPE_REJECT
    assert result.score == 0
    assert result.ever_repaired is True


def test_malformed_output_gets_one_identical_retry_then_succeeds(tmp_path) -> None:
    result, backend, _ = run_script(tmp_path, [{"not": "the schema"}, direct_pass()])
    assert result.category is TerminalCategory.DIRECT_PASS
    assert len(backend.requests) == 2
    first, second = backend.requests
    assert first.request_id != second.request_id
    assert first.kind == second.kind
    assert first.instructions == second.instructions
    assert first.serialized_payload == second.serialized_payload
    assert first.response_schema == second.response_schema
    assert first.model_configuration == second.model_configuration
    assert result.calls[0].status is CallStatus.RETRY
    assert result.calls[1].status is CallStatus.SUCCESS
    assert result.calls[1].retry.retry_reason is FailureKind.MALFORMED_OUTPUT


def test_two_malformed_outputs_are_unscored_infrastructure(tmp_path) -> None:
    result, _, _ = run_script(tmp_path, [{"bad": 1}, {"bad": 2}])
    assert result.category is TerminalCategory.INFRASTRUCTURE_ERROR
    assert result.score is None
    assert len(result.calls) == 2
    assert result.calls[-1].status is CallStatus.FAILURE


def test_cross_field_validation_failure_gets_identical_retry(tmp_path) -> None:
    contradictory_pass = direct_pass().model_dump(mode="json")
    contradictory_pass["reason_code"] = "MAJOR_DEFECT"
    result, _, _ = run_script(tmp_path, [contradictory_pass, direct_pass()])
    assert result.category is TerminalCategory.DIRECT_PASS
    assert result.calls[0].retry.retry_reason is FailureKind.CROSS_FIELD_VALIDATION


@pytest.mark.parametrize(
    "first_step,expected_reason",
    [
        (
            BackendError(FailureKind.TIMEOUT, "timeout", retryable=True),
            FailureKind.TIMEOUT,
        ),
        (backend_result({}, refusal=True), FailureKind.REFUSAL),
        (backend_result({}, incomplete=True), FailureKind.INCOMPLETE_RESPONSE),
        (
            backend_result({}, prohibited_tool_activity=True),
            FailureKind.PROHIBITED_TOOL_ACTIVITY,
        ),
    ],
)
def test_timeout_refusal_incomplete_and_tool_activity_retry(
    tmp_path, first_step: object, expected_reason: FailureKind
) -> None:
    result, _, _ = run_script(tmp_path, [first_step, direct_pass()])
    assert result.category is TerminalCategory.DIRECT_PASS
    assert result.calls[0].retry.retry_reason is expected_reason
    assert len(result.calls) == 2


def test_scope_infrastructure_failure_gets_one_retry(tmp_path) -> None:
    scope_failure = BackendError(
        FailureKind.PROVIDER_FAILURE,
        "scope infrastructure failure",
        retryable=False,
    )
    result, _, _ = run_script(
        tmp_path,
        [
            repair("proof B"),
            scope_failure,
            minor_scope(),
            direct_pass(),
            minor_scope(),
        ],
        proof="proof A",
    )
    assert result.category is TerminalCategory.MINOR_REVISION_PASS
    scope_calls = [call for call in result.calls if call.request_kind is RequestKind.SCOPE]
    assert len(scope_calls) == 3
    assert scope_calls[0].status is CallStatus.RETRY


def test_invalid_input_for_valid_local_request_retries(tmp_path) -> None:
    result, _, _ = run_script(tmp_path, [invalid_input(), direct_pass()])
    assert result.category is TerminalCategory.DIRECT_PASS
    assert result.calls[0].retry.retry_reason is FailureKind.INVALID_INPUT


def test_persistent_invalid_input_is_infrastructure_not_rejection(tmp_path) -> None:
    result, _, _ = run_script(tmp_path, [invalid_input(), invalid_input()])
    assert result.category is TerminalCategory.INFRASTRUCTURE_ERROR
    assert result.score is None


@pytest.mark.parametrize("problem", [None, "", "   ", "bad\x00statement"])
def test_malformed_problem_is_unscored_without_backend_call(tmp_path, problem: str | None) -> None:
    result, backend, _ = run_script(tmp_path, [], problem=problem)
    assert result.category is TerminalCategory.BENCHMARK_INPUT_ERROR
    assert result.score is None
    assert backend.requests == []


@pytest.mark.parametrize("proof", [None, "", "   "])
def test_missing_or_empty_proof_is_scored_incomplete_without_call(
    tmp_path, proof: str | None
) -> None:
    result, backend, _ = run_script(tmp_path, [], proof=proof)
    assert result.category is TerminalCategory.INCOMPLETE_SUBMISSION
    assert result.score == 0
    assert result.final_proof_hash is None
    assert backend.requests == []


def test_explicit_incomplete_submission_makes_no_call(tmp_path) -> None:
    result, backend, _ = run_script(
        tmp_path,
        [],
        incomplete_submission=True,
        proof="a nonempty but known-truncated proof",
    )
    assert result.category is TerminalCategory.INCOMPLETE_SUBMISSION
    assert result.score == 0
    assert backend.requests == []


def test_correctness_request_payload_does_not_include_controller_state(tmp_path) -> None:
    _, backend, _ = run_script(tmp_path, [direct_pass()])
    request = backend.requests[0]
    payload = json.loads(request.serialized_payload)
    assert set(payload) == {"problem_statement", "candidate_proof"}
    forbidden = {
        "harness",
        "producer_model",
        "previous_decision",
        "repair_count",
        "score",
        "run_order",
        "request_id",
    }
    assert forbidden.isdisjoint(payload)
    assert request.request_id not in request.serialized_payload
