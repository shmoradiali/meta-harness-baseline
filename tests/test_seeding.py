"""Round 1 from a seed harness: a copy of its files, no proposer call, part of the run identity."""

import os
import unittest
from unittest.mock import patch

import test_baseline
from test_baseline import review

import run
import runtime

SEED_FILES = {
    "README.md": "Where this seed comes from",
    "harness.py": "from pathlib import Path\n"
    "PROMPT = (Path(__file__).parent / 'prompts/author.md').read_text()\n"
    "def solve(problem, llm):\n    return llm(PROMPT + problem)\n",
    "notes.txt": "Plain-text prompt",
    "prompts/author.md": "Write a proof of: ",
}


class SeedingTests(unittest.TestCase):
    setUp = test_baseline.BaselineTests.setUp
    file = test_baseline.BaselineTests.file
    config = test_baseline.BaselineTests.config
    candidate = test_baseline.BaselineTests.candidate
    search = test_baseline.BaselineTests.search

    def seed(self):
        for name, text in SEED_FILES.items():
            self.file(f"seed/{name}", text)
        # None of these is part of the seed.
        self.file("seed/helper.py", "VALUE = 1\n")
        self.file("seed/data.json", "{}")
        self.file("seed/.hidden.md", "Hidden")
        self.file("seed/.work/scratch.md", "Runtime scratch")
        self.file("seed/__pycache__/harness.cpython-311.pyc", "bytecode")
        return self.root / "seed"

    def seeded_config(self, path=None):
        config = self.config()
        config["search"]["seed_harness"] = str(path or self.seed())
        return config

    def test_round_one_copies_the_seed_and_makes_no_proposer_call(self):
        seed = self.seed()
        config = self.seeded_config(seed)
        with (
            patch.object(run, "codex_call", wraps=run.codex_call) as proposing,
            patch.object(run, "judge_proof", return_value=review(1)),
        ):
            best = self.search(config)
        self.assertEqual(
            [
                call.args[2].relative_to(self.root / "memory").as_posix()
                for call in proposing.call_args_list
            ],
            ["harness2/proposal-001"],
        )
        first = self.candidate(1)
        self.assertEqual(list(first.glob("proposal-*")), [])
        files = {name: runtime.bundle_hashes(seed)[name] for name in sorted(SEED_FILES)}
        self.assertEqual(
            runtime.read_json(first / "seed.json"), {"seed": str(seed), "files": files}
        )
        self.assertEqual(runtime.bundle_hashes(first / "src"), files)
        self.assertEqual(runtime.read_json(first / "source.json")["files"], files)
        self.assertEqual(
            (first / "rationale.md").read_text(), f"Seeded from {seed}; not proposed by a model.\n"
        )
        self.assertFalse((first / "seed-src").exists())
        rounds = runtime.read_json(self.root / "run" / "rounds.json")
        self.assertEqual([r["seeded"] for r in rounds], [True, False])
        self.assertEqual((rounds[0]["decision"]["rule"], rounds[0]["winner"]), ("first", 1))
        self.assertEqual(rounds[1]["incumbent_harness"], "harness1")
        # The seed's bundled prompt was used, so it really ran.
        call = first / "problem_a" / "evaluation_harness1_challenger" / "solver-001" / "call-001"
        self.assertEqual((call / "prompt.txt").read_text(), "Write a proof of: Problem A")
        identity = runtime.read_json(self.root / "run" / "run.json")["identity"]
        self.assertEqual(identity["seed_sha256"], files)
        index = runtime.read_json(self.root / "run" / "workspace" / "memory_index.json")
        self.assertEqual(index["harnesses"][0]["origin"], "seeded")
        self.assertEqual(runtime.read_json(best.parent / "manifest.json")["harness"], "harness1")

    def test_seed_given_as_its_harness_file(self):
        seed = self.seed()
        config = self.seeded_config(seed / "harness.py")
        config["search"]["iterations"] = 1
        with patch.object(run, "judge_proof", return_value=review(1)):
            self.search(config)
        saved = runtime.read_json(self.candidate(1) / "seed.json")
        self.assertEqual((saved["seed"], sorted(saved["files"])), (str(seed), sorted(SEED_FILES)))

    def test_a_changed_seed_blocks_resume(self):
        seed = self.seed()
        config = self.seeded_config(seed)
        config["search"]["iterations"] = 1
        with patch.object(run, "judge_proof", return_value=review(1)):
            self.search(config)
            # Files that are not part of the seed may change.
            self.file("seed/helper.py", "VALUE = 2\n")
            self.file("seed/.hidden.md", "Changed")
            self.search(config, resume=True)
            for name, text in (("prompts/author.md", "Changed prompt"), ("extra.md", "New prompt")):
                with self.subTest(change=name):
                    original = (seed / name).read_text() if (seed / name).exists() else None
                    self.file(f"seed/{name}", text)
                    with self.assertRaisesRegex(ValueError, "Resume requires unchanged"):
                        self.search(config, resume=True)
                    if original is None:
                        (seed / name).unlink()
                    else:
                        (seed / name).write_text(original)
            self.search(config, resume=True)

    def test_interrupted_seeded_round_resumes_without_copying_or_proposing(self):
        config = self.seeded_config()
        config["search"]["iterations"] = 1
        with (
            patch.object(run, "judge_proof", side_effect=runtime.InfrastructureError("judge down")),
            self.assertRaises(runtime.InfrastructureError),
        ):
            self.search(config)
        first = self.candidate(1)
        before = runtime.bundle_hashes(first / "src")
        self.assertFalse((first / "result.json").exists())
        with (
            patch.object(run, "seed_candidate", side_effect=AssertionError("must not copy again")),
            patch.object(run, "codex_call", side_effect=AssertionError("no proposer in round 1")),
            patch.object(run, "judge_proof", return_value=review(1)),
        ):
            self.search(config, resume=True)
        self.assertEqual(before, runtime.bundle_hashes(first / "src"))
        self.assertTrue(runtime.read_json(first / "result.json")["seeded"])

    def test_a_partial_copy_is_replaced(self):
        config = self.seeded_config()
        config["search"]["iterations"] = 1
        original = run.seed_candidate

        def crash(config, candidate, expected):
            (candidate / "seed-src").mkdir()
            (candidate / "seed-src" / "harness.py").write_text("partial")
            raise KeyboardInterrupt()

        with (
            patch.object(run, "seed_candidate", side_effect=crash),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.search(config)
        self.assertFalse((self.candidate(1) / "src").exists())
        with (
            patch.object(run, "seed_candidate", side_effect=original),
            patch.object(run, "judge_proof", return_value=review(1)),
        ):
            self.search(config, resume=True)
        self.assertEqual(
            (self.candidate(1) / "src" / "harness.py").read_text(), SEED_FILES["harness.py"]
        )

    def test_an_invalid_seed_is_an_invalid_round_and_the_proposer_takes_over(self):
        self.seed()
        self.file("seed/harness.py", "def other(problem, llm):\n    return 'x'\n")
        config = self.seeded_config(self.root / "seed")
        with patch.object(run, "judge_proof", return_value=review(1)):
            best = self.search(config)
        rounds = runtime.read_json(self.root / "run" / "rounds.json")
        self.assertEqual([r["status"] for r in rounds], ["invalid", "complete"])
        self.assertEqual(rounds[1]["decision"]["rule"], "first")
        self.assertEqual(runtime.read_json(best.parent / "manifest.json")["harness"], "harness2")
        with self.assertRaisesRegex(ValueError, "solve"):
            run.preflight(config)

    def test_preflight_checks_the_seed(self):
        cases = {
            "missing": None,
            "no-harness": {"author.md": "A prompt"},
            "syntax": {"harness.py": "def solve(problem, llm)\n"},
            "no-solve": {"harness.py": "def run(problem, llm):\n    return ''\n"},
            "encoding": {"harness.py": SEED_FILES["harness.py"], "bad.md": None},
        }
        for name, files in cases.items():
            with self.subTest(seed=name):
                for file_name, text in (files or {}).items():
                    if text is None:
                        (self.root / name).mkdir(exist_ok=True)
                        (self.root / name / file_name).write_bytes(b"\xff\xfe\xfa")
                    else:
                        self.file(f"{name}/{file_name}", text)
                config = self.seeded_config(self.root / name)
                with self.assertRaises((ValueError, SyntaxError, UnicodeDecodeError)):
                    run.preflight(config)
        self.file("linked/harness.py", SEED_FILES["harness.py"])
        os.symlink(self.root / "seed" / "README.md", self.root / "linked" / "README.md")
        with self.assertRaisesRegex(ValueError, "Links are not supported"):
            run.preflight(self.seeded_config(self.root / "linked"))
        run.preflight(self.seeded_config())
        self.assertEqual(
            sorted(run.check_seed(runtime.ROOT / "seeds" / "tcs_prover")),
            sorted(
                path.relative_to(runtime.ROOT / "seeds" / "tcs_prover").as_posix()
                for path in (runtime.ROOT / "seeds" / "tcs_prover").rglob("*")
                if path.is_file()
                and "__pycache__" not in path.parts
                and (path.suffix in (".md", ".txt") or path.name == "harness.py")
            ),
        )


if __name__ == "__main__":
    unittest.main()
