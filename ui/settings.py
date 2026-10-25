"""What the UI knows about workflow files, and its own small preferences file.

A workflow file is read and edited through the runner's own modules, loaded by path
(runner/workflow.py: the file's format, its outline and its texts; runner/yamledit.py: the
edit that keeps every byte it does not change). Both are written for Python 3.8 with the standard
library and PyYAML, so the UI (which runs on whatever `python` the user has) never imports the
runner itself; what needs the runner (`run.py check --json`) is a child process (server.py).

Nothing here decides what a workflow means: the YAML's own comments are the help text, and
run.py's `check` says what looks wrong.
"""

from __future__ import annotations

import difflib
import hashlib
import importlib.util
import json
import os
import re
import secrets
import sys
import threading
import time
import unicodedata
from pathlib import Path

UI_DIR = Path(__file__).resolve().parent
ROOT = UI_DIR.parent
# MH_UI_STATE moves the UI's own state (token, jobs, exports) elsewhere, e.g. for tests or a second instance.
STATE_DIR = Path(os.environ.get("MH_UI_STATE") or UI_DIR / ".state")
WORKFLOWS = ROOT / "workflows"
# Where the offline demo makes its folders (a test or a launcher may point it elsewhere).
DEMO_PARENT = ROOT / "runs" / "ui-demo"
RUNNER = ROOT / "runner"
TEMPLATES = ("workflow.yaml",)

EFFORTS = ["low", "medium", "high", "xhigh", "max"]
# The efforts the pages offer for each program: low to max for both. Codex also takes ultra, which
# run.py still accepts in a workflow file (with a warning); the pages do not offer it, and a model's
# sub_agents switch is the plain way to Codex's sub-agents.
EFFORTS_BY_BACKEND = {"codex": list(EFFORTS), "claude": list(EFFORTS)}
CLAUDE_MODELS = ["claude-opus-5-5", "claude-sonnet-5-5", "claude-fable-5-1", "claude-haiku-4-5-20251001"]
CODEX_MODELS = ["gpt-6-astra", "gpt-6.1-sol"]  # when this machine's Codex lists none
# Why a shipped file asks before it is written (the page then sends confirm_shipped).
SHIPPED = (
    "{name} is a shipped, tracked workflow file. Saving into it changes the file every copy starts "
    "from; use Save as to make a file of your own (workflows/workflow.local.yaml is git-ignored)."
)


# ------------------------------------------------------------------ the runner's modules
_modules = {}
_modules_lock = threading.Lock()


def runner_module(name):
    """runner/<name>.py loaded by path (workflow, yamledit, limits): the UI imports no runner code
    that needs a newer Python, and these files need none."""
    with _modules_lock:
        found = _modules.get(name)
        if found is not None and found[0] == str(RUNNER):
            return found[1]
        spec = importlib.util.spec_from_file_location(f"mh_{name}", RUNNER / f"{name}.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[f"mh_{name}"] = module  # dataclasses and NamedTuple look their module up here
        spec.loader.exec_module(module)
        _modules[name] = (str(RUNNER), module)
        return module


def codex_models():
    """The model entries of this machine's Codex (CODEX_HOME or ~/.codex, models_cache.json); []
    when there is no such file or it cannot be read."""
    cache = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "models_cache.json"
    try:
        models = json.loads(cache.read_text(encoding="utf-8"))["models"]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    if not isinstance(models, list):
        return []
    return [entry for entry in models if isinstance(entry, dict)]


def model_suggestions():
    """The names the model dropdown offers (any name the CLI accepts works, through "Other"): the
    Codex models this machine lists (its models_cache.json), and the Claude models."""
    listed = [
        entry["slug"]
        for entry in codex_models()
        if entry.get("visibility") == "list" and isinstance(entry.get("slug"), str)
    ]
    return {"codex": listed or list(CODEX_MODELS), "claude": list(CLAUDE_MODELS)}


def model_efforts():
    """{model: [effort, ...]}: the efforts each Codex model of this machine supports, as its
    models_cache.json lists them (supported_reasoning_levels), limited to the ones the pages offer
    (low to max: never ultra). A model without such a list is left out. Never raises."""
    found = {}
    for entry in codex_models():
        levels = entry.get("supported_reasoning_levels")
        if not isinstance(entry.get("slug"), str) or not isinstance(levels, list):
            continue
        named = [level.get("effort") for level in levels if isinstance(level, dict)]
        efforts = [effort for effort in EFFORTS_BY_BACKEND["codex"] if effort in named]
        if efforts:
            found[entry["slug"]] = efforts
    return found


# ------------------------------------------------------------------ reading a workflow file
def read_text(path):
    """(text, error) of a file the way run.py reads it, UTF-8. A file that is not UTF-8 is still
    returned, with the unreadable bytes replaced, together with what is wrong, so that it can be
    opened and repaired here (saving from here writes UTF-8). Never raises."""
    try:
        data = Path(path).read_bytes()
    except (OSError, ValueError) as error:  # ValueError: a NUL character in the path.
        return "", f"The file could not be opened: {error}"
    try:
        return data.decode("utf-8"), ""
    except UnicodeDecodeError as error:
        if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
            return data.decode("utf-16", errors="replace"), (
                "The file is saved as UTF-16. run.py reads these files as UTF-8 and rejects this "
                "one; saving it from here writes UTF-8."
            )
        line = data.count(b"\n", 0, error.start) + 1
        return data.decode("utf-8", errors="replace"), (
            f"The file is not UTF-8 text: line {line} holds the byte 0x{data[error.start]:02x}, "
            "shown here as �. run.py reads these files as UTF-8 and rejects this one; "
            "saving it from here writes UTF-8."
        )


def sha256(text):
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()


def read_config(path):
    """A workflow file as the page needs it:

        {path, text, sha256, error, outline, workflow, modified}

    `outline` is workflow.outline(): every value with its line and the comment above it, every
    text with its figures, the flows with their nodes and arrows, and the warnings of reading and
    checking the file. `error` is {line, column, message} when the file cannot be read as YAML (a
    file that is not UTF-8 is described the same way, without a position); then the outline is
    empty. `workflow` is the loaded runner/workflow.py object (folders, models, flows, steps,
    texts), None when the file cannot be read. Never raises."""
    path = Path(path)
    text, trouble = read_text(path)
    module = runner_module("workflow")
    found = {
        "path": str(path),
        "text": text,
        "sha256": sha256(text),
        "error": None,
        "outline": module.outline(text, path) if not trouble else None,
        "workflow": None,
        "modified": None,
    }
    try:
        found["modified"] = path.stat().st_mtime
    except OSError:
        pass
    if trouble and not text:
        found["error"] = {"line": None, "column": None, "message": trouble}
        found["outline"] = module.outline("", path)
        return found
    outline = found["outline"] or module.outline(text, path)
    found["outline"] = outline
    if outline.get("error"):
        found["error"] = outline["error"]
    elif trouble:
        found["error"] = {"line": None, "column": None, "message": trouble}
    if not outline.get("error"):
        try:
            found["workflow"] = module.load(path, text)[0]
        except module.ParseError as error:
            found["error"] = {"line": error.line, "column": error.column, "message": error.message}
    return found


def folders_of(workflow):
    """{name: absolute path} of the folders the file names (resolved against the file's folder);
    a folder that is not set is left out."""
    return {name: str(folder) for name, folder in (workflow.folders if workflow else {}).items()}


def records_of(workflow, flow):
    """The records folder a flow names (its `records` formula, such as folders.run), absolute; ''
    when the file has no such flow or the formula cannot be worked out."""
    module = runner_module("workflow")
    spec = (workflow.flows if workflow else {}).get(flow)
    if not isinstance(spec, dict):
        return ""
    try:
        value = module.formula(spec.get("records"), dict(workflow.sections))
    except module.FormulaError:
        return ""
    if not isinstance(value, str) or not value:
        return ""
    return str((Path(workflow.path).parent / os.path.expanduser(value)).resolve())


REFERENCE_LIMIT = 4 * 1024 * 1024  # A scoring reference file larger than this is not read.


def scoring_reference(workflow, flow="search"):
    """The scoring reference of a flow: the JSON object in the file its variable
    `scoring_reference` names, or when the flow names none, the first other flow of the file that
    does (the shipped workflow keeps it in its calibrate flow: a search's rounds/index.json records
    every variable of the search flow, and the proposer reads it). The name is resolved against the
    workflow file's folder, as its folders are. With `file`, the name as the variable gives it
    (worked out, for a formula over the file's sections, as run.py works out a flow's variables),
    and `flow`, the flow that names it. The pages show its expected performance and cost next to
    each round's (the shipped one is datasets/matharena/reference.json; no step of a search reads
    it). None when no flow has such a variable, or the file is missing, too large or not a JSON
    object: the demo's copy of the shipped file, for one, names a file that is not there."""
    flows = getattr(workflow, "flows", None) if workflow is not None else None
    flows = flows if isinstance(flows, dict) else {}

    def names_one(name):
        variables = flows.get(name).get("variables") if isinstance(flows.get(name), dict) else None
        return isinstance(variables, dict) and "scoring_reference" in variables

    named = next((name for name in [flow, *flows] if names_one(name)), None)
    if named is None:
        return None
    value = runner_module("workflow").flow_variables(workflow, named).get("scoring_reference")
    if not isinstance(value, str) or not value.strip():
        return None
    path = Path(workflow.path).parent / os.path.expanduser(value)
    try:
        if path.stat().st_size > REFERENCE_LIMIT:
            return None
        found = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):  # ValueError: not UTF-8, not JSON, a NUL.
        return None
    return dict(found, file=value, flow=named) if isinstance(found, dict) else None


def pause_grace(workflow):
    """The seconds a pause may take: runner.retries.pause_grace_seconds (90 when the file does not say)."""
    retries = (workflow.runner if workflow else {}).get("retries")
    value = retries.get("pause_grace_seconds") if isinstance(retries, dict) else None
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 90.0


def flow_variables(workflow, flow, overrides=None):
    """The names a flow's formulas see at its start: the file's sections and the flow's
    variables (a variable that is a formula is worked out), `overrides` laid over them."""
    module = runner_module("workflow")
    names = dict(workflow.sections)
    names.update(module.flow_variables(workflow, flow))
    names.update(overrides or {})
    return names


def step_values(workflow, step, names):
    """{placeholder: value} of an ask step's `values`, worked out with `names`; a value that
    cannot be worked out here (it reads what an earlier step made) is left out."""
    module = runner_module("workflow")
    found = {}
    for key, text in (step.get("values") or {}).items():
        try:
            found[key] = module.formula(text, names)
        except module.FormulaError:
            continue
    return found


def render_text(workflow, name, values, flow=None, template=None):
    """A text of the file with its placeholders filled in, by the runner's own function: the
    step that sends it supplies the values the caller does not give (the research prompt's
    papers_dir and date), worked out with the flow's variables and `values` laid over them.
    `template` is an unsaved draft of the text, rendered instead of the saved one."""
    module = runner_module("workflow")
    if name not in workflow.texts and template is None:
        raise KeyError(name)
    source = template if template is not None else workflow.texts[name]
    given = dict(values or {})
    for step_name, step in workflow.steps.items():
        if step.get("kind") != "ask" or f"texts.{name}" not in (
            str(step.get("prompt")),
            str(step.get("continue_prompt")),
        ):
            continue
        flow_name = flow or next(
            (key for key, spec in workflow.flows.items() if step_name in module_steps(spec)), None
        )
        if flow_name is not None:
            try:
                names = flow_variables(workflow, flow_name, given)
            except module.FormulaError:
                names = dict(workflow.sections, **given)
            filled = step_values(workflow, step, names)
            filled.update(given)
            given = filled
        break
    return module.render(source, given)


def module_steps(flow):
    """Every step name the nodes of a flow run."""
    nodes = flow.get("nodes") if isinstance(flow, dict) else None
    found = []
    for node in (nodes or {}).values():
        if isinstance(node, dict):
            found += [name for name in node.get("steps") or [] if isinstance(name, str)]
    return found


# ------------------------------------------------------------------ editing a workflow file
class EditError(Exception):
    """An edit that cannot be made; the message is for the person who asked."""


def prompt_files(workflow, changes):
    """{text name: (path, text)} of the changes that edit a prompt file: a text the YAML gives as
    {file: <path>} is edited in that file, exactly as typed, never in the YAML."""
    found = {}
    for dotted, value in changes.items():
        name = dotted[len("texts.") :] if dotted.startswith("texts.") else ""
        if "." in name or name not in (workflow.text_files if workflow else {}):
            continue
        if not isinstance(value, str):
            raise EditError(f"{dotted} must be a text.")
        found[name] = (Path(workflow.text_files[name]), value)
    return found


def edit(path, text, changes, blocks):
    """What saving `changes` ({dotted path: value}) and `blocks` ({dotted path: YAML text of that
    block}) would write, nothing written:

        {text, files, diff, outline, warnings}

    `text` is the workflow file's new text: each change replaces exactly the span of its one value
    (yamledit.splice), each block the lines of its block, and every byte outside them stays. `files`
    lists the prompt files that change, [{name, path, old, new}]. `diff` is the unified diff of all of
    it. Raises EditError (with the reason) when the text is not YAML or an edit cannot be made
    exactly."""
    editor = runner_module("yamledit")
    module = runner_module("workflow")
    changes = changes if isinstance(changes, dict) else {}
    blocks = blocks if isinstance(blocks, dict) else {}
    try:
        workflow = module.load(path, text)[0]
    except module.ParseError as error:
        raise EditError(f"The file cannot be read as YAML: {error}") from None
    files = prompt_files(workflow, changes)
    in_files = {f"texts.{name}" for name in files}
    yaml_changes = {key: value for key, value in changes.items() if key not in in_files}
    try:
        new_text = editor.splice(text, yaml_changes) if yaml_changes else text
        for dotted, block in blocks.items():
            if not isinstance(block, str):
                raise EditError(f"The block {dotted} must be YAML text.")
            new_text = editor.replace_block(new_text, str(dotted), block)
    except editor.EditError as error:
        raise EditError(str(error)) from None
    outline = module.outline(new_text, path)
    listed, diff = [], diff_of(text, new_text, short_label(path))
    for name in files:
        file, new = files[name]
        old = read_text(file)[0] if file.is_file() else ""
        if new == old:
            continue
        listed.append({"name": name, "path": str(file), "old": old, "new": new})
        diff += diff_of(old, new, short_label(file))
    return {"text": new_text, "files": listed, "diff": diff, "outline": outline,
            "warnings": outline.get("warnings") or []}


def diff_of(old, new, label):
    """The unified diff of two texts as one text ('' when they are equal)."""
    if old == new:
        return ""
    lines = difflib.unified_diff(
        old.splitlines(keepends=True),
        new.splitlines(keepends=True),
        fromfile=f"a/{label}",
        tofile=f"b/{label}",
    )
    return "".join(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n" for line in lines)


def write_file(path, text):
    """Write a text as UTF-8, byte for byte (no newline translation), through a temporary file
    and a rename, so a reader never sees half of it. A file that is a link is written through it."""
    target = Path(os.path.realpath(str(path)))
    data = text.encode("utf-8")
    temporary = target.with_name(f".{target.name}.ui-tmp")
    try:
        temporary.write_bytes(data)
        try:
            os.chmod(temporary, target.stat().st_mode & 0o777)
        except OSError:
            pass
        os.replace(temporary, target)
    except OSError:
        try:
            temporary.unlink()
        except OSError:
            pass
        raise


def file_writable(path, roots):
    """Why a prompt file may not be written ('' when it may): it must lie inside the repository or
    inside one of `roots` (the folder of the workflow file and its parent's)."""
    try:
        real = Path(os.path.realpath(str(path)))
    except (OSError, ValueError):
        return "That is not a usable file path."
    for root in [ROOT, *roots]:
        try:
            real.relative_to(os.path.realpath(str(root)))
            return ""
        except ValueError:
            continue
    return (
        f"For safety the UI writes prompt files only inside this repository or next to the "
        f"workflow file that names them; {real} is elsewhere."
    )


# ------------------------------------------------------------------ names of workflow files
def short_label(path):
    """Repository-relative when inside it; otherwise the last three path components."""
    path = Path(path)
    try:
        return str(path.resolve().relative_to(ROOT.resolve()))
    except (OSError, ValueError, RuntimeError):
        parts = path.parts
        return str(path) if len(parts) <= 4 else ".../" + "/".join(parts[-3:])


def _spelling(path):
    """A path as text for comparing names: absolute, one Unicode form, letter case ignored."""
    return unicodedata.normalize("NFC", os.path.abspath(str(path))).casefold()


def same_file(path, known):
    """Whether `path` is the file `known`, decided by identity rather than by how it is spelled.

    When both exist the disk decides: another letter case on the usual macOS and Windows disks, a
    link, or another route to the same folder all reach one file. While one of them does not exist,
    a name that differs at most in letter case counts as the same, because on those disks writing
    it would write `known`. Never raises."""
    try:
        return os.path.samefile(str(path), str(known))
    except (OSError, ValueError):
        pass  # One of them does not exist (or is not a usable path).
    try:
        return _spelling(path) == _spelling(known)
    except (OSError, ValueError):
        return False


def _same_folder(path, known):
    """Strictly the same existing folder. Used where a match allows a write, so spelling is not enough."""
    try:
        return os.path.samefile(str(path), str(known))
    except (OSError, ValueError):
        return False


def is_template(path):
    """One of the shipped workflow files, under any spelling."""
    return any(same_file(path, WORKFLOWS / name) for name in TEMPLATES)


def shipped_note(path):
    """The sentence a shipped file carries as `read_only` ('' for any other file)."""
    return SHIPPED.format(name=Path(path).name) if is_template(path) else ""


def list_configs(extra=()):
    """Workflow files the selector offers: workflows/*.yaml, demo runs, and recently opened paths."""
    found, seen = [], set()

    def add(path, kind):
        try:
            path = Path(path)
            key = str(path.resolve())
            if key in seen or not path.is_file():
                return
            modified = path.stat().st_mtime
        except (OSError, TypeError, ValueError, RuntimeError):
            return  # Gone since it was listed, or a damaged entry in the recent list.
        seen.add(key)
        found.append(
            {
                "path": key,
                "label": short_label(path),
                "kind": kind,
                "template": is_template(path),
                "modified": modified,
            }
        )

    if WORKFLOWS.is_dir():
        names = sorted(WORKFLOWS.glob("*.y*ml"), key=lambda p: (is_template(p), p.name))
        for path in names:
            add(path, "workflow")
    demo = DEMO_PARENT
    if demo.is_dir():
        for path in sorted(demo.glob("*/workflow.yaml"), reverse=True):
            add(path, "demo")
    for path in extra:
        add(path, "recent")
    return found


def writable_config(path, recent=()):
    """Why the UI may not write a workflow file at all ('' when it may; a shipped file is written
    only after a confirmation, see shipped_note)."""
    try:
        path = Path(path).resolve()
    except (OSError, TypeError, ValueError, RuntimeError):
        return "That is not a usable file path."
    if path.suffix.lower() not in (".yaml", ".yml"):
        return "Workflow files must end in .yaml or .yml."
    if not path.parent.is_dir():
        return f"Folder does not exist: {path.parent}"
    allowed = [WORKFLOWS]
    for entry in recent:
        try:
            allowed.append(Path(entry).resolve().parent)
        except (OSError, TypeError, ValueError, RuntimeError):
            continue  # A damaged entry in the recent list allows nothing.
    demo = DEMO_PARENT
    if not any(_same_folder(path.parent, folder) for folder in allowed) and not any(
        _same_folder(parent, demo) for parent in path.parents
    ):
        return (
            "For safety the UI only writes workflow files inside workflows/ or next to a workflow file "
            "you have already opened here."
        )
    return ""


def safe_name(name):
    """A file name for Save as: letters, digits, dot, dash, underscore, ending in .yaml or .yml."""
    name = str(name or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*\.ya?ml", name) or name.startswith("."):
        return ""
    return name


class Preferences:
    """The UI's own small state: access token, chosen interpreter, recent files."""

    def __init__(self, directory=None):
        self.directory = Path(directory if directory is not None else STATE_DIR)
        self.path = self.directory / "preferences.json"
        self.directory.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.directory, 0o700)
        except OSError:
            pass
        self.data = {}
        if self.path.is_file():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    self.data = loaded
            except (OSError, ValueError):
                self.data = {}
        if not isinstance(self.data.get("token"), str) or len(self.data["token"]) < 32:
            self.data["token"] = secrets.token_hex(24)
            self.save()

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        self.data[key] = value
        self.save()

    def save(self):
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(self.data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        try:
            os.chmod(temporary, 0o600)
        except OSError:
            pass
        temporary.replace(self.path)

    def remember_config(self, path):
        recent = [p for p in self.data.get("recent_configs", []) if p != str(path)]
        self.data["recent_configs"] = ([str(path)] + recent)[:12]
        self.data["last_config"] = str(path)
        self.save()


def stamp():
    return time.strftime("%Y-%m-%d_%H-%M-%S")
