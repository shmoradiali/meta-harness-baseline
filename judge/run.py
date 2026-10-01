"""Run the bundled judge from any working directory, without a global installation."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from harness_eval.cli import entrypoint

if __name__ == "__main__":
    entrypoint()
