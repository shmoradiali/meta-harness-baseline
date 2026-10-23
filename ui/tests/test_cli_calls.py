"""Offline tests: the ledger lists the Codex processes a codex-cli-v1 harness started (call folders
with cli-inputs/ and no prompt.txt), counts their tokens and reads how each ended.

    python -m unittest discover -s ui/tests -p test_cli_calls.py -v
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

UI = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(UI.parent / "runner"))
sys.path.append(str(UI))

import ledger


def write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(value if isinstance(value, str) else json.dumps(value), encoding="utf-8")


class CliCallTests(unittest.TestCase):
    def call(self, solver, number, returncode, ended=True):
        folder = solver / f"call-{number:03d}"
        (folder / "cli-inputs").mkdir(parents=True)
        write(folder / "request.json", {"kind": "base_model", "backend": "codex", "transport": "exec",
                                        "model": {"model": "gpt-6.1-sol", "backend": "codex"}})
        write(folder / "launch.json", {"command": ["codex", "exec", "--json", "-"]})
        write(folder / "usage.json", [{"input_tokens": 1000, "cached_input_tokens": 600,
                                       "cache_write_input_tokens": 0, "output_tokens": 50,
                                       "reasoning_output_tokens": 30}])
        if ended:
            write(folder / "process.json", {"returncode": returncode, "exit_code": returncode})
            write(folder / "observer.json", {"version": 1, "transport": "exec", "partial": False,
                                             "errors": [], "ended_at": "2026-10-23T10:00:00+00:00"})
        return folder

    def test_a_harness_codex_calls_are_listed_with_their_tokens_and_end(self):
        with tempfile.TemporaryDirectory() as temporary:
            run = Path(temporary) / "run"
            solver = run / "rounds" / "01" / "evaluation" / "problem_answer-01-c1" / "solver-001"
            write(solver / "launch.json", {"students": [{"model": "gpt-6.1-sol", "backend": "codex"}]})
            self.call(solver, 1, 1)        # refused by a busy backend: ended, failed
            self.call(solver, 2, 0)        # answered
            self.call(solver, 3, None, ended=False)  # still running
            rows = ledger.scan_run(str(run), books={})
            by_call = {row["sub"].rsplit("/", 1)[-1]: row for row in rows}
            self.assertEqual(sorted(by_call), ["call-001", "call-002", "call-003"])
            self.assertTrue(all(row["kind"] == "base_model" for row in rows))
            self.assertEqual((by_call["call-001"]["status"], by_call["call-002"]["status"],
                              by_call["call-003"]["status"]), ("error", "ok", "running"))
            totals = ledger.usage_totals(rows)["total"]
            self.assertEqual(totals["calls"], 3)
            self.assertEqual(totals["fresh_input"], 3 * 400)
            self.assertEqual(totals["cached_input"], 3 * 600)

    def test_a_folder_without_cli_inputs_or_prompt_is_not_a_call(self):
        with tempfile.TemporaryDirectory() as temporary:
            run = Path(temporary) / "run"
            folder = run / "rounds" / "01" / "evaluation" / "problem_answer-01-c1" / "solver-001" / "call-001"
            write(folder / "request.json", {"kind": "base_model"})
            self.assertEqual(ledger.scan_run(str(run), books={}), [])


if __name__ == "__main__":
    unittest.main()
