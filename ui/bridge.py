"""Questions the UI asks the real runner, answered as one JSON object on stdout.

The web server runs on whatever `python` is at hand (3.8+), while run.py needs 3.11+.
So the server executes this file with the chosen runner interpreter and lets run.py
itself load and validate configurations. Nothing here calls a model.

    python ui/bridge.py probe
    python ui/bridge.py plan --config workflows/workflow.local.yaml [--preflight]

`plan` only reads, and starts nothing that the workflow file names: the page asks for a plan as
soon as a file is selected. Its checks are run.py's own (run.preflight), made while this process
refuses to start any program. With --preflight (the user asked for a check) run.preflight runs
exactly as `run.py check` runs it.
"""

import contextlib
import io
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

UI_DIR = Path(__file__).resolve().parent
ROOT = UI_DIR.parent
MINIMUM = (3, 11)


def version_of(distribution):
    """Read installed-package metadata only: importing (say) an old openai drags in half of PyData."""
    try:
        from importlib import metadata

        return {"ok": True, "version": str(metadata.version(distribution))}
    except Exception as error:  # noqa: BLE001 -- not installed, or a Python too old for importlib.metadata.
        return {"ok": False, "error": f"not installed ({type(error).__name__})"}


def probe():
    names = {"yaml": "PyYAML", "pytest": "pytest"}
    modules = {name: version_of(distribution) for name, distribution in names.items()}
    result = {
        "executable": sys.executable,
        "version": ".".join(str(part) for part in sys.version_info[:3]),
        "version_ok": sys.version_info[:2] >= MINIMUM,
        "modules": modules,
        # "judge" keeps its v1 name: it means this Python can import run.py and the critic judge.
        "judge": {"ok": False, "error": "not checked"},
    }
    if result["version_ok"] and modules["yaml"]["ok"]:
        try:
            completed = subprocess.run(
                [sys.executable, "-B", "-c", "import run, judge.critic"],
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            if completed.returncode == 0:
                result["judge"] = {"ok": True}
            else:
                result["judge"] = {"ok": False, "error": completed.stderr.strip()[-600:]}
        except (OSError, subprocess.SubprocessError) as error:
            result["judge"] = {"ok": False, "error": str(error)}
    elif not result["version_ok"]:
        result["judge"]["error"] = "needs Python 3.11 or newer"
    else:
        result["judge"]["error"] = f"yaml: {modules['yaml']['error']}"
    return result


class Refused(BaseException):
    """A check tried to start a program while the plan was only reading.

    Not an Exception, so that no `except Exception` on the way can mistake it for a failed check.
    """


# The audit events of every way Python starts another program.
STARTS = (
    "subprocess.Popen",
    "os.system",
    "os.exec",
    "os.posix_spawn",
    "os.spawn",
    "os.fork",
    "os.forkpty",
    "os.startfile",
)
_reading = set()  # Threads that may not start a program right now.
_hooked = []


def _program(event, arguments):
    """The program an audit event is about to start, as far as its arguments tell."""
    for value in arguments:
        if isinstance(value, (list, tuple)) and value:
            return str(value[0])
        if isinstance(value, (str, bytes, os.PathLike)):
            return os.fsdecode(value)
    return event


def _refuse(event, arguments):
    if threading.get_ident() in _reading and event.split("/")[0] in STARTS:
        raise Refused(_program(event, arguments))


@contextlib.contextmanager
def reading_only():
    """Within this block the current thread cannot start a program: trying raises Refused.

    An audit hook cannot be removed again, so it is added once and does nothing outside the block.
    """
    if not _hooked:
        sys.addaudithook(_refuse)
        _hooked.append(_refuse)
    _reading.add(threading.get_ident())
    try:
        yield
    finally:
        _reading.discard(threading.get_ident())


def check_preflight(run, config, requested):
    """{"ok": True | False | None, ...} for run.preflight, with "warnings" when it printed any.

    Without `requested` its checks run while starting a program is refused, because a workflow file
    is read as soon as it is selected. None means a check would have started a program and was not
    made. With `requested` (Validate, Check setup, Start, Resume) it runs as `run.py check` runs it.
    """
    printed = io.StringIO()
    try:
        with contextlib.redirect_stderr(printed):
            if requested:
                run.preflight(config)
            else:
                with reading_only():
                    run.preflight(config)
    except Refused as refused:
        result = {
            "ok": None,
            "skipped": (
                f"Not fully checked yet: one check would start {refused}, and a program a workflow "
                "file names is started only on request. Validate, Check setup, Start and Resume "
                "make that check."
            ),
        }
    except Exception as error:  # noqa: BLE001 -- report exactly what run.py would say.
        result = {"ok": False, "error": str(error) or type(error).__name__}
    else:
        result = {"ok": True}
    warnings = [line for line in printed.getvalue().splitlines() if line.strip()]
    if warnings:
        result["warnings"] = warnings
    return result


def changed_files(frozen, actual):
    """' (notes.md was added, harness.py was changed)': how a bundle differs from its frozen listing."""
    if not isinstance(frozen, dict) or not isinstance(actual, dict):
        return ""
    notes = []
    for name in sorted(set(frozen) | set(actual)):
        if name not in frozen:
            notes.append(f"{name} was added")
        elif name not in actual:
            notes.append(f"{name} is missing")
        elif frozen[name] != actual[name]:
            notes.append(f"{name} was changed")
    if not notes:
        return ""
    return " (" + ", ".join(notes[:5]) + (", ..." if len(notes) > 5 else "") + ")"


def later_checks(config, run_id):
    """What run.search() checks after the identity when it resumes, in its order and its own words.

    Round by round the origin of the harness folder (storage.allocate), the frozen source
    (storage.verify_source) and, once a round has a result, the selected candidate and the
    exported best/ folder (run.export_incumbent). run.py stops at the first failure; this goes on,
    so everything that needs undoing is listed at once. It only reads: at the same points run.py
    would also allocate and export.
    """
    import storage
    from runtime import read_json, source_hashes

    run_dir = Path(config["search"]["run_dir"])
    found = []

    def failed(where, error):
        text = str(error)
        if not text or not isinstance(error, (OSError, ValueError)):
            text = f"{type(error).__name__}: {text}".rstrip(": ")
        found.append(f"{where}: {text}")

    def load(path):
        try:
            return read_json(path)
        except ValueError as error:  # Not JSON. run.py's message does not name the file; this does.
            raise ValueError(f"{error} ({path})") from error

    def source_detail(candidate):
        try:
            frozen = read_json(candidate / "source.json")["files"]
            return changed_files(frozen, source_hashes(candidate / "src"))
        except Exception:  # noqa: BLE001 -- detail only; the failure itself is already reported.
            return ""

    def export():
        numbers = []
        for pointer in sorted((run_dir / "rounds").glob("*.json")):
            try:
                numbers.append(int(pointer.stem))
            except ValueError as error:
                raise ValueError(f"{error} ({pointer} is not a round pointer)") from error
        candidates = [storage.candidate(config, number) for number in numbers]
        rounds = [load(c / "result.json") for c in candidates if (c / "result.json").exists()]
        rounds.sort(key=lambda entry: entry["iteration"])
        if not rounds or rounds[-1]["winner"] is None:
            return
        winner = storage.candidate(config, rounds[-1]["winner"])
        frozen = load(winner / "source.json")["files"]
        actual = source_hashes(winner / "src")
        if actual != frozen:
            detail = changed_files(frozen, actual)
            raise ValueError(
                f"Selected candidate changed since evaluation: {winner / 'src'}{detail}"
            )
        best = run_dir / "best"
        manifest = best / "manifest.json"
        if not manifest.exists():
            return  # run.py exports again.
        if load(manifest).get("selected_after_round") == rounds[-1]["iteration"]:
            actual = source_hashes(best)
            actual.pop("manifest.json", None)
            if actual != frozen:
                detail = changed_files(frozen, actual)
                raise ValueError(f"Exported harness or prompts changed: {best}{detail}")

    exported = False
    for iteration in range(1, config["search"]["iterations"] + 1):
        if not (run_dir / "rounds" / f"{iteration:03d}.json").exists():
            break  # run.py allocates a new harness folder here: the rest is new work.
        where, finished = f"round {iteration}", None
        try:
            candidate = storage.candidate(config, iteration)
            where += f" ({candidate.name})"
            if load(candidate / "origin.json") != {"run_id": run_id, "iteration": iteration}:
                raise ValueError("Harness origin does not match this run/round")
            finished = (candidate / "result.json").exists()
            if (candidate / "source.json").exists():
                try:
                    storage.verify_source(candidate)
                except ValueError as error:
                    raise ValueError(f"{error}{source_detail(candidate)}") from error
            if finished and "winner" not in load(candidate / "result.json"):
                raise KeyError("winner")
        except Exception as error:  # noqa: BLE001
            failed(where, error)
        if finished is False:
            break  # run.py starts working on this round.
        if finished and not exported:
            # run.py repeats this after every finished round; the outcome is the same each time.
            exported = True
            try:
                export()
            except Exception as error:  # noqa: BLE001
                failed("export of the best harness", error)
    return found


def dig(value, *keys):
    """value[key][key]..., or None as soon as a level is missing or is not a mapping."""
    for key in keys:
        value = value.get(key) if isinstance(value, dict) else None
    return value


def failure(error):
    """An exception as one line for the page: its own words, or its type when it has none."""
    if isinstance(error, KeyError):
        return f"Missing setting: {error}"
    return str(error) or type(error).__name__


def benchmark_kind(path):
    """'folder', 'file' or 'missing' for the resolved benchmark.path; '' when it is not set."""
    if not path:
        return ""
    if os.path.isdir(path):
        return "folder"
    return "file" if os.path.isfile(path) else "missing"


def batches(run, problems, config):
    """Each round's problem IDs as run.sample_batch draws them, up to 500 rounds and 100000 IDs."""
    found, total = [], 0
    for iteration in range(1, min(config["search"]["iterations"], 500) + 1):
        ids = [
            problem["id"] for problem in run.sample_batch(problems, config["benchmark"], iteration)
        ]
        total += len(ids)
        if found and total > 100000:
            break
        found.append(ids)
    return found


def seed_of(run, value):
    """The seed harness as round 1 would copy it: {"path", "folder", "files"} or {"path", "error"}."""
    if not value:
        return None
    seed = {"path": value}
    try:
        seed["folder"] = str(run.seed_folder(value))
        seed["files"] = sorted(run.check_seed(value))
    except Exception as error:  # noqa: BLE001 -- run.preflight reports the same failure.
        seed["error"] = failure(error)
    return seed


def record(path):
    """A JSON object from a file, or None when the file is missing or holds anything else."""
    from runtime import read_json

    try:
        value = read_json(path) if path.is_file() else None
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def setting_lines(run, saved, current, name):
    """run.setting_changes, except that a list (a command line) is compared element by element, so
    that a long command shows the argument that changed instead of both commands cut short."""
    if isinstance(saved, dict) and isinstance(current, dict):
        found = []
        for key in sorted(set(saved) | set(current), key=str):
            found += setting_lines(
                run, saved.get(key, run.MISSING), current.get(key, run.MISSING), f"{name}.{key}"
            )
        return found
    if saved == current:
        return []
    if isinstance(saved, list) and isinstance(current, list):
        found = []
        for index in range(max(len(saved), len(current))):
            found += setting_lines(
                run,
                saved[index] if index < len(saved) else run.MISSING,
                current[index] if index < len(current) else run.MISSING,
                f"{name}[{index}]",
            )
        if len(found) > 6:  # Something was inserted or removed: every later argument moved.
            found = found[:5] + [f"{name}: {len(found) - 5} more arguments differ"]
        return found
    if isinstance(saved, str) and isinstance(current, str) and max(len(saved), len(current)) > 120:
        # Two long paths: start both where they begin to differ, so the shortening keeps that part.
        same = len(os.path.commonprefix([saved, current]))
        if same > 30:
            saved, current = "..." + saved[same - 20 :], "..." + current[same - 20 :]
    return [f"{name}: {run.shown(saved)} -> {run.shown(current)}"]


def soft_changes(run, saved, config):
    """What changed since the run last started or resumed among the things that may change between
    rounds (run.soft_state: the proposer settings, search.iterations, search.evaluation_workers,
    the answers, the proposer's prompts and research.py), in plain words. For information only."""
    before = saved.get("soft") if isinstance(saved.get("soft"), dict) else None
    if before is None:
        return []
    now = run.soft_state(config)
    lines = setting_lines(run, before.get("proposer", run.MISSING), now["proposer"], "proposer")
    for key in ("iterations", "evaluation_workers"):
        if before.get(key) != now[key]:
            lines.append(f"search.{key}: {run.shown(before.get(key, run.MISSING))} -> {now[key]}")
    labels = (("answers_sha256", "answers"), ("source_sha256", "proposer prompts and research.py"))
    for key, label in labels:
        lines += [
            f"{label}: {line}" for line in run.file_changes(before.get(key, run.MISSING), now[key])
        ]
    return lines[:40]


def resume_check(run, config):
    """Whether `run.py search --resume` would accept this configuration for the run in run_dir.

    The identity comparison is run.resume_check's own (the settings without the proposer, rounds and
    parallelism; the problems; the judge; the seed harness; the runner code). run.search() then checks
    the memory files that were there when the run started, and the run's own files round by round;
    those checks are repeated here. Also what a resume would do about a pause, and what changed among
    the things that may change between rounds.

    "added_problems" lists the problem files added to the problem folder since the run started
    (run.py gives it only when that is the only way the problem set differs), and "new_problems"
    says that --accept-new-problems would let a resume go on: the problem set, and at most the
    runner code, differ, by those additions alone, and none of the run's own files is amiss.
    """
    from research import digest

    run_dir = Path(config["search"]["run_dir"])
    resume = {
        "run_exists": (run_dir / "run.json").is_file(),
        "run_dir_empty": True,
        # The same keys whether or not a run exists, so the page never meets a missing one.
        "can_resume": None,
        "differences": [],
        "parts": [],
        "runner_only": False,
        "added_problems": [],
        "new_problems": False,
        "stop_after": None,
        "paused": None,
        "soft_changes": [],
    }
    if run_dir.is_dir():
        resume["run_dir_empty"] = run.run_dir_empty(run_dir)
    if not resume["run_exists"]:
        return resume
    try:
        check = run.resume_check(config)
        changed = list(check["differences"])
        parts = list(check["parts"])
        added = [str(identifier) for identifier in check.get("added_problems") or []]
        saved = record(run_dir / "run.json") or {}
        memory = Path(config["storage"]["memory_dir"])
        later = []
        for name, expected in (saved.get("initial_memory") or {}).items():
            if run.hidden_name(name):
                continue  # Recorded by an older run.py; it skips them too.
            target = memory / name
            if not target.is_file() or digest(target) != expected:
                later.append(f"Pre-existing memory changed during this run: {name}")
                if len(later) > 60:
                    break
        # run.py goes on to check the run's own files. With another memory folder every round would
        # look foreign, so those are left out then.
        if dig(saved, "identity", "config", "storage", "memory_dir") == str(memory):
            later += later_checks(config, saved.get("id"))
        stop_after = saved.get("stop_after")
        if isinstance(stop_after, bool) or not isinstance(stop_after, int) or stop_after < 1:
            stop_after = None
        resume.update(
            can_resume=check["can_resume"] and not later,
            differences=(changed + later)[:60],
            parts=parts,
            # Only the runner code differs: `--accept-runner-changes` lets the resume go on.
            runner_only=parts == ["source"] and not later,
            # Problems were added since the run started: `--accept-new-problems` (and, when the
            # runner code differs too, `--accept-runner-changes`) lets the resume go on.
            added_problems=added,
            new_problems=(
                bool(added and parts) and set(parts) <= {"benchmark", "source"} and not later
            ),
            # The pause a bare --resume still honours (run.json stop_after), and the one in place.
            stop_after=stop_after,
            paused=record(run_dir / "paused.json"),
            soft_changes=soft_changes(run, saved, config),
        )
    except Exception as error:  # noqa: BLE001
        resume.update(
            can_resume=False,
            differences=[f"could not compare: {type(error).__name__}: {error}"],
            parts=[],
            runner_only=False,
            added_problems=[],
            new_problems=False,
        )
    return resume


def plan(config_path, preflight=False):
    sys.path[:] = [entry for entry in sys.path if entry and Path(entry).resolve() != UI_DIR]
    sys.path.insert(0, str(ROOT))
    import run
    import runtime

    result = {"ok": False, "python": sys.executable}
    try:
        config = run.load_config(Path(config_path))
    except Exception as error:  # noqa: BLE001 -- report exactly what run.py would say.
        result["error"] = f"{type(error).__name__}: {failure(error)}"
        return result
    result.update(ok=True, config=config)
    benchmark, search = config["benchmark"], config["search"]
    result["benchmark"] = {"path": benchmark["path"], "kind": benchmark_kind(benchmark["path"])}
    result["description"] = run.describe_batches(config)
    try:
        problems = run.load_problems(benchmark)
        result["problems"] = {
            "count": len(problems),
            "ids": [problem["id"] for problem in problems[:3000]],
        }
        if any("source" in problem for problem in problems):
            result["problems"]["files"] = {p["id"]: p["source"] for p in problems[:3000]}
        result["batches"] = batches(run, problems, config)
    except Exception as error:  # noqa: BLE001
        result["problems_error"] = failure(error)
        if not benchmark["path"]:
            result["problems_error"] = (
                "Set benchmark.path to the problem folder (one file per problem: .md, .txt, .tex "
                "or no extension) or to a CSV or JSONL file."
            )
    proposer = config["proposer"]
    result["proposer"] = {
        "name": proposer["model"],
        "backend": proposer.get("backend", "codex"),
        "effort": proposer["effort"],
        "ultracode": bool(proposer.get("ultracode", False)),
        "web_search": proposer.get("web_search", "live"),
        "network": bool(proposer.get("network", True)),
        "timeout_seconds": proposer.get("timeout_seconds", 0),
    }
    result["students"] = [run.student_settings(model) for model in run.students(config)]
    result["seed"] = seed_of(run, search["seed_harness"])
    result["sandbox"] = {"enabled": search["sandbox"], "available": runtime.sandbox_available()}
    result["selection"] = run.selection_text(config)
    result["preflight"] = check_preflight(run, config, preflight)
    # The same identity run.search() stores in run.json; a resume is refused unless it matches.
    result["resume"] = resume_check(run, config)
    return result


def main(argv):
    rest = [argument for argument in argv[1:] if argument != "--preflight"]
    if argv[:1] == ["probe"]:
        answer = probe()
    elif argv[:1] == ["plan"] and len(rest) == 2 and rest[0] == "--config":
        if sys.version_info[:2] < MINIMUM:
            answer = {
                "ok": False,
                "error": "run.py needs Python 3.11 or newer; choose another interpreter under System.",
            }
        else:
            try:
                answer = plan(rest[1], preflight="--preflight" in argv[1:])
            except Exception as error:  # noqa: BLE001 -- e.g. PyYAML missing in this interpreter.
                answer = {"ok": False, "error": f"{type(error).__name__}: {error}"}
    else:
        print(__doc__, file=sys.stderr)
        return 2
    # ASCII only: the answer has to survive whatever encoding this interpreter's stdout has.
    print(json.dumps(answer, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
