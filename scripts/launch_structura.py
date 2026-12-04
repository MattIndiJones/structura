"""Open the shared Structura desktop window with the project's interpreter."""
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
STALE_ENVIRONMENT = ("Le menu Structura ne peut pas démarrer : {error}.\n\n"
                     "Le dossier .venv ne correspond plus aux dépendances du dépôt, "
                     "par exemple après un git pull. Depuis la racine de Structura :\n\n"
                     ".venv\\Scripts\\python.exe -m pip install --require-hashes -r requirements.lock.txt")


def show_error(message):
    import tkinter as tk
    from tkinter import messagebox
    root = tk.Tk()
    root.withdraw()
    messagebox.showerror("Structura — lancement impossible", message, parent=root)
    root.destroy()


def version_chooser():
    # Resolved from ROOT at call time, so a throwaway checkout has no sibling.
    return ROOT.with_name("structura-react") / "scripts" / "launch_versions.py"


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    entry = Path(__file__).resolve()
    sys.path.insert(0, str(entry.parent))
    from launcher_sessions import VersionSessions, run_react_worker, shared_window

    react_entry = version_chooser()
    react_entry = react_entry if react_entry.is_file() else None
    if args == ["--react-worker"]:
        if react_entry is None:
            raise RuntimeError("Le lanceur React est introuvable.")
        return run_react_worker(react_entry)

    project_python = ROOT / ".venv" / "Scripts" / "pythonw.exe"
    if not project_python.exists():
        project_python = ROOT / ".venv" / "Scripts" / "python.exe"
    if not project_python.exists():
        raise RuntimeError("Python du projet introuvable ; vérifiez le dossier .venv.")
    no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    if Path(sys.prefix).resolve() != (ROOT / ".venv").resolve():
        # Do not replace or close an IDE's Python kernel when launched there.
        subprocess.Popen([str(project_python), str(entry), *args],
                         creationflags=no_window)
        return
    sys.path.insert(0, str(ROOT / "backend"))
    try:
        from app.hybrid.launcher_window import main as open_menu
    except ImportError as exc:
        # Under pythonw a failed import shows nothing: say so, then fail as before.
        show_error(STALE_ENVIRONMENT.format(error=exc))
        raise
    try:
        with shared_window(react_entry) as mark_window:
            if mark_window is not None:
                selected = "react" if react_entry and "--vue" not in args else "vue"
                open_menu(VersionSessions(entry, react_entry), selected, mark_window,
                          update_on_open=selected == "react" and "--update-react-ui" in args)
    except (OSError, RuntimeError) as exc:
        show_error(str(exc))


if __name__ == "__main__":
    main()
