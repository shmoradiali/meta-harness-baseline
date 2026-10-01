from __future__ import annotations

import hashlib
import json
import unicodedata

from pydantic import BaseModel, ValidationError

from harness_eval.judge.models import (
    CorrectnessJudgeResponse,
    FailureKind,
    RepairScopeResponse,
    RequestKind,
)


def validate_backend_output(
    kind: RequestKind, output: object
) -> CorrectnessJudgeResponse | RepairScopeResponse:
    if isinstance(output, str):
        encoded = output
    elif isinstance(output, BaseModel):
        encoded = output.model_dump_json()
    else:
        # Provider adapters commonly JSON-decode before reaching this boundary. Re-encode
        # once so Pydantic's strict JSON semantics accept enum strings while still
        # rejecting Python-side coercions such as booleans for integers.
        encoded = json.dumps(output, ensure_ascii=False, allow_nan=False)
    if kind is RequestKind.CORRECTNESS:
        return CorrectnessJudgeResponse.model_validate_json(encoded)
    return RepairScopeResponse.model_validate_json(encoded)


def validation_failure_kind(error: ValidationError) -> FailureKind:
    for detail in error.errors():
        if detail.get("type") == "value_error" and not detail.get("loc"):
            return FailureKind.CROSS_FIELD_VALIDATION
    return FailureKind.MALFORMED_OUTPUT


def is_valid_problem_statement(value: object) -> bool:
    return (
        isinstance(value, str)
        and bool(value.strip())
        and "\x00" not in value
        and _is_utf8_encodable(value)
    )


def is_complete_candidate_proof(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip()) and _is_utf8_encodable(value)


def normalized_proof_bytes(proof: str) -> bytes:
    normalized = unicodedata.normalize("NFC", proof).replace("\r\n", "\n").replace("\r", "\n")
    return normalized.encode("utf-8", errors="strict")


def proof_hash(proof: str) -> str:
    return hashlib.sha256(normalized_proof_bytes(proof)).hexdigest()


def utf8_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="strict")).hexdigest()


def serialized_hash(serialized: str) -> str:
    json.loads(serialized)
    return utf8_hash(serialized)


def _is_utf8_encodable(value: str) -> bool:
    try:
        value.encode("utf-8", errors="strict")
    except UnicodeEncodeError:
        return False
    return True
