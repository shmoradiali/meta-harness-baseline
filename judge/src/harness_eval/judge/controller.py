from __future__ import annotations

import json
import platform
import subprocess
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime

from pydantic import BaseModel, ValidationError

from harness_eval import __version__
from harness_eval.judge.backend import (
    BackendCallResult,
    BackendError,
    BackendRequest,
    JudgeBackend,
)
from harness_eval.judge.models import (
    AuditKind,
    CallAuditRecord,
    CallStatus,
    CorrectnessJudgeResponse,
    Decision,
    FailureKind,
    JudgeConfiguration,
    JudgeResult,
    OutcomeKind,
    ProofVersion,
    ReasonCode,
    RepairLedgerEntry,
    RepairScopeResponse,
    RequestKind,
    RetryMetadata,
    RunManifest,
    ScopeDecision,
    TerminalCategory,
    TokenUsage,
    ToolPolicy,
    correctness_response_format,
    scope_response_format,
)
from harness_eval.judge.rendering import (
    StablePrompt,
    render_correctness_payload,
    render_cumulative_scope_payload,
    render_per_round_scope_payload,
)
from harness_eval.judge.storage import RunStorage
from harness_eval.judge.validation import (
    is_complete_candidate_proof,
    is_valid_problem_statement,
    proof_hash,
    utf8_hash,
    validate_backend_output,
    validation_failure_kind,
)

RETRYABLE_FAILURES = {
    FailureKind.MALFORMED_OUTPUT,
    FailureKind.CROSS_FIELD_VALIDATION,
    FailureKind.REFUSAL,
    FailureKind.TIMEOUT,
    FailureKind.TRANSIENT_PROVIDER_FAILURE,
    FailureKind.INCOMPLETE_RESPONSE,
    FailureKind.PROHIBITED_TOOL_ACTIVITY,
    FailureKind.INVALID_INPUT,
}


@dataclass(slots=True)
class _JudgeState:
    original_proof: str
    current_proof: str
    original_proof_hash: str | None
    seen_hashes: set[str] = field(default_factory=set)
    repair_ledger: list[RepairLedgerEntry] = field(default_factory=list)
    proof_versions: list[ProofVersion] = field(default_factory=list)
    repair_rounds: int = 0
    ever_repaired: bool = False


@dataclass(frozen=True, slots=True)
class _CallOutcome:
    response: CorrectnessJudgeResponse | RepairScopeResponse | None
    failure_kind: FailureKind | None = None
    failure_message: str | None = None


class NodeJudgeController:
    def __init__(
        self,
        *,
        backend: JudgeBackend,
        configuration: JudgeConfiguration,
        correctness_prompt: StablePrompt,
        scope_prompt: StablePrompt,
        storage: RunStorage,
    ) -> None:
        self.backend = backend
        self.configuration = configuration
        self.correctness_prompt = correctness_prompt
        self.scope_prompt = scope_prompt
        self.storage = storage
        self.tool_policy = ToolPolicy()
        self.run_id = uuid.uuid4().hex
        self.started_at = datetime.now(UTC)
        self.calls: list[CallAuditRecord] = []
        self._manifest: RunManifest | None = None

    def run(
        self,
        *,
        problem_statement: str | None,
        candidate_proof: str | None,
        submission_incomplete: bool = False,
    ) -> JudgeResult:
        problem_for_artifact = _safe_artifact_text(problem_statement)
        proof_for_artifact = _safe_artifact_text(candidate_proof)
        problem_input_hash = _safe_utf8_hash(problem_statement)
        proof_input_hash = _safe_utf8_hash(candidate_proof)
        original_hash = None
        if is_complete_candidate_proof(candidate_proof):
            assert candidate_proof is not None
            original_hash = proof_hash(candidate_proof)

        state = _JudgeState(
            original_proof=proof_for_artifact,
            current_proof=proof_for_artifact,
            original_proof_hash=original_hash,
        )
        if original_hash is not None:
            state.seen_hashes.add(original_hash)
            state.proof_versions.append(
                ProofVersion(
                    repair_round=0,
                    sha256=original_hash,
                    artifact_path="input/original-proof.md",
                )
            )

        self._manifest = self._build_manifest(
            problem_hash=problem_input_hash,
            proof_hash_value=proof_input_hash,
        )
        self.storage.initialize(
            manifest=self._manifest,
            problem=problem_for_artifact,
            original_proof=proof_for_artifact,
        )

        if not is_valid_problem_statement(problem_statement):
            return self._finish(
                state,
                TerminalCategory.BENCHMARK_INPUT_ERROR,
                None,
                "problem statement is missing, malformed, or not valid UTF-8",
            )
        assert problem_statement is not None

        if submission_incomplete or not is_complete_candidate_proof(candidate_proof):
            detail = (
                "submission was explicitly marked incomplete"
                if submission_incomplete
                else "candidate proof is missing or empty"
            )
            return self._finish(state, TerminalCategory.INCOMPLETE_SUBMISSION, 0, detail)
        assert candidate_proof is not None

        correctness_round = 0
        while True:
            correctness_payload = render_correctness_payload(problem_statement, state.current_proof)
            correctness_call = self._invoke(
                kind=RequestKind.CORRECTNESS,
                serialized_payload=correctness_payload,
                round_index=correctness_round,
                audit_kind=None,
            )
            if correctness_call.response is None:
                return self._finish(
                    state,
                    TerminalCategory.INFRASTRUCTURE_ERROR,
                    None,
                    correctness_call.failure_message,
                )
            correctness = correctness_call.response
            if not isinstance(correctness, CorrectnessJudgeResponse):
                return self._finish(
                    state,
                    TerminalCategory.INFRASTRUCTURE_ERROR,
                    None,
                    "backend returned the wrong validated response type",
                )

            if correctness.decision is Decision.REJECT:
                category = _reject_category(correctness.reason_code)
                return self._finish(state, category, 0, None)

            if correctness.decision is Decision.PASS:
                if not state.ever_repaired:
                    return self._finish(state, TerminalCategory.DIRECT_PASS, 1, None)
                cumulative_payload = render_cumulative_scope_payload(
                    problem_statement=problem_statement,
                    original_proof=state.original_proof,
                    final_proof=state.current_proof,
                    repair_ledger=state.repair_ledger,
                )
                cumulative_call = self._invoke(
                    kind=RequestKind.SCOPE,
                    serialized_payload=cumulative_payload,
                    round_index=correctness_round,
                    audit_kind=AuditKind.CUMULATIVE,
                )
                if cumulative_call.response is None:
                    return self._finish(
                        state,
                        TerminalCategory.INFRASTRUCTURE_ERROR,
                        None,
                        cumulative_call.failure_message,
                    )
                cumulative = cumulative_call.response
                if not isinstance(cumulative, RepairScopeResponse):
                    return self._finish(
                        state,
                        TerminalCategory.INFRASTRUCTURE_ERROR,
                        None,
                        "backend returned the wrong scope response type",
                    )
                if cumulative.effective_scope is ScopeDecision.MINOR:
                    return self._finish(
                        state,
                        TerminalCategory.MINOR_REVISION_PASS,
                        0.5,
                        None,
                    )
                return self._finish(
                    state,
                    TerminalCategory.CUMULATIVE_SCOPE_REJECT,
                    0,
                    None,
                )

            if correctness.decision is not Decision.REPAIR:
                # Locally valid INVALID_INPUT is converted into a retry by _invoke,
                # so this branch is defensive only.
                return self._finish(
                    state,
                    TerminalCategory.INFRASTRUCTURE_ERROR,
                    None,
                    "unexpected correctness decision",
                )

            if state.repair_rounds == self.configuration.max_repair_rounds:
                return self._finish(
                    state,
                    TerminalCategory.REPAIR_BUDGET_EXHAUSTED,
                    0,
                    None,
                )

            revised_proof = correctness.revised_proof
            if revised_proof is None or not revised_proof.strip():
                return self._finish(
                    state,
                    TerminalCategory.MINOR_REPAIR_FAILED,
                    0,
                    "correctness judge returned an empty repaired proof",
                )
            revised_hash = proof_hash(revised_proof)
            if revised_hash in state.seen_hashes:
                return self._finish(
                    state,
                    TerminalCategory.MINOR_REPAIR_FAILED,
                    0,
                    "correctness judge returned an unchanged or previously seen proof",
                )

            per_round_payload = render_per_round_scope_payload(
                problem_statement=problem_statement,
                before_proof=state.current_proof,
                after_proof=revised_proof,
                reported_issues=list(correctness.issues),
                repair_summary=list(correctness.repair_summary),
            )
            scope_call = self._invoke(
                kind=RequestKind.SCOPE,
                serialized_payload=per_round_payload,
                round_index=correctness_round,
                audit_kind=AuditKind.PER_ROUND,
            )
            if scope_call.response is None:
                return self._finish(
                    state,
                    TerminalCategory.INFRASTRUCTURE_ERROR,
                    None,
                    scope_call.failure_message,
                )
            scope = scope_call.response
            if not isinstance(scope, RepairScopeResponse):
                return self._finish(
                    state,
                    TerminalCategory.INFRASTRUCTURE_ERROR,
                    None,
                    "backend returned the wrong scope response type",
                )
            if scope.effective_scope is not ScopeDecision.MINOR:
                return self._finish(
                    state,
                    TerminalCategory.REPAIR_SCOPE_REJECT,
                    0,
                    None,
                )

            next_repair_round = state.repair_rounds + 1
            ledger_entry = RepairLedgerEntry(
                round_index=next_repair_round,
                before_proof=state.current_proof,
                after_proof=revised_proof,
                before_proof_hash=proof_hash(state.current_proof),
                after_proof_hash=revised_hash,
                reported_issues=correctness.issues,
                repair_summary=correctness.repair_summary,
                scope_audit=scope,
            )
            state.repair_ledger.append(ledger_entry)
            artifact_path = self.storage.write_proof_version(correctness_round, revised_proof)
            state.proof_versions.append(
                ProofVersion(
                    repair_round=next_repair_round,
                    sha256=revised_hash,
                    artifact_path=artifact_path,
                )
            )
            state.current_proof = revised_proof
            state.seen_hashes.add(revised_hash)
            state.ever_repaired = True
            state.repair_rounds = next_repair_round
            correctness_round += 1

    def _invoke(
        self,
        *,
        kind: RequestKind,
        serialized_payload: str,
        round_index: int,
        audit_kind: AuditKind | None,
    ) -> _CallOutcome:
        if kind is RequestKind.CORRECTNESS:
            prompt = self.correctness_prompt
            schema = correctness_response_format()
            model_configuration = self.configuration.correctness
        else:
            prompt = self.scope_prompt
            schema = scope_response_format()
            model_configuration = self.configuration.scope

        retry_trigger: FailureKind | None = None
        for attempt in (1, 2):
            request_id = _request_id(
                self.run_id,
                kind=kind,
                round_index=round_index,
                audit_kind=audit_kind,
                attempt=attempt,
            )
            request = BackendRequest(
                kind=kind,
                instructions=prompt.instructions,
                serialized_payload=serialized_payload,
                response_schema=schema,
                model_configuration=model_configuration,
                request_id=request_id,
            )
            started_at = datetime.now(UTC)
            started_clock = time.perf_counter()
            backend_result: BackendCallResult | None = None
            validated: CorrectnessJudgeResponse | RepairScopeResponse | None = None
            failure_kind: FailureKind | None = None
            failure_message: str | None = None

            try:
                backend_result = self.backend.call(request)
                if backend_result.prohibited_tool_activity:
                    failure_kind = FailureKind.PROHIBITED_TOOL_ACTIVITY
                    failure_message = "backend reported prohibited tool activity"
                elif backend_result.refusal:
                    failure_kind = FailureKind.REFUSAL
                    failure_message = "provider returned a refusal"
                elif backend_result.incomplete:
                    failure_kind = FailureKind.INCOMPLETE_RESPONSE
                    failure_message = "provider returned an incomplete response"
                else:
                    try:
                        validated = validate_backend_output(kind, backend_result.parsed_output)
                        _verify_validated_utf8(validated)
                    except ValidationError as exc:
                        failure_kind = validation_failure_kind(exc)
                        failure_message = "model output failed strict local validation"
                    except (TypeError, UnicodeEncodeError, ValueError):
                        failure_kind = FailureKind.MALFORMED_OUTPUT
                        failure_message = "model output is not canonical UTF-8 JSON"
                    if (
                        failure_kind is None
                        and isinstance(validated, CorrectnessJudgeResponse)
                        and validated.decision is Decision.INVALID_INPUT
                    ):
                        failure_kind = FailureKind.INVALID_INPUT
                        failure_message = (
                            "correctness model returned INVALID_INPUT for a locally valid request"
                        )
            except BackendError as exc:
                failure_kind = exc.kind
                failure_message = exc.safe_message
            except TimeoutError:
                failure_kind = FailureKind.TIMEOUT
                failure_message = "backend request timed out"
            except Exception as exc:
                failure_kind = FailureKind.PROVIDER_FAILURE
                failure_message = f"backend failed ({type(exc).__name__})"

            completed_at = datetime.now(UTC)
            elapsed_ms = (time.perf_counter() - started_clock) * 1000
            success = failure_kind is None and validated is not None
            should_retry = (
                not success
                and attempt == 1
                and (failure_kind in RETRYABLE_FAILURES or kind is RequestKind.SCOPE)
            )
            status = (
                CallStatus.SUCCESS
                if success
                else CallStatus.RETRY
                if should_retry
                else CallStatus.FAILURE
            )
            record_retry_reason = retry_trigger if success else failure_kind
            artifact_path = self.storage.write_call_attempt(
                round_index=round_index,
                audit_kind=audit_kind,
                attempt=attempt,
                request=request,
                result=backend_result,
                validated=validated,
                failure_kind=failure_kind,
                failure_message=failure_message,
                started_at=started_at,
                completed_at=completed_at,
                tool_policy=self.tool_policy,
            )
            self.calls.append(
                CallAuditRecord(
                    round_index=round_index,
                    request_kind=kind,
                    audit_kind=audit_kind,
                    request_id=request_id,
                    retry=RetryMetadata(
                        attempt=attempt,
                        maximum_attempts=2,
                        retry_reason=record_retry_reason,
                    ),
                    status=status,
                    started_at=started_at,
                    completed_at=completed_at,
                    latency_ms=(
                        backend_result.latency_ms if backend_result is not None else elapsed_ms
                    ),
                    configured_model=model_configuration.model,
                    effective_model=(
                        backend_result.effective_model if backend_result is not None else None
                    ),
                    configured_service_tier=model_configuration.service_tier,
                    effective_service_tier=(
                        backend_result.effective_service_tier
                        if backend_result is not None
                        else None
                    ),
                    response_id=(
                        backend_result.response_id if backend_result is not None else None
                    ),
                    proposed_revised_proof_hash=(
                        proof_hash(validated.revised_proof)
                        if success
                        and isinstance(validated, CorrectnessJudgeResponse)
                        and validated.revised_proof is not None
                        else None
                    ),
                    usage=(backend_result.usage if backend_result is not None else _zero_usage()),
                    artifact_path=artifact_path,
                )
            )
            if success:
                return _CallOutcome(response=validated)
            if should_retry:
                retry_trigger = failure_kind
                continue
            return _CallOutcome(
                response=None,
                failure_kind=failure_kind,
                failure_message=failure_message,
            )
        return _CallOutcome(
            response=None,
            failure_kind=FailureKind.PROVIDER_FAILURE,
            failure_message="retry loop ended unexpectedly",
        )

    def _finish(
        self,
        state: _JudgeState,
        category: TerminalCategory,
        score: int | float | None,
        failure_detail: str | None,
    ) -> JudgeResult:
        completed_at = datetime.now(UTC)
        final_hash = _safe_proof_hash(state.current_proof)
        result = JudgeResult(
            protocol_version="node-judge-v1",
            run_id=self.run_id,
            outcome_kind=OutcomeKind.UNSCORED if score is None else OutcomeKind.SCORED,
            category=category,
            score=score,
            started_at=self.started_at,
            completed_at=completed_at,
            original_proof_hash=state.original_proof_hash,
            final_proof_hash=final_hash,
            ever_repaired=state.ever_repaired,
            repair_rounds=state.repair_rounds,
            proof_versions=state.proof_versions,
            repair_ledger=state.repair_ledger,
            calls=self.calls,
            failure_detail=failure_detail,
        )
        if self._manifest is None:
            raise RuntimeError("manifest was not initialized")
        completed_manifest = self._manifest.model_copy(
            update={
                "status": "COMPLETED",
                "completed_at": completed_at,
                "effective_models": _effective_models(self.calls),
                "result_category": category,
                "score": score,
                "call_count": len(self.calls),
            }
        )
        self.storage.write_final(
            result=result,
            manifest=completed_manifest,
            final_proof=state.current_proof,
        )
        self.storage.finalize()
        return result

    def _build_manifest(
        self, *, problem_hash: str | None, proof_hash_value: str | None
    ) -> RunManifest:
        return RunManifest(
            protocol_version="node-judge-v1",
            run_id=self.run_id,
            backend=self.backend.name,
            status="RUNNING",
            created_at=self.started_at,
            completed_at=None,
            package_version=__version__,
            python_version=platform.python_version(),
            platform=platform.platform(),
            implementation_commit=_implementation_commit(),
            implementation_dirty=_implementation_dirty(),
            proof_hash_normalization="UTF-8 after NFC and LF line-ending normalization",
            input_hashes={
                "problem_statement_utf8": problem_hash,
                "original_proof_utf8": proof_hash_value,
            },
            prompt_hashes={
                "node_judge_v1": self.correctness_prompt.sha256,
                "repair_scope_auditor_v1": self.scope_prompt.sha256,
            },
            configuration=self.configuration,
            tool_policy=self.tool_policy,
            effective_models={"CORRECTNESS": [], "SCOPE": []},
            result_category=None,
            score=None,
            call_count=0,
        )


def _request_id(
    run_id: str,
    *,
    kind: RequestKind,
    round_index: int,
    audit_kind: AuditKind | None,
    attempt: int,
) -> str:
    audit = audit_kind.value.lower() if audit_kind is not None else "judge"
    return f"{run_id}:{kind.value.lower()}:{round_index:02d}:{audit}:{attempt:02d}"


def _reject_category(reason: ReasonCode) -> TerminalCategory:
    if reason is ReasonCode.UNVERIFIABLE_DEFECT:
        return TerminalCategory.UNVERIFIABLE_REJECT
    if reason is ReasonCode.MINOR_REPAIR_FAILED:
        return TerminalCategory.MINOR_REPAIR_FAILED
    return TerminalCategory.MAJOR_REJECT


def _verify_validated_utf8(value: BaseModel) -> None:
    rendered = json.dumps(value.model_dump(mode="json"), ensure_ascii=False, allow_nan=False)
    rendered.encode("utf-8", errors="strict")


def _safe_artifact_text(value: object) -> str:
    if not isinstance(value, str):
        return ""
    try:
        value.encode("utf-8", errors="strict")
    except UnicodeEncodeError:
        return ""
    return value


def _safe_utf8_hash(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        return utf8_hash(value)
    except UnicodeEncodeError:
        return None


def _safe_proof_hash(value: str) -> str | None:
    if not is_complete_candidate_proof(value):
        return None
    try:
        return proof_hash(value)
    except UnicodeEncodeError:
        return None


def _effective_models(calls: list[CallAuditRecord]) -> dict[str, list[str]]:
    effective: dict[str, set[str]] = {"CORRECTNESS": set(), "SCOPE": set()}
    for call in calls:
        if call.effective_model:
            effective[call.request_kind.value].add(call.effective_model)
    return {kind: sorted(models) for kind, models in effective.items()}


def _implementation_commit() -> str | None:
    try:
        completed = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
            timeout=2,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    commit = completed.stdout.strip()
    return commit if len(commit) == 40 else None


def _implementation_dirty() -> bool | None:
    try:
        completed = subprocess.run(
            ["git", "status", "--porcelain"],
            check=True,
            capture_output=True,
            text=True,
            timeout=2,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return bool(completed.stdout.strip())


def _zero_usage() -> TokenUsage:
    return TokenUsage.zero()
