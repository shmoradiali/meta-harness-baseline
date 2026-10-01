from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import ValidationError

from harness_eval.judge.models import JudgeConfiguration


class ConfigurationError(ValueError):
    pass


class _UnsetOverride:
    pass


_UNSET_OVERRIDE = _UnsetOverride()


def load_judge_configuration(path: Path) -> JudgeConfiguration:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8", errors="strict"))
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise ConfigurationError(f"could not read judge configuration: {path}") from exc
    if not isinstance(raw, dict):
        raise ConfigurationError("judge configuration must be a YAML object")

    prepared = dict(raw)
    config_dir = path.resolve().parent
    for field in ("correctness_prompt", "scope_prompt"):
        raw_prompt_path = prepared.get(field)
        if isinstance(raw_prompt_path, str):
            candidate = Path(raw_prompt_path)
            prepared[field] = candidate if candidate.is_absolute() else config_dir / candidate
    try:
        return JudgeConfiguration.model_validate(prepared)
    except ValidationError as exc:
        raise ConfigurationError(f"invalid judge configuration: {exc}") from exc


def apply_judge_configuration_overrides(
    configuration: JudgeConfiguration,
    *,
    correctness_model: str | None = None,
    correctness_reasoning_effort: str | None = None,
    scope_model: str | None = None,
    scope_reasoning_effort: str | None = None,
    max_repair_rounds: int | None = None,
    correctness_timeout_seconds: float | _UnsetOverride | None = _UNSET_OVERRIDE,
    scope_timeout_seconds: float | _UnsetOverride | None = _UNSET_OVERRIDE,
) -> JudgeConfiguration:
    prepared = configuration.model_dump(mode="python")
    if max_repair_rounds is not None:
        prepared["max_repair_rounds"] = max_repair_rounds
    role_overrides = {
        "correctness": {
            "model": correctness_model,
            "reasoning_effort": correctness_reasoning_effort,
            "timeout_seconds": correctness_timeout_seconds,
        },
        "scope": {
            "model": scope_model,
            "reasoning_effort": scope_reasoning_effort,
            "timeout_seconds": scope_timeout_seconds,
        },
    }
    for role, overrides in role_overrides.items():
        role_configuration = prepared[role]
        for field, value in overrides.items():
            if isinstance(value, _UnsetOverride):
                continue
            if value is not None or field == "timeout_seconds":
                role_configuration[field] = value

    try:
        return JudgeConfiguration.model_validate(prepared)
    except ValidationError as exc:
        raise ConfigurationError(f"invalid judge configuration overrides: {exc}") from exc
