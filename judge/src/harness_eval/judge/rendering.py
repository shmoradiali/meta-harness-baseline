from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from harness_eval.judge.models import (
    CorrectnessPayload,
    CumulativeScopePayload,
    Issue,
    PerRoundScopePayload,
    RepairLedgerEntry,
    RepairSummary,
)

CORRECTNESS_PLACEHOLDER = "{{SERIALIZED_INPUT_JSON}}"
SCOPE_PLACEHOLDER = "{{SERIALIZED_SCOPE_AUDIT_INPUT_JSON}}"


class PromptFormatError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class StablePrompt:
    source_path: Path
    source_bytes: bytes
    source_text: str
    instructions: str
    placeholder: str
    sha256: str


def canonical_json(value: object) -> str:
    rendered = json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    rendered.encode("utf-8", errors="strict")
    # A round trip catches accidental non-JSON values before the backend sees them.
    json.loads(rendered)
    return rendered


def load_stable_prompt(path: Path, placeholder: str) -> StablePrompt:
    source_bytes = path.read_bytes()
    try:
        source_text = source_bytes.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise PromptFormatError(f"prompt is not valid UTF-8: {path}") from exc
    _placeholder_offset(source_text, placeholder)
    instructions = source_text.replace(placeholder, "", 1)
    return StablePrompt(
        source_path=path,
        source_bytes=source_bytes,
        source_text=source_text,
        instructions=instructions,
        placeholder=placeholder,
        sha256=hashlib.sha256(source_bytes).hexdigest(),
    )


def render_single_message(prompt: StablePrompt, serialized_payload: str) -> str:
    json.loads(serialized_payload)
    _placeholder_offset(prompt.source_text, prompt.placeholder)
    return prompt.source_text.replace(prompt.placeholder, serialized_payload, 1)


def render_correctness_payload(problem_statement: str, candidate_proof: str) -> str:
    payload = CorrectnessPayload(
        problem_statement=problem_statement,
        candidate_proof=candidate_proof,
    )
    return canonical_json(payload.model_dump(mode="json"))


def render_per_round_scope_payload(
    *,
    problem_statement: str,
    before_proof: str,
    after_proof: str,
    reported_issues: list[Issue],
    repair_summary: list[RepairSummary],
) -> str:
    payload = PerRoundScopePayload.model_validate(
        {
            "audit_kind": "PER_ROUND",
            "problem_statement": problem_statement,
            "before_proof": before_proof,
            "after_proof": after_proof,
            "reported_issues": reported_issues,
            "repair_summary": repair_summary,
        }
    )
    return canonical_json(payload.model_dump(mode="json"))


def render_cumulative_scope_payload(
    *,
    problem_statement: str,
    original_proof: str,
    final_proof: str,
    repair_ledger: list[RepairLedgerEntry],
) -> str:
    payload = CumulativeScopePayload(
        audit_kind="CUMULATIVE",
        problem_statement=problem_statement,
        original_proof=original_proof,
        final_proof=final_proof,
        repair_ledger=repair_ledger,
    )
    return canonical_json(payload.model_dump(mode="json"))


def _placeholder_offset(prompt_text: str, placeholder: str) -> int:
    if prompt_text.count(placeholder) != 1:
        raise PromptFormatError(f"expected placeholder exactly once: {placeholder}")
    offset = prompt_text.index(placeholder)
    tail = prompt_text[offset + len(placeholder) :]
    if tail not in {"", "\n", "\r\n"}:
        raise PromptFormatError(f"placeholder is not terminal: {placeholder}")
    return offset
