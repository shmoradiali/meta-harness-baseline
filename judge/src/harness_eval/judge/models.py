from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

PROTOCOL_VERSION = "node-judge-v1"
MAX_REPAIR_ROUNDS = 2

NonEmptyString = Annotated[str, StringConstraints(min_length=1)]
Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
PositiveFiniteFloat = Annotated[float, Field(gt=0, allow_inf_nan=False)]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, validate_default=True)


class Decision(StrEnum):
    PASS = "PASS"
    REPAIR = "REPAIR"
    REJECT = "REJECT"
    INVALID_INPUT = "INVALID_INPUT"


class ReasonCode(StrEnum):
    NO_DEFECT = "NO_DEFECT"
    MINOR_DEFECTS_REPAIRED = "MINOR_DEFECTS_REPAIRED"
    MAJOR_DEFECT = "MAJOR_DEFECT"
    UNVERIFIABLE_DEFECT = "UNVERIFIABLE_DEFECT"
    MINOR_REPAIR_FAILED = "MINOR_REPAIR_FAILED"
    INPUT_ERROR = "INPUT_ERROR"


class IssueSeverity(StrEnum):
    MINOR = "MINOR"
    MAJOR = "MAJOR"
    UNVERIFIABLE = "UNVERIFIABLE"
    INPUT_ERROR = "INPUT_ERROR"


class IssueCategory(StrEnum):
    TARGET = "TARGET"
    LOGIC = "LOGIC"
    ASSUMPTION = "ASSUMPTION"
    SCOPE = "SCOPE"
    CASE = "CASE"
    CALCULATION = "CALCULATION"
    EXTERNAL_RESULT = "EXTERNAL_RESULT"
    ALGORITHM = "ALGORITHM"
    COMPLEXITY = "COMPLEXITY"
    CLARITY = "CLARITY"
    REPAIR_FAILURE = "REPAIR_FAILURE"
    INPUT = "INPUT"
    OTHER = "OTHER"


class ScopeDecision(StrEnum):
    MINOR = "MINOR"
    MAJOR = "MAJOR"


class AuditKind(StrEnum):
    PER_ROUND = "PER_ROUND"
    CUMULATIVE = "CUMULATIVE"


class RequestKind(StrEnum):
    CORRECTNESS = "CORRECTNESS"
    SCOPE = "SCOPE"


class TerminalCategory(StrEnum):
    DIRECT_PASS = "DIRECT_PASS"
    MINOR_REVISION_PASS = "MINOR_REVISION_PASS"
    MAJOR_REJECT = "MAJOR_REJECT"
    UNVERIFIABLE_REJECT = "UNVERIFIABLE_REJECT"
    MINOR_REPAIR_FAILED = "MINOR_REPAIR_FAILED"
    REPAIR_SCOPE_REJECT = "REPAIR_SCOPE_REJECT"
    CUMULATIVE_SCOPE_REJECT = "CUMULATIVE_SCOPE_REJECT"
    REPAIR_BUDGET_EXHAUSTED = "REPAIR_BUDGET_EXHAUSTED"
    INCOMPLETE_SUBMISSION = "INCOMPLETE_SUBMISSION"
    INFRASTRUCTURE_ERROR = "INFRASTRUCTURE_ERROR"
    BENCHMARK_INPUT_ERROR = "BENCHMARK_INPUT_ERROR"


class OutcomeKind(StrEnum):
    SCORED = "SCORED"
    UNSCORED = "UNSCORED"


class FailureKind(StrEnum):
    MALFORMED_OUTPUT = "MALFORMED_OUTPUT"
    CROSS_FIELD_VALIDATION = "CROSS_FIELD_VALIDATION"
    REFUSAL = "REFUSAL"
    TIMEOUT = "TIMEOUT"
    TRANSIENT_PROVIDER_FAILURE = "TRANSIENT_PROVIDER_FAILURE"
    PROVIDER_FAILURE = "PROVIDER_FAILURE"
    INCOMPLETE_RESPONSE = "INCOMPLETE_RESPONSE"
    PROHIBITED_TOOL_ACTIVITY = "PROHIBITED_TOOL_ACTIVITY"
    INVALID_INPUT = "INVALID_INPUT"


class CallStatus(StrEnum):
    SUCCESS = "SUCCESS"
    RETRY = "RETRY"
    FAILURE = "FAILURE"


class Issue(StrictModel):
    severity: IssueSeverity
    category: IssueCategory
    location: NonEmptyString
    description: NonEmptyString
    impact: NonEmptyString

    @field_validator("location", "description", "impact")
    @classmethod
    def reject_blank_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        return value


class RepairSummary(StrictModel):
    issue_index: Annotated[int, Field(ge=0)]
    location: NonEmptyString
    change: NonEmptyString

    @field_validator("location", "change")
    @classmethod
    def reject_blank_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        return value


class CorrectnessJudgeResponse(StrictModel):
    protocol_version: Literal["node-judge-v1"]
    decision: Decision
    reason_code: ReasonCode
    issues: list[Issue]
    revised_proof: str | None
    repair_summary: list[RepairSummary]

    @model_validator(mode="after")
    def validate_decision_invariants(self) -> Self:
        if self.decision is Decision.PASS:
            self._require_reason(ReasonCode.NO_DEFECT)
            if self.issues or self.repair_summary or self.revised_proof is not None:
                raise ValueError("PASS must not contain issues, repairs, or a revised proof")
            return self

        if self.decision is Decision.REPAIR:
            self._require_reason(ReasonCode.MINOR_DEFECTS_REPAIRED)
            if not self.issues:
                raise ValueError("REPAIR requires at least one issue")
            if any(issue.severity is not IssueSeverity.MINOR for issue in self.issues):
                raise ValueError("every REPAIR issue must have MINOR severity")
            if self.revised_proof is None:
                raise ValueError("REPAIR requires revised_proof")
            if not self.repair_summary:
                raise ValueError("REPAIR requires repair_summary entries")
            self._validate_repair_indices()
            return self

        if self.revised_proof is not None or self.repair_summary:
            raise ValueError("only REPAIR may contain a revised proof or repair summary")
        if not self.issues:
            raise ValueError(f"{self.decision.value} requires at least one issue")

        if self.decision is Decision.INVALID_INPUT:
            self._require_reason(ReasonCode.INPUT_ERROR)
            if not any(issue.severity is IssueSeverity.INPUT_ERROR for issue in self.issues):
                raise ValueError("INVALID_INPUT requires an INPUT_ERROR issue")
            return self

        if self.decision is not Decision.REJECT:
            raise ValueError("unsupported decision")

        allowed_reject_reasons = {
            ReasonCode.MAJOR_DEFECT,
            ReasonCode.UNVERIFIABLE_DEFECT,
            ReasonCode.MINOR_REPAIR_FAILED,
        }
        if self.reason_code not in allowed_reject_reasons:
            raise ValueError("REJECT has an incompatible reason_code")
        if any(issue.severity is IssueSeverity.INPUT_ERROR for issue in self.issues):
            raise ValueError("REJECT must not contain INPUT_ERROR issues")

        if self.reason_code is ReasonCode.MAJOR_DEFECT:
            if not any(issue.severity is IssueSeverity.MAJOR for issue in self.issues):
                raise ValueError("MAJOR_DEFECT requires a MAJOR issue")
        elif self.reason_code is ReasonCode.UNVERIFIABLE_DEFECT:
            if not any(issue.severity is IssueSeverity.UNVERIFIABLE for issue in self.issues):
                raise ValueError("UNVERIFIABLE_DEFECT requires an UNVERIFIABLE issue")
        elif any(issue.severity is not IssueSeverity.MINOR for issue in self.issues):
            raise ValueError("MINOR_REPAIR_FAILED may contain only MINOR issues")
        return self

    def _require_reason(self, expected: ReasonCode) -> None:
        if self.reason_code is not expected:
            raise ValueError(f"{self.decision.value} requires reason_code {expected.value}")

    def _validate_repair_indices(self) -> None:
        issue_count = len(self.issues)
        if any(summary.issue_index >= issue_count for summary in self.repair_summary):
            raise ValueError("repair_summary.issue_index does not name an existing issue")


class RepairScopeResponse(StrictModel):
    scope: ScopeDecision
    reason: NonEmptyString
    claim_preserved: bool
    assumptions_preserved: bool
    strategy_preserved: bool
    bounds_preserved: bool
    new_substantive_ideas: list[str]

    @field_validator("reason")
    @classmethod
    def reject_blank_reason(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("reason must not be blank")
        return value

    @property
    def effective_scope(self) -> ScopeDecision:
        preservation_holds = (
            self.claim_preserved
            and self.assumptions_preserved
            and self.strategy_preserved
            and self.bounds_preserved
            and not self.new_substantive_ideas
        )
        if self.scope is ScopeDecision.MINOR and preservation_holds:
            return ScopeDecision.MINOR
        return ScopeDecision.MAJOR


class CorrectnessPayload(StrictModel):
    problem_statement: str
    candidate_proof: str


class PerRoundScopePayload(StrictModel):
    audit_kind: Literal["PER_ROUND"]
    problem_statement: str
    before_proof: str
    after_proof: str
    reported_issues: list[Issue]
    repair_summary: list[RepairSummary]


class RepairLedgerEntry(StrictModel):
    round_index: Annotated[int, Field(ge=1)]
    before_proof: str
    after_proof: str
    before_proof_hash: Sha256
    after_proof_hash: Sha256
    reported_issues: list[Issue]
    repair_summary: list[RepairSummary]
    scope_audit: RepairScopeResponse


class CumulativeScopePayload(StrictModel):
    audit_kind: Literal["CUMULATIVE"]
    problem_statement: str
    original_proof: str
    final_proof: str
    repair_ledger: list[RepairLedgerEntry]


class TokenUsage(StrictModel):
    input_tokens: Annotated[int, Field(ge=0)]
    cached_input_tokens: Annotated[int, Field(ge=0)]
    output_tokens: Annotated[int, Field(ge=0)]
    reasoning_output_tokens: Annotated[int, Field(ge=0)]
    total_tokens: Annotated[int, Field(ge=0)]

    @classmethod
    def zero(cls) -> TokenUsage:
        return cls(
            input_tokens=0,
            cached_input_tokens=0,
            output_tokens=0,
            reasoning_output_tokens=0,
            total_tokens=0,
        )


class RetryMetadata(StrictModel):
    attempt: Annotated[int, Field(ge=1, le=2)]
    maximum_attempts: Literal[2]
    retry_reason: FailureKind | None


class ModelConfiguration(StrictModel):
    model: NonEmptyString
    reasoning_effort: Literal["none", "minimal", "low", "medium", "high", "xhigh", "max"]
    timeout_seconds: PositiveFiniteFloat | None
    service_tier: Literal["auto", "default", "flex", "scale", "priority", "fast", "ultrafast"]
    max_output_tokens: Annotated[int, Field(gt=0)]

    @field_validator("model")
    @classmethod
    def reject_blank_value(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        return value


class JudgeConfiguration(StrictModel):
    protocol_version: Literal["node-judge-v1"]
    calibration_status: Literal["UNCALIBRATED_EXAMPLE", "CALIBRATED"]
    provider: Literal["openai"]
    max_repair_rounds: Annotated[int, Field(ge=0, le=MAX_REPAIR_ROUNDS)]
    correctness_prompt: Path
    scope_prompt: Path
    correctness: ModelConfiguration
    scope: ModelConfiguration


class ToolPolicy(StrictModel):
    stateless_requests: Literal[True] = True
    store_responses: Literal[False] = False
    previous_response_id: Literal[False] = False
    conversation: Literal[False] = False
    tools_exposed: Literal[False] = False
    browsing: Literal[False] = False
    shell: Literal[False] = False
    code_execution: Literal[False] = False
    file_search: Literal[False] = False
    mcp: Literal[False] = False
    function_calls: Literal[False] = False


class ProofVersion(StrictModel):
    repair_round: Annotated[int, Field(ge=0)]
    sha256: Sha256
    artifact_path: NonEmptyString


class CallAuditRecord(StrictModel):
    round_index: Annotated[int, Field(ge=0)]
    request_kind: RequestKind
    audit_kind: AuditKind | None
    request_id: NonEmptyString
    retry: RetryMetadata
    status: CallStatus
    started_at: datetime
    completed_at: datetime
    latency_ms: Annotated[float, Field(ge=0)]
    configured_model: NonEmptyString
    effective_model: str | None
    configured_service_tier: NonEmptyString
    effective_service_tier: str | None
    response_id: str | None
    proposed_revised_proof_hash: Sha256 | None
    usage: TokenUsage
    artifact_path: NonEmptyString


class JudgeResult(StrictModel):
    protocol_version: Literal["node-judge-v1"]
    run_id: NonEmptyString
    outcome_kind: OutcomeKind
    category: TerminalCategory
    score: int | float | None
    started_at: datetime
    completed_at: datetime
    original_proof_hash: Sha256 | None
    final_proof_hash: Sha256 | None
    ever_repaired: bool
    repair_rounds: Annotated[int, Field(ge=0, le=2)]
    proof_versions: list[ProofVersion]
    repair_ledger: list[RepairLedgerEntry]
    calls: list[CallAuditRecord]
    failure_detail: str | None

    @field_validator("score")
    @classmethod
    def validate_scalar_score(cls, value: int | float | None) -> int | float | None:
        if value not in {None, 0, 0.5, 1}:
            raise ValueError("score must be 0, 0.5, 1, or null")
        return value

    @model_validator(mode="after")
    def validate_score_mapping(self) -> Self:
        expected_scores: dict[TerminalCategory, int | float | None] = {
            TerminalCategory.DIRECT_PASS: 1,
            TerminalCategory.MINOR_REVISION_PASS: 0.5,
            TerminalCategory.MAJOR_REJECT: 0,
            TerminalCategory.UNVERIFIABLE_REJECT: 0,
            TerminalCategory.MINOR_REPAIR_FAILED: 0,
            TerminalCategory.REPAIR_SCOPE_REJECT: 0,
            TerminalCategory.CUMULATIVE_SCOPE_REJECT: 0,
            TerminalCategory.REPAIR_BUDGET_EXHAUSTED: 0,
            TerminalCategory.INCOMPLETE_SUBMISSION: 0,
            TerminalCategory.INFRASTRUCTURE_ERROR: None,
            TerminalCategory.BENCHMARK_INPUT_ERROR: None,
        }
        expected = expected_scores[self.category]
        if self.score != expected:
            raise ValueError(f"{self.category.value} requires score {expected!r}")
        expected_kind = OutcomeKind.UNSCORED if expected is None else OutcomeKind.SCORED
        if self.outcome_kind is not expected_kind:
            raise ValueError(f"{self.category.value} requires {expected_kind.value}")
        if self.ever_repaired and self.score == 1:
            raise ValueError("a repaired proof can never receive score 1")
        if self.repair_rounds != len(self.repair_ledger):
            raise ValueError("repair_rounds must equal repair_ledger length")
        return self


class RunManifest(StrictModel):
    protocol_version: Literal["node-judge-v1"]
    run_id: NonEmptyString
    backend: NonEmptyString
    status: Literal["RUNNING", "COMPLETED"]
    created_at: datetime
    completed_at: datetime | None
    package_version: NonEmptyString
    python_version: NonEmptyString
    platform: NonEmptyString
    implementation_commit: str | None
    implementation_dirty: bool | None
    proof_hash_normalization: Literal["UTF-8 after NFC and LF line-ending normalization"]
    input_hashes: dict[str, Sha256 | None]
    prompt_hashes: dict[str, Sha256]
    configuration: JudgeConfiguration
    tool_policy: ToolPolicy
    effective_models: dict[str, list[str]]
    result_category: TerminalCategory | None
    score: int | float | None
    call_count: Annotated[int, Field(ge=0)]

    @field_validator("score")
    @classmethod
    def validate_scalar_score(cls, value: int | float | None) -> int | float | None:
        if value not in {None, 0, 0.5, 1}:
            raise ValueError("score must be 0, 0.5, 1, or null")
        return value


def strict_response_format(
    model: type[BaseModel], *, name: Literal["node_judge_result", "repair_scope_result"]
) -> dict[str, Any]:
    return {
        "type": "json_schema",
        "name": name,
        "strict": True,
        "schema": model.model_json_schema(),
    }


def correctness_response_format() -> dict[str, Any]:
    return strict_response_format(CorrectnessJudgeResponse, name="node_judge_result")


def scope_response_format() -> dict[str, Any]:
    return strict_response_format(RepairScopeResponse, name="repair_scope_result")
