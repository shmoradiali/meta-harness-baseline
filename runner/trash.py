"""Move a folder's contents to the macOS Trash (the step kind `trash`, SPEC_v2 8.2).

Nothing is ever deleted. The entries of the folder (but the names in `keep`) are first renamed,
one by one, into ONE new folder next to it, "<name> removed <YYYY-MM-DD HH.MM.SS>" (the same disk,
so each rename is atomic), and that folder then goes to the Trash with /usr/bin/trash, from where
Finder's Put Back restores it. If the Trash refuses it, the folder stays next to the original one
and the result says why: the caller warns and goes on, because the original folder is empty either
way.

With `to` (steps.py: the trash step's `to` key) the contents go to an archive folder instead, see
archive_contents.

The environment variable MH_TRASH_DIR (the tests, the offline demo) names a folder that stands in
for the Trash: the staged folder is renamed into it.
"""

import json
import os
import subprocess
from datetime import datetime
from pathlib import Path

ARCHIVED = "archived.json"  # in each archived folder: where it came from, when, and the names
TRASH = "/usr/bin/trash"  # macOS 15 and later: moves files to the user's Trash


def now():
    """The local time with its offset, as every record of the runner writes it."""
    return datetime.now().astimezone().isoformat(timespec="seconds")


def write_record(path, value):
    """The JSON record, written atomically (a temporary file, then a rename)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def free_name(folder, name):
    """`name` in `folder`, or "name 2", "name 3", ... when it is taken."""
    candidate, number = name, 1
    while os.path.lexists(folder / candidate):
        number += 1
        candidate = f"{name} {number}"
    return candidate


def archive_contents(folder, keep, to, record):
    """Move the contents of `folder` (but the names in `keep`) into a new folder "<to>/<YYYY-MM-DD
    HH.MM.SS>", never deleting them, so that the web UI's Library page can bring them back.

    The new folder gets archived.json {"from", "at", "names"}. `record` (the step's staged.json) is
    written before the first rename, so a Continue after a crash goes on with the same folder.
    Returns the same dict as move_to_trash: {"moved": [names], "trash_name": the new folder's name
    or None, "in_trash": True, "error": None} ("in_trash" stays True: the archive is where it goes)."""
    folder, record, to = Path(folder), Path(record), Path(to)
    if record.is_file():
        saved = json.loads(record.read_text(encoding="utf-8"))
        staged, moved = Path(saved["staged"]), list(saved.get("moved") or [])
    else:
        staged, moved = None, []
    entries = []
    if folder.is_dir():
        entries = sorted(path for path in folder.iterdir() if path.name not in keep)
    if staged is None:
        if not entries:
            return {"moved": [], "trash_name": None, "in_trash": True, "error": None}
        stamp = datetime.now().strftime("%Y-%m-%d %H.%M.%S")
        staged = to / free_name(to, stamp)
        write_record(record, {"folder": str(folder), "staged": str(staged), "at": now(), "moved": []})
    if entries:
        staged.mkdir(parents=True, exist_ok=True)
        for path in entries:
            path.rename(staged / path.name)
            moved.append(path.name)
        write_record(record, {"folder": str(folder), "staged": str(staged), "at": now(), "moved": moved})
    if staged.is_dir():
        write_record(staged / ARCHIVED, {"from": str(folder), "at": now(), "names": moved})
    return {"moved": moved, "trash_name": staged.name, "in_trash": True, "error": None}


def move_to_trash(folder, keep, record):
    """Move the contents of `folder` (but the names in `keep`) to the Trash, never deleting them.

    record: the JSON file (the step's staged.json) that says where the entries were staged. It is
    written before the first rename, so a Continue after a crash goes on with the same folder.
    Returns {"moved": [names], "trash_name": the staged folder's name or None, "in_trash": bool,
    "error": None or why the staged folder could not go to the Trash}."""
    folder, record = Path(folder), Path(record)
    if record.is_file():
        # A Continue after a crash: go on with the folder that was staged then.
        staged_record = json.loads(record.read_text(encoding="utf-8"))
        staged = Path(staged_record["staged"])
        moved = list(staged_record.get("moved") or [])
    else:
        staged, moved = None, []
    entries = []
    if folder.is_dir():
        entries = sorted(path for path in folder.iterdir() if path.name not in keep)
    if staged is None:
        if not entries:
            return {"moved": [], "trash_name": None, "in_trash": True, "error": None}
        stamp = datetime.now().strftime("%Y-%m-%d %H.%M.%S")
        staged = folder.parent / free_name(folder.parent, f"{folder.name} removed {stamp}")
        write_record(record, {"folder": str(folder), "staged": str(staged), "at": now(), "moved": []})
    # Stage: one rename per entry into the staged folder (it may exist already after a crash).
    if entries:
        staged.mkdir(parents=True, exist_ok=True)
        for path in entries:
            path.rename(staged / path.name)
            moved.append(path.name)
        write_record(
            record, {"folder": str(folder), "staged": str(staged), "at": now(), "moved": moved}
        )
    if not os.path.lexists(staged):
        # Moved away before a crash (or by hand): nothing is left to move.
        return {"moved": moved, "trash_name": staged.name, "in_trash": True, "error": None}
    # The Trash, or its stand-in.
    error = None
    stand_in = os.environ.get("MH_TRASH_DIR")
    try:
        if stand_in:
            trash_folder = Path(stand_in)
            staged.rename(trash_folder / free_name(trash_folder, staged.name))
        elif not Path(TRASH).exists():
            error = f"{TRASH} is missing (macOS 15 or later has it)"
        else:
            # -s: an exit status that says when the move failed (without it, trash exits 0 anyway).
            done = subprocess.run(
                [TRASH, "-s", str(staged)], capture_output=True, text=True, check=False
            )
            if done.returncode:
                error = f"{TRASH} exited {done.returncode}: {done.stderr.strip()}"
    except OSError as problem:
        error = str(problem)
    # Check: the staged folder must be gone.
    if os.path.lexists(staged):
        return {
            "moved": moved,
            "trash_name": staged.name,
            "in_trash": False,
            "error": error or "it is still there after the move",
        }
    return {"moved": moved, "trash_name": staged.name, "in_trash": True, "error": None}
