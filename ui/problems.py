"""The problem set of a workflow, for the Problems page: list it, and change a folder of problem
files and the reference answers next to it.

The runner decides what a problem folder holds (workflow.problems_in, loaded by path: one file per
problem, and what it leaves out with a warning), so the listing asks it. This module adds what the
page shows besides: the entries it passes over and why, the answer files, and the changes (add,
save, rename, delete), each of which stays inside the folder it is about, never follows a link, and
replaces a file in one step.
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
from pathlib import Path
from urllib.parse import quote

import settings

SUFFIXES = (".md", ".txt", ".tex")
# What a new problem or answer file may end in; "" is a file without an extension.
EXTENSIONS = SUFFIXES + ("",)
STATEMENT_LIMIT = 1_000_000  # characters of one statement sent to the page
TEXT_LIMIT = 400_000  # bytes of one answer file shown on the page
README_LIMIT = 64_000
EMPTY_FOLDER = (
    ": add one file per problem (.md, .txt, .tex or no extension; the file name without its "
    "extension is the id)"
)


_digests = {}  # (path, size, mtime_ns) -> sha256, so that unchanged files are not read again


def digest(path):
    """The sha256 of a file's bytes (the page compares it with the one it read before saving)."""
    info = os.stat(path)
    key = (str(path), info.st_size, info.st_mtime_ns)
    if key not in _digests:
        if len(_digests) > 5000:
            _digests.clear()
        with open(path, "rb") as stream:
            _digests[key] = hashlib.sha256(stream.read()).hexdigest()
    return _digests[key]


def problem_folder(identifier):
    """The folder name the runner gives a problem's records (workflow.item_folder_name with the prefix
    problem_), which an answers folder may also use: URL quoting with - and _ kept, "." as %2E."""
    name = quote(identifier, safe="-_").replace(".", "%2E")
    if len(name) > 100:
        name = name[:60] + "-" + hashlib.sha256(identifier.encode()).hexdigest()[:32]
    return "problem_" + name


def _control(name):
    return any(ord(character) < 32 or ord(character) == 127 for character in name)


def problem_id(name):
    """workflow.problem_id: the problem id a file name in a problem folder stands for, or None. A name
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
    """Why the runner passes over this folder entry; '' for a problem file (or a link, which it
    leaves out with a warning rather than skips)."""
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
        # The code search keeps each instance's data beside its card: <id>.sp next to <id>.md.
        if path.suffix and any((path.parent / (path.stem + suffix)).is_file() for suffix in SUFFIXES):
            return f"a file of the problem {path.stem} (its data, beside its card)"
        return "not a .md, .txt or .tex file, nor a file without an extension"
    if not path.is_symlink() and not path.is_file():
        return "a folder (subfolders are not read)"
    return ""


def check_id(identifier, suffix=".md"):
    """Why `identifier` cannot name a new problem file <identifier><suffix> ('' when it can).
    Stricter than the runner only where a name would be a trap: outer spaces, a name too long for a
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
        return "An id cannot start with '.': the runner ignores hidden files."
    if identifier.startswith("_"):
        return (
            "An id cannot start with '_': the runner ignores those files (a leading _ parks a problem)."
        )
    if identifier.startswith("#") or identifier.endswith("~"):
        return "An id cannot start with # or end with ~: the runner takes those for editor backups."
    lower = identifier.lower()
    if lower == "readme" or lower.startswith("readme."):
        return "README files are not problems. Choose another id."
    if _control(identifier):
        return "An id cannot contain control characters."
    if size > 255:
        return "That id is too long for a file name."
    if not suffix and "." in identifier:
        return (
            "A file without an extension cannot have a '.' in its name: the runner would take the part "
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


def read_folder(folder):
    """Every entry of a problem folder: (rows, ignored, errors).

    rows: one per problem file, in id order, each with its statement and `error` set when the runner
    leaves the file out of an evaluation (workflow.problems_in says so with a warning: a link, text
    that is not UTF-8, an empty file, a repeated id); ignored: the entries that are no problem files,
    with the reason; errors: the runner's own words for each file it leaves out, so the first one is
    what `run.py check` would print."""
    folder = Path(folder)
    notes = []
    kept = {item["file"]: item for item in settings.runner_module("workflow").problems_in(folder, notes)}
    left_out = {note.where: note.text for note in notes}
    rows, ignored = [], []
    for path in sorted(folder.iterdir()):
        reason = skipped(path)
        if reason:
            ignored.append({"name": path.name, "reason": reason})
            continue
        row = {
            "id": problem_id(path.name),
            "file": path.name,
            "path": str(path),
            "error": left_out.get(str(path), ""),
            "link": path.is_symlink(),
        }
        try:
            info = path.lstat()
            row.update(size=info.st_size, modified=info.st_mtime)
        except OSError:
            row.update(size=None, modified=None)
        item = kept.get(str(path))
        _statement(row, item["text"] if item else "")
        row["sha256"] = item["sha256"] if item else None
        rows.append(row)
    rows.sort(key=lambda row: (row["id"], row["file"]))
    return rows, ignored, [note.text for note in notes]


def answer_index(answers):
    """The answers folder read once: [(entry name, kind, [files relative to the folder])], in the
    order the answers folder is read in."""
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
    """The extension of an answer file name as the answer lookup sees it: a suffix of digits
    only (the ".5" of "1.5") is part of the name, not an extension."""
    suffix = Path(name).suffix
    return suffix if suffix and not suffix[1:].isdigit() else ""


def answers_for(index, identifier):
    """The answer files of a problem id, from an answer_index (by id, extension or folder)."""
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
            "hand, in a folder named as the runner names a problem's records folder."
        )
    if not suffix and _extension(identifier):
        # answers/a.b would also count as an answer of problem "a".
        return (
            f"Without an extension, answers/{identifier} would also be read as the answer of "
            f"problem {Path(identifier).stem!r}. Choose .md, .txt or .tex."
        )
    return ""


def run_check(records, rows, folder=None):
    """How the problem folder differs from the problems the run in `records` evaluated last.

    None when there is no run there. Otherwise {path, round, changes, more_changes}: changes lists in
    plain words what was added, removed or changed since the newest round that kept its problems
    (rounds/NN/<step>/items.json). `folder` is the folder the rows were read from: a step may
    also take problems from other folders (workflow.v3.yaml's campaign tier), and only the items
    read from this one are compared (see _read_items). Nothing is refused because of it: the next
    evaluation takes the folder as it is and warns that it differs."""
    if not records or not os.path.isfile(os.path.join(records, "now.json")):
        return None
    last, items = 0, None
    try:
        names = sorted(name for name in os.listdir(os.path.join(records, "rounds")) if name.isdigit())
    except OSError:
        names = []
    for name in names:
        for step in sorted(os.listdir(os.path.join(records, "rounds", name))):
            kept = _read_items(os.path.join(records, "rounds", name, step, "items.json"), folder)
            if kept is not None and int(name) >= last:
                last, items = int(name), kept
    changes = []
    if items is not None:
        current = {row["id"]: row.get("sha256") for row in rows if not row["error"]}
        for identifier in sorted(set(items) | set(current)):
            if identifier not in current:
                changes.append(f"problem {identifier} was removed")
            elif identifier not in items:
                changes.append(f"problem {identifier} was added")
            elif items[identifier] != current[identifier]:
                changes.append(f"problem {identifier} was changed")
    return {
        "path": str(records),
        "round": last or None,
        "changes": changes[:40],
        "more_changes": max(0, len(changes) - 40),
    }


def _read_items(path, folder=None):
    """{problem id: sha256} of an evaluation's items.json, or None when the file is not one. An
    item made by repeat() (workflow.v3.yaml: several runs of one problem) counts as its problem
    (its base). With `folder`, only the items read from it count (v3 also runs the campaign tier's
    problems in the same step): those whose file is in it or, when none is (the run was made in
    another checkout, say), in a folder of the same name. A list that holds none is not one of
    the folder's: None. An item that names no file counts wherever it came from."""
    try:
        with open(path, encoding="utf-8") as stream:
            listed = json.load(stream)
    except (OSError, ValueError):
        return None
    if not isinstance(listed, list):
        return None
    listed = [item for item in listed if isinstance(item, dict) and "id" in item]
    if folder:
        home = os.path.realpath(folder)
        places = [_folder_of(item) for item in listed]
        if home not in places:
            name = os.path.basename(home)
            named = [place for place in places if place and os.path.basename(place) == name]
            home = named[0] if named else home
        if listed and home not in places and None not in places:
            return None
        listed = [item for item, place in zip(listed, places) if place in (home, None)]
    return {str(item.get("base", item["id"])): item.get("sha256") for item in listed}


def _folder_of(item):
    """The folder an item's problem file was read from (problems_in gives each item its `file`), or
    None when the item names none."""
    name = item.get("file")
    return os.path.realpath(os.path.dirname(name)) if isinstance(name, str) and name else None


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


def listing(path, *, answers=""):
    """The problem folder at `path` for the Problems page.

    mode is folder, missing or unset; error is the first warning in the runner's words ('' when every
    file counts). Each problem lists its answer files, relative to `answers`."""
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
        result["error"] = "Set folders.problems in your workflow YAML before running"
        return result
    target = Path(path)
    if not target.is_dir():
        result["mode"] = "missing"
        result["error"] = f"Problem folder not found: {target}"
        return result
    result["mode"] = "folder"
    try:
        rows, ignored, errors = read_folder(target)
    except OSError as error:
        rows, ignored, errors = [], [], [f"Cannot read {target}: {error.strerror or error}"]
    # A file beside a problem's file with the same id and another extension (the code search's
    # <id>.sp beside the card <id>.md) is that instance's input: it belongs to its row, not to the
    # entries that are no problem. inputs: [{name, size}].
    by_id = {row["id"]: row for row in rows}
    for row in rows:
        row["inputs"] = []
    kept = []
    for item in ignored:
        stem, dot, suffix = str(item.get("name", "")).rpartition(".")
        if dot and suffix.isalnum() and stem in by_id and (target / item["name"]).is_file():
            by_id[stem]["inputs"].append({"name": item["name"], "size": (target / item["name"]).stat().st_size})
        else:
            kept.append(item)
    result.update(ignored=kept, readme=readme(target))
    index = answer_index(answers)
    for row in rows:
        row["answers"] = answers_for(index, row["id"])
        # The answer file the page edits (and a rename moves): the first one it may edit, or None.
        row["answer_file"] = next(
            (name for name in row["answers"] if answer_editable(row["id"], name)), None
        )
    if not rows and not errors:
        errors.append(f"No problems found in {target}" + EMPTY_FOLDER)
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
    existing regular file. The temporary file starts with '.', so the runner never reads it."""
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
