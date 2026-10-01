from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from harness_eval.judge.backend import BackendCallResult, BackendRequest
from harness_eval.judge.models import (
    AuditKind,
    CorrectnessJudgeResponse,
    FailureKind,
    RequestKind,
    RunManifest,
    TokenUsage,
    ToolPolicy,
)
from harness_eval.judge.validation import proof_hash


class RunDirectoryError(RuntimeError):
    pass


class RunStorage:
    """Atomic writer for one immutable judge invocation."""

    def __init__(self, target: Path) -> None:
        self.target = target.resolve()
        self._closed = False
        if self.target.exists():
            if not self.target.is_dir():
                raise RunDirectoryError(f"run path is not a directory: {self.target}")
            if any(self.target.iterdir()):
                raise RunDirectoryError(f"refusing to reuse nonempty run directory: {self.target}")
            self._work = self.target
            self._rename_on_finalize = False
        else:
            self.target.parent.mkdir(parents=True, exist_ok=True)
            self._work = Path(
                tempfile.mkdtemp(prefix=f".{self.target.name}.tmp-", dir=self.target.parent)
            )
            self._rename_on_finalize = True

    @property
    def work_directory(self) -> Path:
        return self._work

    def initialize(self, *, manifest: RunManifest, problem: str, original_proof: str) -> None:
        self.write_model("manifest.json", manifest)
        self.write_text("input/problem.md", problem)
        self.write_text("input/original-proof.md", original_proof)

    def write_proof_version(self, round_index: int, proof: str) -> str:
        relative = f"rounds/{round_index:02d}/repaired-proof.md"
        self.write_text(relative, proof)
        return relative

    def write_call_attempt(
        self,
        *,
        round_index: int,
        audit_kind: AuditKind | None,
        attempt: int,
        request: BackendRequest,
        result: BackendCallResult | None,
        validated: BaseModel | None,
        failure_kind: FailureKind | None,
        failure_message: str | None,
        started_at: datetime,
        completed_at: datetime,
        tool_policy: ToolPolicy,
    ) -> str:
        kind_path = "correctness" if request.kind is RequestKind.CORRECTNESS else "scope"
        audit_path = ""
        if audit_kind is not None:
            audit_path = f"/{audit_kind.value.lower().replace('_', '-')}"
        relative = f"rounds/{round_index:02d}/{kind_path}{audit_path}/attempt-{attempt:02d}"
        instructions_hash = hashlib.sha256(request.instructions.encode("utf-8")).hexdigest()
        payload_hash = hashlib.sha256(request.serialized_payload.encode("utf-8")).hexdigest()
        self.write_json(
            f"{relative}/request.json",
            {
                "request_id": request.request_id,
                "request_kind": request.kind,
                "audit_kind": audit_kind,
                "attempt": attempt,
                "instructions_sha256": instructions_hash,
                "serialized_payload": request.serialized_payload,
                "serialized_payload_sha256": payload_hash,
                "response_schema": request.response_schema,
                "model_configuration": request.model_configuration,
                "tool_policy": tool_policy,
            },
        )
        raw_output: object
        if result is None:
            raw_output = {
                "error": {
                    "kind": failure_kind,
                    "message": failure_message,
                }
            }
        else:
            raw_output = result.raw_output
        self.write_json(f"{relative}/raw-response.json", raw_output)
        self.write_json(
            f"{relative}/validated-response.json",
            validated.model_dump(mode="json") if validated is not None else None,
        )
        usage = result.usage if result is not None else TokenUsage.zero()
        self.write_model(f"{relative}/usage.json", usage)
        self.write_json(
            f"{relative}/metadata.json",
            {
                "started_at": started_at,
                "completed_at": completed_at,
                "latency_ms": result.latency_ms if result is not None else 0.0,
                "configured_model": request.model_configuration.model,
                "effective_model": result.effective_model if result is not None else None,
                "configured_service_tier": request.model_configuration.service_tier,
                "effective_service_tier": (
                    result.effective_service_tier if result is not None else None
                ),
                "response_id": result.response_id if result is not None else None,
                "proposed_revised_proof_hash": (
                    proof_hash(validated.revised_proof)
                    if failure_kind is None
                    and isinstance(validated, CorrectnessJudgeResponse)
                    and validated.revised_proof is not None
                    else None
                ),
                "refusal": result.refusal if result is not None else False,
                "incomplete": result.incomplete if result is not None else False,
                "prohibited_tool_activity": (
                    result.prohibited_tool_activity if result is not None else False
                ),
                "failure_kind": failure_kind,
                "failure_message": failure_message,
            },
        )
        return relative

    def write_final(self, *, result: BaseModel, manifest: RunManifest, final_proof: str) -> None:
        self.write_text("final-proof.md", final_proof)
        self.write_model("result.json", result)
        self.write_model("manifest.json", manifest)

    def write_model(self, relative_path: str, value: BaseModel) -> None:
        self.write_json(relative_path, value.model_dump(mode="json"))

    def write_json(self, relative_path: str, value: object) -> None:
        serialized = json.dumps(
            _jsonable(value),
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            indent=2,
        )
        self._write_bytes(relative_path, (serialized + "\n").encode("utf-8"))

    def write_text(self, relative_path: str, value: str) -> None:
        self._write_bytes(relative_path, value.encode("utf-8", errors="strict"))

    def finalize(self) -> Path:
        if self._closed:
            return self.target
        if self._rename_on_finalize:
            os.replace(self._work, self.target)
        self._closed = True
        return self.target

    def _write_bytes(self, relative_path: str, data: bytes) -> None:
        if self._closed:
            raise RunDirectoryError("run storage is already finalized")
        destination = self._work / relative_path
        destination.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{destination.name}.", suffix=".tmp", dir=destination.parent
        )
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary_name, destination)
        finally:
            if os.path.exists(temporary_name):
                os.unlink(temporary_name)


def _jsonable(value: object) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value
