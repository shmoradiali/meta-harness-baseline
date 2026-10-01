from __future__ import annotations

from pathlib import Path

from harness_eval.judge.backend import BackendCallResult, ScriptedJudgeBackend
from harness_eval.judge.controller import NodeJudgeController
from harness_eval.judge.models import (
    CorrectnessJudgeResponse,
    Decision,
    Issue,
    IssueCategory,
    IssueSeverity,
    JudgeConfiguration,
    ModelConfiguration,
    ReasonCode,
    RepairScopeResponse,
    RepairSummary,
    ScopeDecision,
    TokenUsage,
)
from harness_eval.judge.rendering import (
    CORRECTNESS_PLACEHOLDER,
    SCOPE_PLACEHOLDER,
    load_stable_prompt,
)
from harness_eval.judge.storage import RunStorage

COMPONENT_ROOT = Path(__file__).resolve().parents[1]


def model_configuration(model: str = "test-reasoning-model") -> ModelConfiguration:
    return ModelConfiguration(
        model=model,
        reasoning_effort="high",
        timeout_seconds=10.0,
        service_tier="default",
        max_output_tokens=2000,
    )


def judge_configuration() -> JudgeConfiguration:
    return JudgeConfiguration(
        protocol_version="node-judge-v1",
        calibration_status="UNCALIBRATED_EXAMPLE",
        provider="openai",
        max_repair_rounds=2,
        correctness_prompt=COMPONENT_ROOT / "prompts/node_judge_v1.txt",
        scope_prompt=COMPONENT_ROOT / "prompts/repair_scope_auditor_v1.txt",
        correctness=model_configuration("correctness-test-model"),
        scope=model_configuration("scope-test-model"),
    )


def issue(severity: IssueSeverity = IssueSeverity.MINOR) -> Issue:
    return Issue(
        severity=severity,
        category=IssueCategory.CALCULATION,
        location="line 1",
        description="localized defect",
        impact="the stated inference does not follow as written",
    )


def direct_pass() -> CorrectnessJudgeResponse:
    return CorrectnessJudgeResponse(
        protocol_version="node-judge-v1",
        decision=Decision.PASS,
        reason_code=ReasonCode.NO_DEFECT,
        issues=[],
        revised_proof=None,
        repair_summary=[],
    )


def repair(revised_proof: str) -> CorrectnessJudgeResponse:
    return CorrectnessJudgeResponse(
        protocol_version="node-judge-v1",
        decision=Decision.REPAIR,
        reason_code=ReasonCode.MINOR_DEFECTS_REPAIRED,
        issues=[issue()],
        revised_proof=revised_proof,
        repair_summary=[
            RepairSummary(issue_index=0, location="line 1", change="correct the local step")
        ],
    )


def reject(reason: ReasonCode = ReasonCode.MAJOR_DEFECT) -> CorrectnessJudgeResponse:
    severity = {
        ReasonCode.MAJOR_DEFECT: IssueSeverity.MAJOR,
        ReasonCode.UNVERIFIABLE_DEFECT: IssueSeverity.UNVERIFIABLE,
        ReasonCode.MINOR_REPAIR_FAILED: IssueSeverity.MINOR,
    }[reason]
    return CorrectnessJudgeResponse(
        protocol_version="node-judge-v1",
        decision=Decision.REJECT,
        reason_code=reason,
        issues=[issue(severity)],
        revised_proof=None,
        repair_summary=[],
    )


def invalid_input() -> CorrectnessJudgeResponse:
    return CorrectnessJudgeResponse(
        protocol_version="node-judge-v1",
        decision=Decision.INVALID_INPUT,
        reason_code=ReasonCode.INPUT_ERROR,
        issues=[
            Issue(
                severity=IssueSeverity.INPUT_ERROR,
                category=IssueCategory.INPUT,
                location="problem_statement",
                description="input unavailable",
                impact="the request cannot be judged",
            )
        ],
        revised_proof=None,
        repair_summary=[],
    )


def minor_scope(**overrides: object) -> RepairScopeResponse:
    values: dict[str, object] = {
        "scope": ScopeDecision.MINOR,
        "reason": "the edit is localized and strategy preserving",
        "claim_preserved": True,
        "assumptions_preserved": True,
        "strategy_preserved": True,
        "bounds_preserved": True,
        "new_substantive_ideas": [],
    }
    values.update(overrides)
    return RepairScopeResponse.model_validate(values)


def major_scope() -> RepairScopeResponse:
    return RepairScopeResponse(
        scope=ScopeDecision.MAJOR,
        reason="the revision introduces a new pivotal lemma",
        claim_preserved=True,
        assumptions_preserved=True,
        strategy_preserved=False,
        bounds_preserved=True,
        new_substantive_ideas=["new pivotal lemma"],
    )


def backend_result(
    output: object,
    *,
    refusal: bool = False,
    incomplete: bool = False,
    prohibited_tool_activity: bool = False,
) -> BackendCallResult:
    return BackendCallResult(
        parsed_output=output,
        raw_output=output,
        usage=TokenUsage(
            input_tokens=11,
            cached_input_tokens=3,
            output_tokens=7,
            reasoning_output_tokens=5,
            total_tokens=18,
        ),
        latency_ms=1.5,
        configured_model="test-model",
        effective_model="effective-test-model",
        configured_service_tier="default",
        effective_service_tier="default",
        response_id="resp_test",
        refusal=refusal,
        incomplete=incomplete,
        prohibited_tool_activity=prohibited_tool_activity,
    )


def run_script(
    tmp_path: Path,
    script: list[object],
    *,
    problem: str | None = "Prove that 1 + 1 = 2.",
    proof: str | None = "By arithmetic, 1 + 1 = 2.",
    incomplete_submission: bool = False,
    run_name: str = "run",
):
    configuration = judge_configuration()
    backend = ScriptedJudgeBackend(script)
    controller = NodeJudgeController(
        backend=backend,
        configuration=configuration,
        correctness_prompt=load_stable_prompt(
            configuration.correctness_prompt, CORRECTNESS_PLACEHOLDER
        ),
        scope_prompt=load_stable_prompt(configuration.scope_prompt, SCOPE_PLACEHOLDER),
        storage=RunStorage(tmp_path / run_name),
    )
    result = controller.run(
        problem_statement=problem,
        candidate_proof=proof,
        submission_incomplete=incomplete_submission,
    )
    return result, backend, tmp_path / run_name
