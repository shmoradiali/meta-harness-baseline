from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from harness_eval.cli import (
    EXIT_BENCHMARK_INPUT,
    EXIT_CONFIGURATION,
    EXIT_JUDGE_INFRASTRUCTURE,
    EXIT_SUCCESS,
    main,
)
from harness_eval.judge.backend import ScriptedJudgeBackend
from harness_eval.judge.models import RequestKind
from tests.support import COMPONENT_ROOT, direct_pass, major_scope, minor_scope, reject, repair


def _write_config(tmp_path: Path) -> Path:
    path = tmp_path / "judge.yaml"
    data = {
        "protocol_version": "node-judge-v1",
        "calibration_status": "UNCALIBRATED_EXAMPLE",
        "provider": "openai",
        "max_repair_rounds": 2,
        "correctness_prompt": str(COMPONENT_ROOT / "prompts/node_judge_v1.txt"),
        "scope_prompt": str(COMPONENT_ROOT / "prompts/repair_scope_auditor_v1.txt"),
        "correctness": {
            "model": "correctness-test-model",
            "reasoning_effort": "high",
            "timeout_seconds": 10.0,
            "service_tier": "default",
            "max_output_tokens": 2000,
        },
        "scope": {
            "model": "scope-test-model",
            "reasoning_effort": "high",
            "timeout_seconds": 10.0,
            "service_tier": "default",
            "max_output_tokens": 1000,
        },
    }
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def _arguments(tmp_path: Path, *, run_name: str = "run") -> list[str]:
    problem = tmp_path / "problem.md"
    proof = tmp_path / "proof.md"
    problem.write_text("Prove that 1 + 1 = 2.", encoding="utf-8")
    proof.write_text("By arithmetic, 1 + 1 = 2.", encoding="utf-8")
    return [
        "judge",
        "--problem",
        str(problem),
        "--proof",
        str(proof),
        "--config",
        str(_write_config(tmp_path)),
        "--run-dir",
        str(tmp_path / run_name),
    ]


@pytest.mark.parametrize(
    "script,expected_stdout",
    [
        ([direct_pass()], "1\n"),
        (
            [repair("repaired proof"), minor_scope(), direct_pass(), minor_scope()],
            "0.5\n",
        ),
        ([reject()], "0\n"),
    ],
)
def test_scored_cli_stdout_is_exactly_scalar(
    tmp_path, capsys, script: list[object], expected_stdout: str
) -> None:
    code = main(_arguments(tmp_path), backend=ScriptedJudgeBackend(script))
    captured = capsys.readouterr()
    assert code == EXIT_SUCCESS
    assert captured.out == expected_stdout
    assert captured.err == ""


def test_unscored_infrastructure_has_no_stdout_and_exit_3(tmp_path, capsys) -> None:
    code = main(
        _arguments(tmp_path),
        backend=ScriptedJudgeBackend([{"bad": 1}, {"bad": 2}]),
    )
    captured = capsys.readouterr()
    assert code == EXIT_JUDGE_INFRASTRUCTURE
    assert captured.out == ""
    assert "unscored judge infrastructure error" in captured.err
    result = json.loads((tmp_path / "run/result.json").read_text(encoding="utf-8"))
    assert result["score"] is None


def test_missing_problem_is_unscored_benchmark_exit_4(tmp_path, capsys) -> None:
    args = _arguments(tmp_path)
    Path(args[2]).unlink()
    backend = ScriptedJudgeBackend([])
    code = main(args, backend=backend)
    captured = capsys.readouterr()
    assert code == EXIT_BENCHMARK_INPUT
    assert captured.out == ""
    assert "unscored benchmark input error" in captured.err
    assert backend.requests == []
    result = json.loads((tmp_path / "run/result.json").read_text(encoding="utf-8"))
    assert result["category"] == "BENCHMARK_INPUT_ERROR"
    assert result["score"] is None


def test_nonempty_run_directory_is_configuration_error_without_overwrite(tmp_path, capsys) -> None:
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    marker = run_dir / "result.json"
    marker.write_text("do not overwrite", encoding="utf-8")
    code = main(_arguments(tmp_path), backend=ScriptedJudgeBackend([direct_pass()]))
    captured = capsys.readouterr()
    assert code == EXIT_CONFIGURATION
    assert captured.out == ""
    assert "configuration error" in captured.err
    assert marker.read_text(encoding="utf-8") == "do not overwrite"


def test_invalid_configuration_has_distinct_exit_code(tmp_path, capsys) -> None:
    args = _arguments(tmp_path)
    config = Path(args[6])
    config.write_text("unexpected: field\n", encoding="utf-8")
    code = main(args, backend=ScriptedJudgeBackend([]))
    captured = capsys.readouterr()
    assert code == EXIT_CONFIGURATION
    assert captured.out == ""
    assert captured.err.startswith("configuration error:")


def test_missing_api_key_does_not_create_a_partial_run_directory(
    tmp_path, capsys, monkeypatch
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    args = _arguments(tmp_path)
    code = main(args)
    captured = capsys.readouterr()
    assert code == EXIT_CONFIGURATION
    assert captured.out == ""
    assert "OPENAI_API_KEY is not set" in captured.err
    assert not (tmp_path / "run").exists()
    assert list(tmp_path.glob(".run.tmp-*")) == []


def test_codex_backend_uses_cli_auth_without_requiring_openai_api_key(
    tmp_path, capsys, monkeypatch
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    scripted = ScriptedJudgeBackend([direct_pass()])
    constructed_with: list[str] = []

    def fake_codex_backend(executable: str) -> ScriptedJudgeBackend:
        constructed_with.append(executable)
        return scripted

    monkeypatch.setattr("harness_eval.cli.shutil.which", lambda executable: "resolved-codex")
    monkeypatch.setattr("harness_eval.cli.CodexCLIJudgeBackend", fake_codex_backend)

    code = main(
        [
            *_arguments(tmp_path),
            "--backend",
            "codex",
            "--codex-executable",
            "test-codex",
        ]
    )

    captured = capsys.readouterr()
    assert code == EXIT_SUCCESS
    assert captured.out == "1\n"
    assert captured.err == ""
    assert constructed_with == ["resolved-codex"]


def test_missing_codex_executable_is_configuration_error_before_run(
    tmp_path, capsys, monkeypatch
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr("harness_eval.cli.shutil.which", lambda executable: None)

    code = main(
        [
            *_arguments(tmp_path),
            "--backend",
            "codex",
            "--codex-executable",
            "missing-codex",
        ]
    )

    captured = capsys.readouterr()
    assert code == EXIT_CONFIGURATION
    assert captured.out == ""
    assert "Codex CLI executable was not found: missing-codex" in captured.err
    assert not (tmp_path / "run").exists()


def test_codex_backend_rejects_none_reasoning_effort(tmp_path, capsys) -> None:
    code = main(
        [*_arguments(tmp_path), "--backend", "codex", "--reasoning-effort", "none"],
        backend=ScriptedJudgeBackend([]),
    )

    captured = capsys.readouterr()
    assert code == EXIT_CONFIGURATION
    assert captured.out == ""
    assert "Codex CLI reasoning effort cannot be 'none'" in captured.err
    assert not (tmp_path / "run").exists()


def test_major_scope_rejection_still_prints_zero(tmp_path, capsys) -> None:
    script = [repair("new proof"), major_scope()]
    code = main(_arguments(tmp_path), backend=ScriptedJudgeBackend(script))
    captured = capsys.readouterr()
    assert code == EXIT_SUCCESS
    assert captured.out == "0\n"


def test_cli_model_overrides_apply_to_requests_and_manifest(tmp_path, capsys) -> None:
    backend = ScriptedJudgeBackend(
        [repair("repaired proof"), minor_scope(), direct_pass(), minor_scope()]
    )
    args = [
        *_arguments(tmp_path),
        "--backend",
        "codex",
        "--model",
        "shared-cli-model",
        "--reasoning-effort",
        "max",
        "--correctness-model",
        "correctness-cli-model",
        "--scope-reasoning-effort",
        "xhigh",
    ]

    code = main(args, backend=backend)

    captured = capsys.readouterr()
    assert code == EXIT_SUCCESS
    assert captured.out == "0.5\n"
    assert captured.err == ""

    correctness_requests = [
        request for request in backend.requests if request.kind is RequestKind.CORRECTNESS
    ]
    scope_requests = [request for request in backend.requests if request.kind is RequestKind.SCOPE]
    assert correctness_requests
    assert scope_requests
    assert all(
        request.model_configuration.model == "correctness-cli-model"
        and request.model_configuration.reasoning_effort == "max"
        for request in correctness_requests
    )
    assert all(
        request.model_configuration.model == "shared-cli-model"
        and request.model_configuration.reasoning_effort == "xhigh"
        for request in scope_requests
    )

    manifest = json.loads((tmp_path / "run/manifest.json").read_text(encoding="utf-8"))
    assert manifest["configuration"]["correctness"]["model"] == "correctness-cli-model"
    assert manifest["configuration"]["correctness"]["reasoning_effort"] == "max"
    assert manifest["configuration"]["scope"]["model"] == "shared-cli-model"
    assert manifest["configuration"]["scope"]["reasoning_effort"] == "xhigh"


def test_cli_timeout_overrides_support_unlimited_and_role_precedence(tmp_path, capsys) -> None:
    backend = ScriptedJudgeBackend(
        [repair("repaired proof"), minor_scope(), direct_pass(), minor_scope()]
    )
    args = [
        *_arguments(tmp_path),
        "--timeout-seconds",
        "none",
        "--correctness-timeout-seconds",
        "45.5",
    ]

    code = main(args, backend=backend)

    captured = capsys.readouterr()
    assert code == EXIT_SUCCESS
    assert captured.out == "0.5\n"
    assert captured.err == ""
    correctness_requests = [
        request for request in backend.requests if request.kind is RequestKind.CORRECTNESS
    ]
    scope_requests = [request for request in backend.requests if request.kind is RequestKind.SCOPE]
    assert correctness_requests
    assert scope_requests
    assert all(
        request.model_configuration.timeout_seconds == 45.5 for request in correctness_requests
    )
    assert all(request.model_configuration.timeout_seconds is None for request in scope_requests)

    manifest = json.loads((tmp_path / "run/manifest.json").read_text(encoding="utf-8"))
    request_artifact = json.loads(
        (tmp_path / "run/rounds/00/scope/per-round/attempt-01/request.json").read_text(
            encoding="utf-8"
        )
    )
    assert manifest["configuration"]["correctness"]["timeout_seconds"] == 45.5
    assert manifest["configuration"]["scope"]["timeout_seconds"] is None
    assert request_artifact["model_configuration"]["timeout_seconds"] is None


def test_cli_omitted_timeout_override_inherits_configuration(tmp_path, capsys) -> None:
    backend = ScriptedJudgeBackend([direct_pass()])

    code = main(_arguments(tmp_path), backend=backend)

    captured = capsys.readouterr()
    assert code == EXIT_SUCCESS
    assert captured.out == "1\n"
    assert backend.requests[0].model_configuration.timeout_seconds == 10.0


@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf", "forever"])
def test_cli_rejects_invalid_timeout_override(tmp_path, value: str) -> None:
    with pytest.raises(SystemExit) as exc_info:
        main(
            [*_arguments(tmp_path), "--timeout-seconds", value],
            backend=ScriptedJudgeBackend([]),
        )
    assert exc_info.value.code == 2


def test_yaml_null_timeout_is_accepted_as_unlimited(tmp_path, capsys) -> None:
    args = _arguments(tmp_path)
    config_path = Path(args[6])
    configuration = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    configuration["correctness"]["timeout_seconds"] = None
    config_path.write_text(yaml.safe_dump(configuration), encoding="utf-8")
    backend = ScriptedJudgeBackend([direct_pass()])

    code = main(args, backend=backend)

    captured = capsys.readouterr()
    assert code == EXIT_SUCCESS
    assert captured.out == "1\n"
    assert backend.requests[0].model_configuration.timeout_seconds is None
    manifest = json.loads((tmp_path / "run/manifest.json").read_text(encoding="utf-8"))
    assert manifest["configuration"]["correctness"]["timeout_seconds"] is None


@pytest.mark.parametrize("value", [0.0, -1.0, float("inf"), float("nan"), "none"])
def test_yaml_rejects_invalid_timeout(tmp_path, capsys, value: object) -> None:
    args = _arguments(tmp_path)
    config_path = Path(args[6])
    configuration = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    configuration["correctness"]["timeout_seconds"] = value
    config_path.write_text(yaml.safe_dump(configuration), encoding="utf-8")

    code = main(args, backend=ScriptedJudgeBackend([]))

    captured = capsys.readouterr()
    assert code == EXIT_CONFIGURATION
    assert captured.err.startswith("configuration error:")
    assert not (tmp_path / "run").exists()


@pytest.mark.parametrize(
    "override",
    [
        ["--model", "   "],
        ["--reasoning-effort", "extreme"],
        ["--correctness-reasoning-effort", "extreme"],
        ["--scope-reasoning-effort", "extreme"],
    ],
)
def test_cli_rejects_invalid_model_overrides(tmp_path, override: list[str]) -> None:
    with pytest.raises(SystemExit) as exc_info:
        main(_arguments(tmp_path) + override, backend=ScriptedJudgeBackend([]))
    assert exc_info.value.code == 2


def test_cli_max_repair_rounds_override_stops_before_scope_audit(tmp_path, capsys) -> None:
    backend = ScriptedJudgeBackend([repair("repaired proof")])
    code = main(
        [*_arguments(tmp_path), "--max-repair-rounds", "0"],
        backend=backend,
    )

    captured = capsys.readouterr()
    assert code == EXIT_SUCCESS
    assert captured.out == "0\n"
    assert captured.err == ""
    assert len(backend.requests) == 1
    assert backend.requests[0].kind is RequestKind.CORRECTNESS

    manifest = json.loads((tmp_path / "run/manifest.json").read_text(encoding="utf-8"))
    result = json.loads((tmp_path / "run/result.json").read_text(encoding="utf-8"))
    assert manifest["configuration"]["max_repair_rounds"] == 0
    assert result["category"] == "REPAIR_BUDGET_EXHAUSTED"


@pytest.mark.parametrize("value", ["-1", "3"])
def test_cli_rejects_repair_round_override_outside_protocol_limit(tmp_path, value: str) -> None:
    with pytest.raises(SystemExit) as exc_info:
        main(
            [*_arguments(tmp_path), "--max-repair-rounds", value],
            backend=ScriptedJudgeBackend([]),
        )
    assert exc_info.value.code == 2
