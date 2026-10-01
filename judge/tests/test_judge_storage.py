from __future__ import annotations

import json

import pytest

from harness_eval.judge.storage import RunDirectoryError, RunStorage
from tests.support import backend_result, direct_pass, run_script


def test_artifacts_are_complete_and_manifest_is_auditable(tmp_path) -> None:
    result, _, run_dir = run_script(
        tmp_path,
        [backend_result(direct_pass().model_dump(mode="json"))],
    )
    expected = [
        "manifest.json",
        "result.json",
        "input/problem.md",
        "input/original-proof.md",
        "final-proof.md",
        "rounds/00/correctness/attempt-01/request.json",
        "rounds/00/correctness/attempt-01/raw-response.json",
        "rounds/00/correctness/attempt-01/validated-response.json",
        "rounds/00/correctness/attempt-01/usage.json",
        "rounds/00/correctness/attempt-01/metadata.json",
    ]
    for relative in expected:
        assert (run_dir / relative).is_file(), relative

    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8"))
    persisted_result = json.loads((run_dir / "result.json").read_text(encoding="utf-8"))
    usage = json.loads(
        (run_dir / "rounds/00/correctness/attempt-01/usage.json").read_text(encoding="utf-8")
    )
    request = json.loads(
        (run_dir / "rounds/00/correctness/attempt-01/request.json").read_text(encoding="utf-8")
    )

    assert manifest["status"] == "COMPLETED"
    assert manifest["protocol_version"] == "node-judge-v1"
    assert manifest["backend"] == "scripted"
    assert manifest["result_category"] == "DIRECT_PASS"
    assert manifest["score"] == 1
    assert manifest["prompt_hashes"] == {
        "node_judge_v1": "afe7a2f09c59316dd83986da07f29a60bdd15e50e9a27647877ef7b95105cdf5",
        "repair_scope_auditor_v1": (
            "ab0fad34c7e8416eccfd142d5cc0320abeb0372630cb9deb9741884383a49c74"
        ),
    }
    assert manifest["configuration"]["correctness"]["model"] == "correctness-test-model"
    assert manifest["tool_policy"]["tools_exposed"] is False
    assert manifest["effective_models"]["CORRECTNESS"] == ["effective-test-model"]
    assert persisted_result["run_id"] == result.run_id
    assert persisted_result["category"] == "DIRECT_PASS"
    assert usage == {
        "cached_input_tokens": 3,
        "input_tokens": 11,
        "output_tokens": 7,
        "reasoning_output_tokens": 5,
        "total_tokens": 18,
    }
    assert set(json.loads(request["serialized_payload"])) == {
        "problem_statement",
        "candidate_proof",
    }
    assert request["tool_policy"]["previous_response_id"] is False
    assert "OPENAI_API_KEY" not in json.dumps(manifest)


def test_retry_attempts_are_never_overwritten(tmp_path) -> None:
    _, _, run_dir = run_script(tmp_path, [{"bad": 1}, direct_pass()])
    first = run_dir / "rounds/00/correctness/attempt-01"
    second = run_dir / "rounds/00/correctness/attempt-02"
    assert first.is_dir()
    assert second.is_dir()
    first_metadata = json.loads((first / "metadata.json").read_text(encoding="utf-8"))
    second_metadata = json.loads((second / "metadata.json").read_text(encoding="utf-8"))
    assert first_metadata["failure_kind"] == "MALFORMED_OUTPUT"
    assert second_metadata["failure_kind"] is None


def test_completed_nonempty_run_directory_cannot_be_reused(tmp_path) -> None:
    _, _, run_dir = run_script(tmp_path, [direct_pass()])
    original_result = (run_dir / "result.json").read_bytes()
    with pytest.raises(RunDirectoryError, match="refusing to reuse"):
        RunStorage(run_dir)
    assert (run_dir / "result.json").read_bytes() == original_result


def test_empty_existing_run_directory_is_allowed(tmp_path) -> None:
    run_dir = tmp_path / "empty-run"
    run_dir.mkdir()
    storage = RunStorage(run_dir)
    assert storage.work_directory == run_dir.resolve()


def test_new_run_directory_is_atomically_finalized_without_temp_sibling(tmp_path) -> None:
    _, _, run_dir = run_script(tmp_path, [direct_pass()])
    assert run_dir.is_dir()
    assert list(tmp_path.glob(".run.tmp-*")) == []
