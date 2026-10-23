#!/usr/bin/env python3
"""Launch the meta-harness web UI.

    python ui/web_ui.py                  start the UI and open it in your browser
    python ui/web_ui.py --no-browser     only print the address
    python ui/web_ui.py --port 9000      use a specific local port
    python ui/web_ui.py --config workflows/workflow.local.yaml
    python ui/web_ui.py --stop-jobs-on-exit   ask running jobs to stop when the UI exits

The UI is a window onto the project and a remote control for it, never a part of it. A search
or a research started from it is a process of its own (runner/run.py), which keeps running when the UI exits
(Ctrl-C, its terminal closed, killed, crashed). Start the UI again on the same state folder and the
jobs are shown again, with their output, and Pause still works. What the pages show is read from
the project's own files and from the process list, so a search started in a terminal looks the
same. The UI's state folder only holds what it needs to find its jobs again.

The UI itself runs on Python 3.8+ with PyYAML. runner/run.py needs Python 3.11+; the UI finds a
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
import socket
import sys
import threading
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

    Two UIs on one state folder would both adopt the same running searches and both act on them
    (a stop, the record of how they ended). Returns the open lock file (keep it), False when another UI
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


def over_ssh(url):
    """Lines on opening the UI from the computer an SSH session comes from (SSH_CONNECTION): the UI
    listens on this computer only, so that browser needs a port forward, at any local port."""
    if not os.environ.get("SSH_CONNECTION"):
        return []
    port = url.partition("://")[2].partition("/")[0].rpartition(":")[2]
    return [
        "",
        "Over SSH, as here, open it on your own computer through a port forward: VS Code makes one when",
        f"you open the link above (or in its Ports view: Forward a Port, {port}); else run there",
        f"    ssh -N -L {port}:127.0.0.1:{port} {socket.gethostname()}",
        f"and open http://localhost:{port}/#{url.partition('#')[2]} (any local port works).",
    ]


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
        "first one is following, and both would act on them. If you really want a second, separate",
        "UI, give it a state folder of its own:",
        "",
        "    MH_UI_STATE=/another/folder python ui/web_ui.py",
        *over_ssh(url),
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
    on_exit = parser.add_mutually_exclusive_group()
    on_exit.add_argument(
        "--stop-jobs-on-exit",
        action="store_true",
        help="ask the running jobs to stop when the UI exits: a search is asked once to pause "
        "and saves by itself, the UI neither waits for it nor kills it; other jobs are killed "
        "(default: nothing is done to them; they keep running in the background, and the UI "
        "shows them again when it is started again)",
    )
    on_exit.add_argument(
        "--keep-jobs",
        action="store_true",
        help="accepted for old scripts and ignored: keeping jobs running is now the default",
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
        "It listens on this computer only. Press Ctrl-C to close the UI.",
        "Jobs started from the UI are asked to stop when it exits (--stop-jobs-on-exit): "
        "a search is paused, which it does by itself."
        if args.stop_jobs_on_exit
        else "Jobs started from the UI run in the background and keep running when it exits.",
        *over_ssh(url),
    )
    # The first scan of a large run's records is slow on a network file system: start it now.
    threading.Thread(target=app.warm, name="warm-records", daemon=True).start()
    resumed = app.jobs.running()
    if resumed:
        titles = ", ".join(job["title"] for job in resumed)
        say(f"Re-attached to {len(resumed)} job(s) still running in the background: {titles}")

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
        ignore_quit_signals()  # Nothing may interrupt a stop that is under way, however we got here.
        server.server_close()
        finish(app.jobs, stop_jobs=args.stop_jobs_on_exit)
        forget(address_file)
    return 0


def titles(listed):
    return ", ".join(job["title"] for job in listed)


def finish(jobs, stop_jobs=False):
    """The UI's exit, as far as its jobs go. By default nothing is done to them: they keep running
    in the background (a Pause pressed just before is one signal, already sent: the run saves by
    itself). With `stop_jobs` they are asked to stop: a search is asked once to pause, which the
    UI does not wait for, and every other job is killed with what it started. Says what happened
    and returns the jobs that still run."""
    asked = jobs.shutdown(keep=not stop_jobs)
    alive = jobs.running()
    saving = [job for job in alive if job["status"] == "stopping" and job.get("interrupted_at")]
    other = [job for job in alive if job not in saving]
    if saving:
        say(
            f"{len(saving)} job(s) are pausing: {titles(saving)}. A search or a research saves "
            "everything by itself and exits; it does not need the UI for that.",
            "Start the UI again (python ui/web_ui.py) to see it paused, then Continue it.",
        )
    if not stop_jobs:
        if other:
            say(
                f"{len(other)} job(s) keep running in the background: {titles(other)}.",
                "Start the UI again (python ui/web_ui.py) to see them, follow their output or "
                "pause them.",
            )
        return alive
    ended = [job_id for job_id in asked if not any(job["id"] == job_id for job in alive)]
    if ended:
        say(f"Stopped {len(ended)} running job(s) and the model processes they had started.")
    if other:
        say(
            f"{len(other)} job(s) could not be stopped in time and may still be running: "
            f"{titles(other)}. Start the UI again to stop them.",
            error=True,
        )
    return alive


if __name__ == "__main__":
    raise SystemExit(main())
