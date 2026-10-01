from __future__ import annotations

import argparse
import math
import os
import shutil
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from harness_eval.judge.backend import (
    CodexCLIJudgeBackend,
    JudgeBackend,
    OpenAIResponsesJudgeBackend,
)
from harness_eval.judge.config import (
    ConfigurationError,
    apply_judge_configuration_overrides,
    load_judge_configuration,
)
from harness_eval.judge.controller import NodeJudgeController
from harness_eval.judge.models import MAX_REPAIR_ROUNDS, JudgeConfiguration, TerminalCategory
from harness_eval.judge.rendering import (
    CORRECTNESS_PLACEHOLDER,
    SCOPE_PLACEHOLDER,
    PromptFormatError,
    load_stable_prompt,
)
from harness_eval.judge.storage import RunDirectoryError, RunStorage
from harness_eval.judge.validation import (
    is_complete_candidate_proof,
    is_valid_problem_statement,
)

EXIT_SUCCESS = 0
EXIT_JUDGE_INFRASTRUCTURE = 3
EXIT_BENCHMARK_INPUT = 4
EXIT_CONFIGURATION = 5
EXIT_INTERNAL = 70
REASONING_EFFORT_CHOICES = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
BACKEND_CHOICES = ("openai", "codex")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="harness-eval")
    subparsers = parser.add_subparsers(dest="command", required=True)
    judge = subparsers.add_parser("judge", help="judge one problem/proof pair")
    judge.add_argument("--problem", type=Path, required=True)
    judge.add_argument("--proof", type=Path, required=True)
    judge.add_argument("--config", type=Path, required=True)
    judge.add_argument("--run-dir", type=Path, required=True)
    judge.add_argument(
        "--backend",
        choices=BACKEND_CHOICES,
        default="openai",
        help="model execution backend (default: openai)",
    )
    judge.add_argument(
        "--codex-executable",
        type=_non_blank_argument,
        default="codex",
        help="Codex CLI executable used with --backend codex (default: codex)",
    )
    judge.add_argument(
        "--model",
        type=_non_blank_argument,
        help="override the model for correctness and scope calls",
    )
    judge.add_argument(
        "--reasoning-effort",
        choices=REASONING_EFFORT_CHOICES,
        help="override reasoning effort for correctness and scope calls",
    )
    judge.add_argument(
        "--correctness-model",
        type=_non_blank_argument,
        help="override the correctness model; takes precedence over --model",
    )
    judge.add_argument(
        "--correctness-reasoning-effort",
        choices=REASONING_EFFORT_CHOICES,
        help="override correctness reasoning effort; takes precedence over --reasoning-effort",
    )
    judge.add_argument(
        "--scope-model",
        type=_non_blank_argument,
        help="override the scope-auditor model; takes precedence over --model",
    )
    judge.add_argument(
        "--scope-reasoning-effort",
        choices=REASONING_EFFORT_CHOICES,
        help="override scope-auditor reasoning effort; takes precedence over --reasoning-effort",
    )
    judge.add_argument(
        "--timeout-seconds",
        type=_timeout_argument,
        default=argparse.SUPPRESS,
        metavar="SECONDS|none",
        help="override both role timeouts with a positive duration or 'none' for unlimited",
    )
    judge.add_argument(
        "--correctness-timeout-seconds",
        type=_timeout_argument,
        default=argparse.SUPPRESS,
        metavar="SECONDS|none",
        help="override the correctness timeout; takes precedence over --timeout-seconds",
    )
    judge.add_argument(
        "--scope-timeout-seconds",
        type=_timeout_argument,
        default=argparse.SUPPRESS,
        metavar="SECONDS|none",
        help="override the scope-auditor timeout; takes precedence over --timeout-seconds",
    )
    judge.add_argument(
        "--max-repair-rounds",
        type=int,
        choices=range(MAX_REPAIR_ROUNDS + 1),
        help=f"override the repair budget (0-{MAX_REPAIR_ROUNDS})",
    )
    judge.add_argument(
        "--submission-incomplete",
        action="store_true",
        help="mark a known length/budget-truncated solver submission",
    )
    return parser


def main(argv: Sequence[str] | None = None, *, backend: JudgeBackend | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command != "judge":
        return EXIT_CONFIGURATION

    try:
        configuration = load_judge_configuration(args.config)
        timeout_overrides: dict[str, Any] = {}
        if hasattr(args, "timeout_seconds"):
            timeout_overrides["correctness_timeout_seconds"] = args.timeout_seconds
            timeout_overrides["scope_timeout_seconds"] = args.timeout_seconds
        if hasattr(args, "correctness_timeout_seconds"):
            timeout_overrides["correctness_timeout_seconds"] = args.correctness_timeout_seconds
        if hasattr(args, "scope_timeout_seconds"):
            timeout_overrides["scope_timeout_seconds"] = args.scope_timeout_seconds
        configuration = apply_judge_configuration_overrides(
            configuration,
            correctness_model=args.correctness_model or args.model,
            correctness_reasoning_effort=(
                args.correctness_reasoning_effort or args.reasoning_effort
            ),
            scope_model=args.scope_model or args.model,
            scope_reasoning_effort=args.scope_reasoning_effort or args.reasoning_effort,
            max_repair_rounds=args.max_repair_rounds,
            **timeout_overrides,
        )
        correctness_prompt = load_stable_prompt(
            configuration.correctness_prompt,
            CORRECTNESS_PLACEHOLDER,
        )
        scope_prompt = load_stable_prompt(configuration.scope_prompt, SCOPE_PLACEHOLDER)
        if args.backend == "codex":
            _validate_codex_reasoning_efforts(configuration)
    except (ConfigurationError, PromptFormatError, OSError) as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return EXIT_CONFIGURATION

    problem_statement = _read_utf8_or_none(args.problem)
    candidate_proof = _read_utf8_or_none(args.proof)

    backend_needed = (
        backend is None
        and is_valid_problem_statement(problem_statement)
        and is_complete_candidate_proof(candidate_proof)
        and not args.submission_incomplete
    )
    codex_executable = args.codex_executable
    if backend_needed:
        if args.backend == "openai" and not os.environ.get("OPENAI_API_KEY"):
            print("configuration error: OPENAI_API_KEY is not set", file=sys.stderr)
            return EXIT_CONFIGURATION
        if args.backend == "codex":
            resolved_codex = shutil.which(codex_executable)
            if resolved_codex is None:
                print(
                    f"configuration error: Codex CLI executable was not found: {codex_executable}",
                    file=sys.stderr,
                )
                return EXIT_CONFIGURATION
            codex_executable = resolved_codex

    try:
        storage = RunStorage(args.run_dir)
    except (OSError, RunDirectoryError) as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return EXIT_CONFIGURATION

    selected_backend = backend or (
        CodexCLIJudgeBackend(codex_executable)
        if args.backend == "codex"
        else OpenAIResponsesJudgeBackend()
    )
    controller = NodeJudgeController(
        backend=selected_backend,
        configuration=configuration,
        correctness_prompt=correctness_prompt,
        scope_prompt=scope_prompt,
        storage=storage,
    )
    try:
        result = controller.run(
            problem_statement=problem_statement,
            candidate_proof=candidate_proof,
            submission_incomplete=args.submission_incomplete,
        )
    except Exception as exc:
        # Avoid provider exception details, which can contain request metadata.
        print(f"internal error: judge invocation failed ({type(exc).__name__})", file=sys.stderr)
        return EXIT_INTERNAL

    if result.score is not None:
        print(_format_score(result.score))
        return EXIT_SUCCESS
    if result.category is TerminalCategory.BENCHMARK_INPUT_ERROR:
        print("unscored benchmark input error; see result.json", file=sys.stderr)
        return EXIT_BENCHMARK_INPUT
    print("unscored judge infrastructure error; see result.json", file=sys.stderr)
    return EXIT_JUDGE_INFRASTRUCTURE


def entrypoint() -> None:
    raise SystemExit(main())


def _read_utf8_or_none(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="strict")
    except (OSError, UnicodeError):
        return None


def _non_blank_argument(value: str) -> str:
    if not value.strip():
        raise argparse.ArgumentTypeError("must not be blank")
    return value


def _timeout_argument(value: str) -> float | None:
    normalized = value.strip().casefold()
    if normalized == "none":
        return None
    try:
        timeout = float(normalized)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("must be a positive finite number or 'none'") from exc
    if not math.isfinite(timeout) or timeout <= 0:
        raise argparse.ArgumentTypeError("must be a positive finite number or 'none'")
    return timeout


def _validate_codex_reasoning_efforts(configuration: JudgeConfiguration) -> None:
    if any(
        role.reasoning_effort == "none" for role in (configuration.correctness, configuration.scope)
    ):
        raise ConfigurationError(
            "Codex CLI reasoning effort cannot be 'none'; choose minimal, low, medium, high, "
            "xhigh, or max"
        )


def _format_score(score: int | float) -> str:
    if score == 1:
        return "1"
    if score == 0.5:
        return "0.5"
    if score == 0:
        return "0"
    raise ValueError(f"unsupported score: {score}")
