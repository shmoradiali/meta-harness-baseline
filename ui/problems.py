"""The problem set of a workflow, for the Problems page: list it, and change a folder of problem
files and the reference answers next to it.

The UI server runs on Python 3.8 and cannot import run.py, so its rules are written out again
here: run.problem_files and run.load_problems for the problem set, storage.answer_files for the
answers. ui/tests compares this listing with run.py's own on the same folders. Every write stays
inside the folder it is about, never follows a link, and replaces a file in one step.
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import secrets
from pathlib import Path

from scan import problem_folder

SUFFIXES = (".md", ".txt", ".tex")
# What a new problem or answer file may end in; "" is a file without an extension.
EXTENSIONS = SUFFIXES + ("",)
STATEMENT_LIMIT = 1_000_000  # characters of one statement sent to the page
ROW_LIMIT = 4000  # problems listed from a CSV or JSONL file
TEXT_LIMIT = 400_000  # bytes of one answer file shown on the page
README_LIMIT = 64_000
EMPTY_FOLDER = (
    ": add one file per problem (.md, .txt, .tex or no extension; the file name without its "
    "extension is the id)"
)
NOT_TEXT = "a problem file must hold the statement as plain text (Markdown or LaTeX)"
_digests = {}  # (path, size, mtime_ns) -> sha256, so that unchanged files are not read again


def digest(path):
    info = os.stat(path)
    key = (str(path), info.st_size, info.st_mtime_ns)
    if key not in _digests:
        if len(_digests) > 5000:
            _digests.clear()
        with open(path, "rb") as stream:
            _digests[key] = hashlib.sha256(stream.read()).hexdigest()
    return _digests[key]


def _control(name):
    return any(ord(character) < 32 or ord(character) == 127 for character in name)


def problem_id(name):
    """run.problem_id: the problem id a file name in a problem folder stands for, or None. A name
    without any "." is a problem (the whole name is its id), and so is a .md, .txt or .tex file (its
    stem; the suffix in any case). Not: names starting with ".", "_" or "#", names ending in "~",
    names with a control character (macOS's "Icon\\r"), and READMEs (any case, any extension)."""
    if (
        name.startswith((".", "_", "#"))
        or name.endswith("~")
        or _control(name)
        or name.lower() == "readme"
        or name.lower().startswith("readme.")
    ):
        return None
    if "." not in name:
        return name
    path = Path(name)
    return path.stem if path.suffix.lower() in SUFFIXES else None


def skipped(path):
    """Why run.problem_files passes over this folder entry; '' for a problem file (or a link,
    which run.py refuses rather than skips)."""
    name = path.name
    if problem_id(name) is None:
        if name.startswith("."):
            return "hidden (the name starts with .)"
        if name.startswith("_"):
            return "parked (the name starts with _)"
        if name.startswith("#") or name.endswith("~"):
            return "an editor's backup or lock file (the name starts with # or ends with ~)"
        if _control(name):
            return "a system file (its name holds a control character)"
        if name.lower() == "readme" or name.lower().startswith("readme."):
            return "a README"
        if path.is_dir() and not path.is_symlink():
            return "a folder (subfolders are not read)"
        return "not a .md, .txt or .tex file, nor a file without an extension"
    if not path.is_symlink() and not path.is_file():
        return "a folder (subfolders are not read)"
    return ""


def check_id(identifier, suffix=".md"):
    """Why `identifier` cannot name a new problem file <identifier><suffix> ('' when it can).
    Stricter than run.py only where a name would be a trap: outer spaces, a name too long for a
    file."""
    if not isinstance(identifier, str) or not identifier:
        return "Enter an id: the file name without its extension."
    try:
        size = len((identifier + ".tex").encode("utf-8"))
    except UnicodeEncodeError:
        return "An id must be plain text."
    if identifier != identifier.strip():
        return "An id cannot start or end with a space."
    if "/" in identifier or "\\" in identifier:
        return "An id cannot contain / or \\: subfolders are not read."
    if identifier.startswith("."):
        return "An id cannot start with '.': run.py ignores hidden files."
    if identifier.startswith("_"):
        return (
            "An id cannot start with '_': run.py ignores those files (a leading _ parks a problem)."
        )
    if identifier.startswith("#") or identifier.endswith("~"):
        return "An id cannot start with # or end with ~: run.py takes those for editor backups."
    lower = identifier.lower()
    if lower == "readme" or lower.startswith("readme."):
        return "README files are not problems. Choose another id."
    if _control(identifier):
        return "An id cannot contain control characters."
    if size > 255:
        return "That id is too long for a file name."
    if not suffix and "." in identifier:
        return (
            "A file without an extension cannot have a '.' in its name: run.py would take the part "
            "after the last '.' for an extension and skip the file. Choose .md, .txt or .tex."
        )
    return ""


def first_line(text, limit=200):
    for line in text.splitlines():
        line = line.strip().lstrip("#").strip()
        if line:
            return line if len(line) <= limit else line[: limit - 1] + "…"
    return ""


def _statement(row, text):
    """Put a statement on a listing row, cut to STATEMENT_LIMIT characters."""
    row["first_line"] = first_line(text)
    row["truncated"] = len(text) > STATEMENT_LIMIT
    row["statement"] = text[:STATEMENT_LIMIT]


def read_statement(path):
    """run.read_problem: a problem file's text (UTF-8, a byte-order mark dropped), or ValueError in
    run.py's words."""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as error:
        raise ValueError(
            f"Problem file is not UTF-8 text: {path.name} (byte {error.start}); {NOT_TEXT}"
        ) from None
    if "\x00" in text:
        raise ValueError(
            f"Problem file is not text (it contains NUL bytes): {path.name}; {NOT_TEXT}"
        )
    return text


def read_folder(folder):
    """Every problem file of a folder, as run.problem_files and run.load_problems read it, but
    with every problem found rather than only the first: (rows, ignored, errors).

    rows: one per problem file in id order, with `error` set on those run.py refuses; ignored: the
    entries run.py passes over, with the reason; errors: run.py's own messages in the order run.py
    meets them (the folder listing, then reading each file, then each statement), so the first one
    is what `run.py check` would print.
    """
    folder = Path(folder)
    rows, ignored, errors, by_id, folded = [], [], [], {}, {}
    # run.problem_files: entries in name order; a link, a repeated id or an id that differs from
    # an earlier one only in case stops it.
    for path in sorted(folder.iterdir()):
        reason = skipped(path)
        if reason:
            ignored.append({"name": path.name, "reason": reason})
            continue
        identifier = problem_id(path.name)
        row = {"id": identifier, "file": path.name, "path": str(path), "error": "", "link": False}
        if path.is_symlink():
            row.update(link=True, error="a link: copy the file in instead of linking it")
            errors.append(f"Links are not supported in the problem folder: {path}")
        elif identifier in by_id:
            other = by_id[identifier]
            row["error"] = f"the same id as {other['file']}"
            if not other["error"]:
                other["error"] = f"the same id as {path.name}"
            errors.append(
                f"Two problem files have the id {identifier!r}: {other['file']} and {path.name}"
            )
        elif identifier.casefold() in folded:
            other = folded[identifier.casefold()]
            row["error"] = f"its id differs from {other['id']!r} only in case"
            if not other["error"]:
                other["error"] = f"its id differs from {identifier!r} only in case"
            errors.append(f"Problem IDs collide on a case-insensitive filesystem: {identifier}")
        else:
            by_id[identifier] = row
            folded[identifier.casefold()] = row
        rows.append(row)
    rows.sort(key=lambda row: (row["id"], row["file"]))
    # run.load_problems reads every file, in id order, before it looks at any statement.
    texts = {}
    for row in rows:
        path = Path(row["path"])
        try:
            info = path.lstat()
            row.update(size=info.st_size, modified=info.st_mtime)
        except OSError:
            row.update(size=None, modified=None)
        _statement(row, "")
        if row["link"]:
            continue
        try:
            text = read_statement(path)
        except ValueError as error:
            row["error"] = row["error"] or "not plain UTF-8 text"
            errors.append(str(error))
            continue
        except OSError as error:
            row["error"] = row["error"] or f"cannot be read ({error.strerror or error})"
            errors.append(str(error))
            continue
        row["sha256"] = hashlib.sha256(text.encode("utf-8")).hexdigest()
        _statement(row, text)
        texts[row["file"]] = text
    # Then each statement, in id order.
    seen = {}
    for row in rows:
        if row["file"] not in texts:
            continue
        text = texts[row["file"]]
        if not row["id"].strip():
            row["error"] = row["error"] or "the id is blank"
            errors.append(f"Missing or duplicate problem ID: {row['id']}")
        elif not text.strip():
            row["error"] = row["error"] or "the file is empty"
            errors.append(f"Empty problem statement: {row['id']} ({row['file']})")
        name = problem_folder(row["id"]).casefold()
        if name in seen and seen[name]["id"] != row["id"]:
            row["error"] = row["error"] or f"its id differs from {seen[name]['id']!r} only in case"
            errors.append(f"Problem IDs collide on a case-insensitive filesystem: {row['id']}")
        seen.setdefault(name, row)
    return rows, ignored, errors


def read_file(path, id_column, problem_column):
    """The rows of a CSV or JSONL problem set, as run.load_problems reads them: (rows, errors,
    how many rows were left out of the listing)."""
    path = Path(path)
    rows, errors, seen, folders = [], [], set(), set()
    try:
        with path.open(encoding="utf-8-sig", newline="") as stream:
            if path.suffix.lower() == ".csv":
                records = list(csv.DictReader(stream))
            else:
                records = []
                for line in stream:
                    if line.strip():
                        try:
                            records.append(json.loads(line))
                        except ValueError as error:
                            errors.append(str(error))
                            break
    except (OSError, ValueError, csv.Error) as error:
        return [], [str(error)], 0
    for record in records[:ROW_LIMIT]:
        if not isinstance(record, dict):
            errors.append("Each benchmark row must be an object")
            continue
        identifier, statement = record.get(id_column), record.get(problem_column)
        row = {"id": str(identifier), "file": path.name, "path": str(path), "error": ""}
        _statement(row, statement if isinstance(statement, str) else "")
        if (
            isinstance(identifier, bool)
            or not isinstance(identifier, (str, int))
            or not str(identifier).strip()
            or str(identifier) in seen
        ):
            row["error"] = "a missing or repeated id"
            errors.append(f"Missing or duplicate problem ID: {identifier}")
        elif not isinstance(statement, str) or not statement.strip():
            row["error"] = "an empty statement"
            errors.append(f"Empty problem statement: {identifier}")
        else:
            name = problem_folder(str(identifier)).casefold()
            if name in folders:
                row["error"] = "its id collides with another one when letter case is ignored"
                errors.append(f"Problem IDs collide on a case-insensitive filesystem: {identifier}")
            folders.add(name)
        seen.add(str(identifier))
        rows.append(row)
    return rows, errors, max(0, len(records) - ROW_LIMIT)


def answer_index(answers):
    """The answers folder read once: [(entry name, kind, [files relative to the folder])], in the
    order storage.answer_files goes through it."""
    answers = Path(answers) if answers else None
    if not answers or not answers.is_dir():
        return []
    entries = []
    try:
        listed = sorted(answers.iterdir())
    except OSError:
        return []
    for entry in listed:
        if entry.name.startswith("."):
            continue
        if entry.is_file():
            entries.append((entry.name, "file", [entry.name]))
        elif entry.is_dir():
            found = []
            for path in sorted(entry.rglob("*")):
                relative = path.relative_to(answers)
                if path.is_file() and not any(p.startswith(".") for p in relative.parts):
                    found.append(relative.as_posix())
            entries.append((entry.name, "folder", found))
    return entries


def _extension(name):
    """The extension of an answer file name as storage.answer_files sees it: a suffix of digits
    only (the ".5" of "1.5") is part of the name, not an extension."""
    suffix = Path(name).suffix
    return suffix if suffix and not suffix[1:].isdigit() else ""


def answers_for(index, identifier):
    """storage.answer_files(answers_dir, identifier) from an answer_index."""
    names = {identifier, problem_folder(identifier)}
    found = []
    for name, kind, files in index:
        if kind == "file":
            if name == identifier or (_extension(name) and Path(name).stem == identifier):
                found += files
        elif name in names:
            found += files
    return found


def answer_editable(identifier, name):
    """Whether the page may edit answers/<name> as the answer of problem `identifier`: <id>.md,
    <id>.txt, <id>.tex (the suffix in any case) or <id> without an extension, directly in the
    answers folder. Folders and other extensions are shown read-only."""
    if "/" in name or "\\" in name:
        return False
    if name == identifier:
        return True
    extension = _extension(name)
    return extension.lower() in SUFFIXES and name[: -len(extension)] == identifier


def answer_name(identifier, suffix):
    """Why answers/<identifier><suffix> cannot be a new answer file, '' when it can."""
    if suffix not in EXTENSIONS:
        return "An answer file ends in .md, .txt or .tex, or has no extension."
    if (
        not isinstance(identifier, str)
        or not identifier.strip()
        or identifier.startswith(".")
        or "/" in identifier
        or "\\" in identifier
        or _control(identifier)
    ):
        return (
            f"The id {identifier!r} cannot be a file name. Put its answer in the answers folder by "
            "hand, in a folder named as storage.problem_folder names it."
        )
    if not suffix and _extension(identifier):
        # answers/a.b would also count as an answer of problem "a".
        return (
            f"Without an extension, answers/{identifier} would also be read as the answer of "
            f"problem {Path(identifier).stem!r}. Choose .md, .txt or .tex."
        )
    return ""


def _changes(saved, current, what):
    if isinstance(saved, dict) and isinstance(current, dict):
        notes = []
        for name in sorted(set(saved) | set(current)):
            if name not in current:
                notes.append(f"{what} {name} was removed")
            elif name not in saved:
                notes.append(f"{what} {name} was added")
            elif saved[name] != current[name]:
                notes.append(f"{what} {name} was changed")
        return notes
    return [] if saved == current else [f"the {what} set itself changed"]


def run_check(run_dir, benchmark, rows, mode):
    """Whether the run in run_dir would still accept this problem set.

    None when there is no run there. Otherwise {path, run_id, problems_path, changes}: changes
    lists in plain words what differs from the problem set the run started with (its hashes are
    part of the run's identity, so any difference makes run.py refuse --resume). The reference
    answers are not part of it: they may change between rounds."""
    if not run_dir:
        return None
    try:
        with open(os.path.join(run_dir, "run.json"), encoding="utf-8") as stream:
            saved = json.load(stream)
    except (OSError, ValueError):
        return None
    if not isinstance(saved, dict):
        return None
    identity = saved.get("identity") if isinstance(saved.get("identity"), dict) else {}
    config = identity.get("config") if isinstance(identity.get("config"), dict) else {}
    used = (config.get("benchmark") or {}).get("path") if isinstance(config, dict) else None
    changes = []
    if isinstance(used, str) and used and used != benchmark:
        changes.append(f"the run used the problem set {used}")
    current = None
    try:
        if mode == "folder":
            current = {row["file"]: digest(row["path"]) for row in rows if not row.get("link")}
        elif mode == "file":
            current = digest(benchmark)
    except OSError:
        current = None
    if "benchmark_sha256" in identity:
        changes += _changes(identity.get("benchmark_sha256"), current, "problem")
    return {
        "path": str(run_dir),
        "run_id": saved.get("id"),
        "problems_path": used if isinstance(used, str) else "",
        "changes": changes[:40],
        "more_changes": max(0, len(changes) - 40),
    }


def readme(folder):
    """The folder's README, which tells how problems are added there."""
    for name in ("README.md", "README.txt", "readme.md"):
        path = Path(folder) / name
        try:
            if path.is_file() and not path.is_symlink():
                with path.open("rb") as stream:
                    data = stream.read(README_LIMIT)
                return {"name": name, "text": data.decode("utf-8", "replace")}
        except OSError:
            continue
    return None


def listing(path, *, answers="", id_column="id", problem_column="problem_statement", batch=0):
    """The problem set at `path` (a folder, or a CSV or JSONL file) for the Problems page.

    mode is folder, file, missing or unset; error is the first refusal in run.py's words ('' when
    run.py would load the set). Each problem lists its answer files, relative to `answers`.
    """
    result = {
        "path": str(path or ""),
        "mode": "unset",
        "problems": [],
        "ignored": [],
        "errors": [],
        "error": "",
        "readme": None,
        "answers_dir": str(answers or ""),
        "answers_exists": bool(answers) and os.path.isdir(answers),
    }
    if not path:
        result["error"] = "Set benchmark.path in your workflow YAML before running"
        return result
    target = Path(path)
    if target.is_dir():
        result["mode"] = "folder"
        try:
            rows, ignored, errors = read_folder(target)
        except OSError as error:
            rows, ignored, errors = [], [], [f"Cannot read {target}: {error.strerror or error}"]
        result.update(ignored=ignored, readme=readme(target))
    elif not target.exists():
        result["mode"] = "missing"
        result["error"] = f"Problem set not found: {target}"
        return result
    elif target.suffix.lower() in (".csv", ".jsonl"):
        result["mode"] = "file"
        rows, errors, result["left_out"] = read_file(target, id_column, problem_column)
    else:
        result["mode"] = "missing"
        result["error"] = "benchmark.path must be a folder of problem files, or a CSV or JSONL file"
        return result
    index = answer_index(answers)
    for row in rows:
        row["answers"] = answers_for(index, row["id"])
        # The answer file the page edits (and a rename moves): the first one it may edit, or None.
        row["answer_file"] = next(
            (name for name in row["answers"] if answer_editable(row["id"], name)), None
        )
    valid = [row for row in rows if not row["error"]]
    if not rows and not errors:
        folder = result["mode"] == "folder"
        errors.append(f"No problems found in {target}" + (EMPTY_FOLDER if folder else ""))
    if isinstance(batch, int) and not isinstance(batch, bool) and batch > len(valid) and valid:
        errors.append("benchmark.batch_size exceeds the number of benchmark problems")
    result.update(problems=rows, errors=errors, error=errors[0] if errors else "")
    return result


# ---------------------------------------------------------------------------- changes
class Refused(Exception):
    """A change the page asked for that is not made; the message says why, for the user."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def entry(folder, name):
    """The path of `name` directly inside `folder`, refusing anything that could lead elsewhere."""
    if not isinstance(name, str) or not name or name in (".", "..") or "\x00" in name:
        raise Refused("That is not a file name.")
    if "/" in name or "\\" in name or (os.name == "nt" and ":" in name):
        raise Refused("Only files directly inside the folder can be changed here.")
    return os.path.join(folder, name)


def write_text(folder, name, data, *, replace):
    """Write `data` (bytes) to folder/name in one step: a new file, or (with `replace`) over an
    existing regular file. The temporary file starts with '.', so run.py never reads it."""
    target = entry(folder, name)
    if os.path.islink(target):
        raise Refused(f"{name} is a link. The UI does not write through links.")
    if os.path.lexists(target):
        if not replace:
            raise Refused(f"{name} already exists.", 409)
        if not os.path.isfile(target):
            raise Refused(f"{name} is not a regular file.")
    elif replace:
        raise Refused(f"{name} is no longer there. Refresh the page.", 409)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    flags |= getattr(os, "O_BINARY", 0)
    # A new file is created where it belongs, failing if anything appeared there meanwhile; an
    # existing one is replaced by a finished copy, so a reader never sees half of it.
    # A short name of its own: one built from `name` could pass the file system's name length limit.
    written = os.path.join(folder, f".ui-{secrets.token_hex(8)}.tmp") if replace else target
    try:
        descriptor = os.open(written, flags, 0o644)
    except FileExistsError:
        raise Refused(f"{name} already exists.", 409) from None
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
        if replace:
            os.replace(written, target)
    except BaseException:
        if os.path.lexists(written):
            os.unlink(written)
        raise


def rename(folder, old, new):
    """Rename folder/old to folder/new; a change of letter case only is allowed."""
    source, target = entry(folder, old), entry(folder, new)
    if not os.path.lexists(source):
        raise Refused(f"{old} is no longer there. Refresh the page.", 409)
    if os.path.islink(source) or not os.path.isfile(source):
        raise Refused(f"{old} is not a regular file, so it is not renamed here.")
    if os.path.lexists(target):
        # Only the same file under another letter case, on a disk that ignores case. (Two names of
        # one file, hard links, are not that: rename would quietly leave both in place.)
        try:
            same = os.path.samefile(source, target)
        except OSError:
            same = False
        if not same or old == new or old.casefold() != new.casefold():
            raise Refused(f"{new} already exists.", 409)
        os.rename(source, target)
        return
    # A link under the new name fails if that name appeared meanwhile, where rename would replace it.
    try:
        os.link(source, target, follow_symlinks=False)
    except FileExistsError:
        raise Refused(f"{new} already exists.", 409) from None
    except (OSError, NotImplementedError):
        os.rename(source, target)  # A file system without hard links.
        return
    os.unlink(source)


def remove(folder, name):
    """Delete folder/name: a regular file, or a link (the link itself, never what it points to)."""
    target = entry(folder, name)
    if not os.path.lexists(target):
        raise Refused(f"{name} is no longer there. Refresh the page.", 409)
    if not os.path.islink(target) and not os.path.isfile(target):
        raise Refused(f"{name} is not a file.")
    os.unlink(target)


def text_of(path, limit=TEXT_LIMIT):
    """(text, size, binary) of a file for display: at most `limit` bytes, decoded with replacement."""
    size = os.path.getsize(path)
    with open(path, "rb") as stream:
        data = stream.read(limit)
    if b"\x00" in data[:8192]:
        return "", size, True
    return data.decode("utf-8", "replace"), size, False
