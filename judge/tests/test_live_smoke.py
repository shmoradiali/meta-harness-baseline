from __future__ import annotations

import os
from pathlib import Path

import pytest

from harness_eval.judge.backend import OpenAIResponsesJudgeBackend
from harness_eval.judge.config import load_judge_configuration
from harness_eval.judge.controller import NodeJudgeController
from harness_eval.judge.rendering import (
    CORRECTNESS_PLACEHOLDER,
    SCOPE_PLACEHOLDER,
    load_stable_prompt,
)
from harness_eval.judge.storage import RunStorage
from tests.support import COMPONENT_ROOT

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(
        os.environ.get("RUN_LIVE_JUDGE_SMOKE") != "1" or not os.environ.get("OPENAI_API_KEY"),
        reason="set RUN_LIVE_JUDGE_SMOKE=1 and OPENAI_API_KEY to spend API credits",
    ),
]


@pytest.mark.parametrize(
    "name,problem,proof,expected_score",
    [
        (
            "valid",
            "Prove that the sum of two even integers is even.",
            "Let a=2m and b=2n for integers m,n. Then a+b=2(m+n), and "
            "m+n is an integer, so a+b is even.",
            1,
        ),
        (
            "invalid",
            "Prove that 1 + 1 = 3 in the usual integers.",
            "We have 1 + 1 = 2, hence 1 + 1 = 3.",
            0,
        ),
    ],
)
def test_opt_in_live_elementary_cases(
    tmp_path: Path, name: str, problem: str, proof: str, expected_score: int
) -> None:
    configuration = load_judge_configuration(COMPONENT_ROOT / "configs/judge.example.yaml")
    controller = NodeJudgeController(
        backend=OpenAIResponsesJudgeBackend(),
        configuration=configuration,
        correctness_prompt=load_stable_prompt(
            configuration.correctness_prompt, CORRECTNESS_PLACEHOLDER
        ),
        scope_prompt=load_stable_prompt(configuration.scope_prompt, SCOPE_PLACEHOLDER),
        storage=RunStorage(tmp_path / name),
    )
    result = controller.run(problem_statement=problem, candidate_proof=proof)
    assert result.score == expected_score
