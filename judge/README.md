# harness-eval judge

This self-contained component implements `node-judge-v1`, an auditable,
repair-aware proof judge for one problem statement and one candidate proof.

## Scores and decisions

The correctness model returns a structured decision (`PASS`, `REPAIR`,
`REJECT`, or `INVALID_INPUT`); it never assigns a number. The controller maps
the complete fresh-context workflow to:

- `1`: direct pass with no adopted repair;
- `0.5`: pass after one or two independently scope-audited minor repairs; or
- `0`: a scored rejection, including incomplete submissions and failed,
  over-budget, or major-scope repairs.

Infrastructure failures and malformed benchmark statements are unscored. They
have `score: null`, produce no scalar on stdout, and use a nonzero exit code.
A positive automated judgment means that this protocol found no defect; it is
not a formal proof certificate, especially for a genuinely open problem.

Repair scope is judged semantically rather than by edit length. A minor repair
may add genuine localized reasoning—for example, a short auxiliary claim, a
missing theorem precondition, a routine omitted case, a corrected local lemma,
or a replacement derivation serving the same intermediate role—when the
original proof already contains the central insight and recognizable high-level
route. A repair is major when it changes the claim or proof architecture,
supplies a missing central idea, replaces a pivotal argument with a fundamentally
different one, or substantially reconstructs the solution. Mathematical
correctness remains unchanged: every adopted repair is audited again from
scratch before it can pass.

## Fresh-context roles

Every correctness round is a new stateless request that receives exactly the
problem statement and current proof. Every repair is checked by a separate,
fresh scope auditor, first per round and then cumulatively against the original
proof after a repaired proof passes. No tools, conversation state, prior
response ID, repair count, producer identity, or score state is exposed.
The scope result remains deliberately binary: `MAJOR` requires a concrete
central change or preservation violation; uncertainty or the mere presence of
new localized reasoning is not enough by itself.

## Setup and CLI

Python 3.11 or newer is required. Install the package and offline test tools:

```console
cd judge
python -m pip install -e ".[dev]"
```

Copy and calibrate `configs/judge.example.yaml` before a scored experiment. The
checked-in example is deliberately labeled uncalibrated. It names every model,
reasoning effort, timeout, service tier, and output limit explicitly. Live runs
use the `openai` backend by default and read the API credential only from
`OPENAI_API_KEY`.

```console
python -m harness_eval judge \
  --problem problem.md \
  --proof proof.md \
  --config configs/judge.example.yaml \
  --run-dir runs/example
```

To run the two judge roles through the locally installed Codex CLI instead,
authenticate Codex first and select the `codex` backend:

```console
codex login
python -m harness_eval judge \
  --problem problem.md \
  --proof proof.md \
  --config configs/judge.example.yaml \
  --run-dir runs/codex-example \
  --backend codex
```

Use `--codex-executable /path/to/codex` when `codex` is not on `PATH`. This
backend uses a fresh `codex exec` process for every correctness and scope call.
Each process is ephemeral, runs in an isolated empty directory with a read-only
sandbox, ignores user configuration and rules, disables shell, web, image,
plugin, memory, hook, and multi-agent features, and requires the same strict
JSON output schema. An unexpected tool event fails the call. Codex reuses its
saved CLI authentication; `OPENAI_API_KEY` is not required by this backend. See
the official [Codex non-interactive mode](https://developers.openai.com/codex/noninteractive/)
documentation.

The YAML `provider: openai` value remains unchanged for both modes because the
provider is still OpenAI; `--backend` selects whether the judge invokes the
Responses API client directly or delegates each call to the Codex CLI.

The YAML values are the baseline for every run. Override the model and
reasoning effort for both roles from the command line when needed:

```console
python -m harness_eval judge \
  --problem problem.md \
  --proof proof.md \
  --config configs/judge.example.yaml \
  --run-dir runs/example \
  --model gpt-5.4 \
  --reasoning-effort high
```

Use `--correctness-model`, `--correctness-reasoning-effort`, `--scope-model`,
and `--scope-reasoning-effort` to override the roles independently. A
role-specific option takes precedence over its shared counterpart. Accepted
configuration values are `none`, `minimal`, `low`, `medium`, `high`, `xhigh`,
and `max`; actual support depends on the selected model and backend. The Codex
backend rejects `none` and forwards every other accepted value without silently
downgrading it.

Timeouts can also be inherited from YAML or overridden per invocation. Use a
positive number of seconds for a finite deadline, or the literal `none` for no
client-side deadline:

```console
python -m harness_eval judge \
  --problem problem.md \
  --proof proof.md \
  --config configs/judge.example.yaml \
  --run-dir runs/unlimited-example \
  --timeout-seconds none
```

`--timeout-seconds` applies to both roles. Use
`--correctness-timeout-seconds` or `--scope-timeout-seconds` to override one
role; a role-specific value takes precedence over the shared value. Omitting
all three options preserves the YAML settings. In YAML, set `timeout_seconds`
to a positive finite number or `null` for unlimited. The resolved number or
`null` is recorded in the manifest and each request artifact. Unlimited means
that this component does not terminate a pending API request or Codex process;
provider, network, operating-system, or manual interruptions can still end it.

Use `--max-repair-rounds` to lower the repair budget from the protocol maximum
of two; accepted values are `0`, `1`, and `2`. The resolved values are recorded
in `manifest.json`, together with the selected backend.

Codex receives the configured model, reasoning effort, timeout, service tier,
and response schema. The Codex CLI has no direct equivalent of the API's
`max_output_tokens` setting, so that field is recorded but is not enforced for
Codex runs. Treat the Codex backend as a separate calibration surface when
comparing benchmark results.

On a scored run, stdout contains only `1`, `0.5`, or `0` plus a newline.
Diagnostics go to stderr. The immutable run directory contains `manifest.json`,
`result.json`, original/final proofs, and per-round request, raw response,
validated response, usage, retry, model, and latency records. Existing nonempty
run directories are never overwritten.

Exit codes are `0` for a scored result, `3` for unscored judge infrastructure,
`4` for unscored benchmark input, `5` for configuration/run-directory errors,
and `70` for an internal error. Invalid command-line usage exits `2`.

Run artifacts contain the complete problem, proofs, serialized requests, and raw
model outputs. Treat them as potentially sensitive experiment data. The
repository's `judge/runs/` directory is Git-ignored.

## Tests

The default suite is entirely offline and uses the deterministic scripted
backend:

```console
ruff check .
ruff format --check .
mypy src
pytest
```

`tests/test_live_smoke.py` contains two opt-in elementary live cases. It is
skipped unless `RUN_LIVE_JUDGE_SMOKE=1`, requires `OPENAI_API_KEY`, and spends
API credits. Do not enable it unintentionally.

The default suite tests the Codex subprocess contract with a fake process; it
does not launch Codex or consume Codex usage.

For an API-free end-to-end CLI demonstration, use
`examples/fake_backend_cli.py` with scenario `direct-pass`,
`minor-revision-pass`, or `reject`. The three scenarios print `1`, `0.5`, and
`0`, respectively, while exercising the same controller, CLI, and artifact
writer with scripted model responses.
