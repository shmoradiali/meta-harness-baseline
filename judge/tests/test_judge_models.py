from __future__ import annotations

import json
from itertools import product

import pytest
from pydantic import ValidationError

from harness_eval.judge.models import (
    CorrectnessJudgeResponse,
    Decision,
    IssueSeverity,
    ReasonCode,
    RepairScopeResponse,
    ScopeDecision,
    correctness_response_format,
    scope_response_format,
)
from tests.support import issue


def _validate(data: dict[str, object]) -> CorrectnessJudgeResponse:
    return CorrectnessJudgeResponse.model_validate_json(json.dumps(data))


def _response_data(decision: Decision, reason: ReasonCode) -> dict[str, object]:
    if decision is Decision.PASS:
        issues: list[object] = []
        revised: str | None = None
        summary: list[object] = []
    elif decision is Decision.REPAIR:
        issues = [issue().model_dump(mode="json")]
        revised = "repaired proof"
        summary = [{"issue_index": 0, "location": "line 1", "change": "fix it"}]
    elif decision is Decision.INVALID_INPUT:
        issues = [issue(IssueSeverity.INPUT_ERROR).model_dump(mode="json")]
        revised = None
        summary = []
    else:
        severity = (
            IssueSeverity.UNVERIFIABLE
            if reason is ReasonCode.UNVERIFIABLE_DEFECT
            else IssueSeverity.MINOR
            if reason is ReasonCode.MINOR_REPAIR_FAILED
            else IssueSeverity.MAJOR
        )
        issues = [issue(severity).model_dump(mode="json")]
        revised = None
        summary = []
    return {
        "protocol_version": "node-judge-v1",
        "decision": decision.value,
        "reason_code": reason.value,
        "issues": issues,
        "revised_proof": revised,
        "repair_summary": summary,
    }


@pytest.mark.parametrize("decision,reason", list(product(Decision, ReasonCode)))
def test_every_decision_reason_combination(decision: Decision, reason: ReasonCode) -> None:
    legal = {
        (Decision.PASS, ReasonCode.NO_DEFECT),
        (Decision.REPAIR, ReasonCode.MINOR_DEFECTS_REPAIRED),
        (Decision.REJECT, ReasonCode.MAJOR_DEFECT),
        (Decision.REJECT, ReasonCode.UNVERIFIABLE_DEFECT),
        (Decision.REJECT, ReasonCode.MINOR_REPAIR_FAILED),
        (Decision.INVALID_INPUT, ReasonCode.INPUT_ERROR),
    }
    data = _response_data(decision, reason)
    if (decision, reason) in legal:
        _validate(data)
    else:
        with pytest.raises(ValidationError):
            _validate(data)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda data: data.update(issues=[issue().model_dump(mode="json")]),
        lambda data: data.update(revised_proof="unexpected"),
        lambda data: data.update(
            repair_summary=[{"issue_index": 0, "location": "x", "change": "y"}]
        ),
    ],
)
def test_pass_rejects_forbidden_fields(mutate) -> None:
    data = _response_data(Decision.PASS, ReasonCode.NO_DEFECT)
    mutate(data)
    with pytest.raises(ValidationError):
        _validate(data)


@pytest.mark.parametrize(
    "update",
    [
        {"issues": []},
        {"issues": [issue(IssueSeverity.MAJOR).model_dump(mode="json")]},
        {"revised_proof": None},
        {"repair_summary": []},
        {"repair_summary": [{"issue_index": 1, "location": "line 1", "change": "out of range"}]},
    ],
)
def test_repair_invariants(update: dict[str, object]) -> None:
    data = _response_data(Decision.REPAIR, ReasonCode.MINOR_DEFECTS_REPAIRED)
    data.update(update)
    with pytest.raises(ValidationError):
        _validate(data)


@pytest.mark.parametrize(
    "reason,severity",
    [
        (ReasonCode.MAJOR_DEFECT, IssueSeverity.MINOR),
        (ReasonCode.MAJOR_DEFECT, IssueSeverity.UNVERIFIABLE),
        (ReasonCode.UNVERIFIABLE_DEFECT, IssueSeverity.MAJOR),
        (ReasonCode.MINOR_REPAIR_FAILED, IssueSeverity.MAJOR),
        (ReasonCode.MINOR_REPAIR_FAILED, IssueSeverity.UNVERIFIABLE),
    ],
)
def test_reject_requires_reason_specific_severity(
    reason: ReasonCode, severity: IssueSeverity
) -> None:
    data = _response_data(Decision.REJECT, reason)
    data["issues"] = [issue(severity).model_dump(mode="json")]
    with pytest.raises(ValidationError):
        _validate(data)


def test_invalid_input_requires_an_input_error_issue() -> None:
    data = _response_data(Decision.INVALID_INPUT, ReasonCode.INPUT_ERROR)
    data["issues"] = [issue(IssueSeverity.MAJOR).model_dump(mode="json")]
    with pytest.raises(ValidationError):
        _validate(data)


def test_invalid_input_may_report_other_issues_alongside_required_input_error() -> None:
    data = _response_data(Decision.INVALID_INPUT, ReasonCode.INPUT_ERROR)
    issues = list(data["issues"])
    issues.append(issue(IssueSeverity.MINOR).model_dump(mode="json"))
    data["issues"] = issues
    _validate(data)


def test_unknown_fields_are_rejected() -> None:
    data = _response_data(Decision.PASS, ReasonCode.NO_DEFECT)
    data["score"] = 1
    with pytest.raises(ValidationError):
        _validate(data)


@pytest.mark.parametrize(
    "overrides",
    [
        {"claim_preserved": False},
        {"assumptions_preserved": False},
        {"strategy_preserved": False},
        {"bounds_preserved": False},
        {"new_substantive_ideas": ["new lemma"]},
    ],
)
def test_contradictory_minor_scope_is_effectively_major(overrides: dict[str, object]) -> None:
    data: dict[str, object] = {
        "scope": "MINOR",
        "reason": "claimed minor",
        "claim_preserved": True,
        "assumptions_preserved": True,
        "strategy_preserved": True,
        "bounds_preserved": True,
        "new_substantive_ideas": [],
    }
    data.update(overrides)
    response = RepairScopeResponse.model_validate_json(json.dumps(data))
    assert response.scope is ScopeDecision.MINOR
    assert response.effective_scope is ScopeDecision.MAJOR


def test_strict_schemas_are_generated_for_both_roles() -> None:
    correctness = correctness_response_format()
    scope = scope_response_format()
    assert correctness["type"] == scope["type"] == "json_schema"
    assert correctness["strict"] is scope["strict"] is True
    assert correctness["schema"]["additionalProperties"] is False
    assert scope["schema"]["additionalProperties"] is False
