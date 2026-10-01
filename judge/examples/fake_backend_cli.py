"""Offline CLI demonstration; this never creates an OpenAI client."""

from __future__ import annotations

import argparse
from pathlib import Path

from harness_eval.cli import main
from harness_eval.judge.backend import ScriptedJudgeBackend


def _pass() -> dict[str, object]:
    return {
        "protocol_version": "node-judge-v1",
        "decision": "PASS",
        "reason_code": "NO_DEFECT",
        "issues": [],
        "revised_proof": None,
        "repair_summary": [],
    }


def _repair() -> dict[str, object]:
    return {
        "protocol_version": "node-judge-v1",
        "decision": "REPAIR",
        "reason_code": "MINOR_DEFECTS_REPAIRED",
        "issues": [
            {
                "severity": "MINOR",
                "category": "CALCULATION",
                "location": "line 1",
                "description": "offline scripted local defect",
                "impact": "the local step is incorrect as written",
            }
        ],
        "revised_proof": "Offline fake repaired proof.",
        "repair_summary": [
            {
                "issue_index": 0,
                "location": "line 1",
                "change": "correct the offline scripted local step",
            }
        ],
    }


def _minor_scope() -> dict[str, object]:
    return {
        "scope": "MINOR",
        "reason": "offline scripted localized edit",
        "claim_preserved": True,
        "assumptions_preserved": True,
        "strategy_preserved": True,
        "bounds_preserved": True,
        "new_substantive_ideas": [],
    }


def _reject() -> dict[str, object]:
    return {
        "protocol_version": "node-judge-v1",
        "decision": "REJECT",
        "reason_code": "MAJOR_DEFECT",
        "issues": [
            {
                "severity": "MAJOR",
                "category": "LOGIC",
                "location": "core inference",
                "description": "offline scripted pivotal gap",
                "impact": "the conclusion does not follow",
            }
        ],
        "revised_proof": None,
        "repair_summary": [],
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "scenario",
        choices=["direct-pass", "minor-revision-pass", "reject"],
    )
    parser.add_argument("--problem", type=Path, required=True)
    parser.add_argument("--proof", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--run-dir", type=Path, required=True)
    return parser.parse_args()


def entrypoint() -> int:
    args = parse_args()
    scripts: dict[str, list[object]] = {
        "direct-pass": [_pass()],
        "minor-revision-pass": [
            _repair(),
            _minor_scope(),
            _pass(),
            _minor_scope(),
        ],
        "reject": [_reject()],
    }
    return main(
        [
            "judge",
            "--problem",
            str(args.problem),
            "--proof",
            str(args.proof),
            "--config",
            str(args.config),
            "--run-dir",
            str(args.run_dir),
        ],
        backend=ScriptedJudgeBackend(scripts[args.scenario]),
    )


if __name__ == "__main__":
    raise SystemExit(entrypoint())
