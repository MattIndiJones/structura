"""Keep React and Vue controllers isolated while sharing a single Tk window."""

from contextlib import contextmanager, redirect_stdout
import json
import os
from pathlib import Path
import subprocess
import sys


class ReactWorker:
    def __init__(self, entry):
        self.entry = entry
        self.process = None

    def run(self, action, organization, report):
        if self.process is None or self.process.poll() is not None:
            python = Path(sys.executable).with_name("python.exe")
            self.process = subprocess.Popen(
                [str(python), "-B", str(self.entry), "--react-worker"],
                cwd=self.entry.parents[1], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, encoding="utf-8", text=True,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        try:
            self.process.stdin.write(json.dumps([action, organization]) + "\n")
            self.process.stdin.flush()
            for line in self.process.stdout:
                kind, payload = json.loads(line)
                if kind == "progress":
                    report(payload)
                elif kind == "error":
                    raise RuntimeError(payload)
                else:
                    return payload
        except (OSError, ValueError):
            self.close()
            raise RuntimeError("Le processus de lancement React a perdu sa connexion.") from None
        self.close()
        raise RuntimeError("Le processus de lancement React s’est arrêté avant de répondre.")

    def close(self):
        process, self.process = self.process, None
        if process is not None:
            try:
                process.stdin.close()
            except OSError:
                pass
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.terminate()
                process.wait()
            finally:
                process.stdout.close()


class VersionSessions:
    def __init__(self, entry, react_entry):
        self.react_entry = react_entry
        self.react = ReactWorker(entry) if react_entry else None
        self.vue = None
        self.started = set()

    def operate(self, version, action, organization, report):
        if action == "close":
            # React's Windows job belongs to its worker. Stop it gracefully
            # before ending the worker, even when Vue is left running.
            if "react" in self.started:
                self.operate("react", "stop", None, report)
            if version == "vue" and "vue" in self.started:
                self.operate("vue", "stop", None, report)
            if self.react is not None:
                self.react.close()
            return None

        if version == "react":
            result = self.react.run(action, organization, report)
            if action == "stop" or (action == "update" and "react" not in self.started):
                # The next launch may use a different backend package; its
                # imports must start from a clean interpreter.
                self.react.close()
        else:
            if self.vue is None:
                from app.hybrid.launcher import Launcher

                self.vue = Launcher(parallel_admin_start=True)
            self.vue.progress = report
            if action == "status":
                result = self.vue.status()
            elif action == "stop":
                result = self.vue.stop()
            else:
                result = self.vue.launch(action, organization)

        if action == "stop":
            self.started.discard(version)
        elif action not in {"status", "update"}:
            self.started.add(version)
        return result


@contextmanager
def shared_window(react_entry):
    """Keep the Windows window marker compatible with the earlier React menu."""
    if react_entry is None or os.name != "nt":
        yield lambda root: None
        return
    sys.path.insert(0, str(react_entry.parent))
    from launch_versions import STATE, ReactMenuAlreadyOpen, react_menu_lock
    from react_window import focus_existing_launcher, mark_launcher_window

    try:
        with react_menu_lock(STATE):
            yield lambda root: mark_launcher_window(root, STATE)
    except ReactMenuAlreadyOpen:
        if focus_existing_launcher(STATE):
            yield None
        else:
            raise RuntimeError("Structura est déjà en cours d’ouverture.") from None


def run_react_worker(react_entry):
    """Use the verified React package as the only import root for its backend."""
    sys.path.insert(0, str(react_entry.parent))
    from launch_versions import (
        STATE, UPDATE_PENDING, ReactSession, ReactUpdateRequired, prepared_application,
        react_controller, update_react,
    )
    from react_chrome import open_chrome_tab
    from react_windows_job import attach_launcher_job

    protocol = sys.stdout

    def send(kind, payload):
        print(json.dumps([kind, payload]), file=protocol, flush=True)

    def report(message):
        send("progress", message)

    session = None
    with redirect_stdout(sys.stderr):
        for line in sys.stdin:
            try:
                action, organization = json.loads(line)
                attach_launcher_job()
                if action == "update":
                    # The cache update is independent of the version in use.
                    update_react(STATE, progress=report)
                    result = None
                else:
                    fresh = session is None
                    if fresh:
                        controller, pending = react_controller(STATE, progress=report)
                        version = (STATE / "application.txt").read_text(encoding="utf-8").strip()

                        def verify_application():
                            if prepared_application(STATE).name != version:
                                raise ReactUpdateRequired(UPDATE_PENDING)

                        session = ReactSession(controller, open_chrome_tab, pending)
                        session.progress = report
                    if action == "status":
                        result = session.status()
                    elif action == "stop":
                        result = session.stop()
                    else:
                        # react_controller already verified the full package
                        # in this operation. Recheck on later launches.
                        if not fresh:
                            verify_application()
                        result = session.launch(action, organization)
                send("done", result)
            except Exception as exc:
                send("error", str(exc))
