#!/usr/bin/env python3
"""Launch the meta-harness web UI.

    python ui/web_ui.py                  start the UI and open it in your browser
    python ui/web_ui.py --no-browser     only print the address
    python ui/web_ui.py --port 9000      use a specific local port
    python ui/web_ui.py --config workflows/workflow.local.yaml

The UI itself runs on Python 3.8+ with PyYAML. run.py needs Python 3.11+; the UI finds a
suitable interpreter for it (or helps you create one) on its System page.

Only one UI runs per state folder (ui/.state unless MH_UI_STATE names another): started a
second time, this prints the address of the one that is running and exits.
"""

from __future__ import annotations

import argparse
import errno
import json
import os
import signal
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

DEFAULT_PORT = 8766
QUIT_SIGNALS = ("SIGINT", "SIGTERM", "SIGHUP")


def say(*lines, error=False):
    """Print status lines. A terminal that is gone (a closed window) must not stop the exit."""
    name = "stderr" if error else "stdout"
    try:
        print(*lines, sep="\n", file=getattr(sys, name), flush=True)
    except (OSError, ValueError):
        # Nobody is listening any more. Later lines, and the last flush when Python exits, go
        # nowhere.
        try:
            setattr(sys, name, open(os.devnull, "w"))  # noqa: SIM115 -- stays open until exit.
        except OSError:
            pass


def interrupt(signum, frame):
    """Leave serve_forever, once.

    The first action is to ignore every further quit signal: a second one would otherwise arrive
    in the middle of the shutdown and abandon the search half stopped. zsh sends SIGHUP twice
    within two milliseconds when its terminal window closes.
    """
    ignore_quit_signals()
    raise KeyboardInterrupt


def ignore_quit_signals():
    for name in QUIT_SIGNALS:
        if hasattr(signal, name):
            signal.signal(getattr(signal, name), signal.SIG_IGN)
    sys.unraisablehook = quiet_late_signals


def quiet_late_signals(unraisable):
    """Python reports a signal that was on its way when it became ignored: the very point here."""
    if "ignored due to race condition" not in str(unraisable.exc_value):
        sys.__unraisablehook__(unraisable)


def forget(path):
    try:
        path.unlink()
    except OSError:
        pass


def hold_lock(directory):
    """Take the one-UI-per-state-folder lock for as long as this process lives.

    Two UIs on one state folder would both adopt the same running searches, and the one that
    exits first would stop them. Returns the open lock file (keep it), False when another UI
    holds the lock, or None when this disk cannot lock files (the UI then starts without it).
    """
    handle = open(directory / "ui.lock", "a+")  # noqa: SIM115 -- held open on purpose.
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as error:
        handle.close()
        return False if error.errno in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK) else None
    return handle


def running_instance(directory):
    """(process id, address) of the UI that holds the lock, from the files it wrote."""
    for _ in range(25):  # It may be starting this very moment: its address appears once it listens.
        try:
            info = json.loads((directory / "ui.json").read_text(encoding="utf-8"))
            preferences = json.loads((directory / "preferences.json").read_text(encoding="utf-8"))
            return info["pid"], f"http://127.0.0.1:{int(info['port'])}/#t={preferences['token']}"
        except (OSError, ValueError, KeyError, TypeError):
            time.sleep(0.2)
    return None, None


def answers(url, timeout=2.0):
    """Whether the UI at a printed address (http://127.0.0.1:PORT/#t=TOKEN) still answers a request."""
    base, _, fragment = url.partition("#")
    token = fragment[2:] if fragment.startswith("t=") else ""
    request = urllib.request.Request(
        base.rstrip("/") + "/api/bootstrap", headers={"X-MH-Token": token}
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status == 200
    except (OSError, ValueError):
        return False


def already_running(directory, args):
    pid, url = running_instance(directory)
    if not url:
        say(
            f"Another UI process is using the state folder {directory},",
            "but its address could not be read. It may still be starting: try again in a moment.",
            error=True,
        )
        return 1
    if not answers(url):
        say(
            f"Process {pid} holds the state folder {directory}, but the UI at its address does not answer.",
            "It may be suspended (Ctrl-Z in its terminal: type fg there), hung, or still exiting. Bring it",
            f"back or end it (kill {pid}), then start again. For a separate UI, give it a state folder of",
            "its own:",
            "",
            "    MH_UI_STATE=/another/folder python ui/web_ui.py",
            error=True,
        )
        return 1
    say(
        f"The UI is already running (process {pid}) at",
        "",
        f"    {url}",
        "",
        "Use that address. A second UI on the same state folder would take over the searches the",
        "first one is running, and stop them when it exits. If you really want a second, separate",
        "UI, give it a state folder of its own:",
        "",
        "    MH_UI_STATE=/another/folder python ui/web_ui.py",
        error=True,
    )
    if args.config:
        say("--config was not applied: choose the workflow file on the page.", error=True)
    if not args.no_browser:
        try:
            webbrowser.open(url)
        except webbrowser.Error:
            pass
    return 1


def main(argv=None):
    if sys.version_info < (3, 8):  # noqa: UP036 -- a real guard: this file is run by old interpreters.
        print("The UI needs Python 3.8 or newer.", file=sys.stderr)
        return 1
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--port", type=int, help=f"local port (default {DEFAULT_PORT}, or the next free one)"
    )
    parser.add_argument("--no-browser", action="store_true", help="do not open a browser window")
    parser.add_argument("--config", type=Path, help="workflow YAML to select on start")
    parser.add_argument(
        "--keep-jobs",
        action="store_true",
        help="leave a running search alive when the UI exits (default: stop it; it can be resumed)",
    )
    args = parser.parse_args(argv)
    try:
        import yaml  # noqa: F401
    except ImportError:
        print(
            "The UI needs PyYAML in the Python that runs it:\n\n"
            f"    {sys.executable} -m pip install 'PyYAML>=6.0,<7'\n",
            file=sys.stderr,
        )
        return 1

    from server import App, Server
    from settings import STATE_DIR, Preferences

    state = Path(STATE_DIR)
    try:
        state.mkdir(parents=True, exist_ok=True)
        lock = hold_lock(state)  # Stays open until the process ends; the system releases it then.
    except OSError as error:
        say(f"Cannot use the UI's state folder {state}: {error}", error=True)
        return 1
    if lock is False:
        return already_running(state, args)
    address_file = state / "ui.json"
    forget(address_file)  # Left by a UI that was killed; ours is written once the server listens.

    preferences = Preferences()
    if args.config:
        config = args.config.expanduser().resolve()
        if not config.is_file():
            print(f"Workflow file not found: {config}", file=sys.stderr)
            return 1
        preferences.remember_config(str(config))
    app = App(preferences)
    if args.config:
        # Asked for by name: workflow.local.yaml does not replace it.
        app.explicit_config = str(config)

    server = None
    ports = [args.port] if args.port else range(DEFAULT_PORT, DEFAULT_PORT + 20)
    for port in ports:
        try:
            server = Server(("127.0.0.1", port), app, preferences.get("token"))
            break
        except OSError as error:
            if error.errno != errno.EADDRINUSE:
                raise
    if server is None:
        wanted = args.port or f"{DEFAULT_PORT}-{DEFAULT_PORT + 19}"
        print(
            f"Cannot start: local port {wanted} is already in use. Try --port with another number.",
            file=sys.stderr,
        )
        return 1
    try:
        address_file.write_text(
            json.dumps({"pid": os.getpid(), "port": server.server_port}) + "\n", encoding="utf-8"
        )
    except OSError:
        pass  # A second start then cannot print this address; it still refuses to run.

    # The token rides in the URL fragment, which browsers never send to a server or write to its logs;
    # the page hands it back as a request header.
    url = f"{server.origin}/#t={server.token}"
    say(
        f"Meta-harness UI is ready at {url}",
        "It listens on this computer only. Press Ctrl-C to stop.",
    )
    resumed = app.jobs.running()
    if resumed:
        titles = ", ".join(job["title"] for job in resumed)
        say(f"Re-attached to {len(resumed)} job(s) that were still running: {titles}")

    try:
        signal.signal(signal.SIGTERM, interrupt)
        # A signal that was ignored when the UI started stays ignored: SIGHUP under nohup (the
        # search is meant to outlive the terminal) and SIGINT for a UI started in the background.
        for name in ("SIGINT", "SIGHUP"):
            number = getattr(signal, name, None)
            if number is not None and signal.getsignal(number) is not signal.SIG_IGN:
                signal.signal(number, interrupt)
        if not args.no_browser:
            try:
                webbrowser.open(url)
            except webbrowser.Error:
                say("Could not open a browser; open the address above yourself.")
        server.serve_forever()
    except KeyboardInterrupt:
        say("", "Stopping the UI...")
    finally:
        ignore_quit_signals()  # Nothing may interrupt the stop of the jobs, however we got here.
        active = app.jobs.shutdown(keep=args.keep_jobs)
        server.server_close()
        forget(address_file)
        left = [
            job
            for job in (app.jobs.get(job_id) for job_id in active)
            if job and job["status"] in ("running", "stopping")
        ]
        if active and args.keep_jobs:
            say(
                f"Left {len(active)} job(s) running in the background. "
                "Start the UI again to watch or stop them."
            )
        elif len(active) > len(left):
            say(
                f"Stopped {len(active) - len(left)} running job(s) and the model processes they "
                "had started. A stopped search keeps its completed work: continue it with Resume."
            )
        if left and not args.keep_jobs:
            titles = ", ".join(job["title"] for job in left)
            say(
                f"{len(left)} job(s) could not be stopped in time and may still be running: "
                f"{titles}. Start the UI again to stop them.",
                error=True,
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
