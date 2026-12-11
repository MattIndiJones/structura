"""Choose the password of the Structura Admin account, for published access.

On this PC the launcher opens Admin without a password. Through the
Cloudflare tunnel, only the password form exists: run this once per version
before publishing, from the repository root:

    .venv\\Scripts\\python.exe scripts\\set_admin_password.py vue
    .venv\\Scripts\\python.exe scripts\\set_admin_password.py react

The password is typed twice, masked, and never stored in clear. The open
sessions of the Admin account are closed; reopen Admin from the launcher.
"""
import argparse
import getpass
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

WORKSPACES = {
    "vue": ROOT / ".runtime" / "hybrid-saas" / "admin-workbench",
    "react": ROOT.parent / "structura-react" / ".runtime" / "launcher" / "data" / "admin-workbench",
}


def main():
    parser = argparse.ArgumentParser(description="Mot de passe du compte Admin de Structura, pour l'accès publié")
    parser.add_argument("version", choices=sorted(WORKSPACES), help="Version dont le compte Admin reçoit le mot de passe")
    parser.add_argument("--workspace", type=Path, help="Dossier du workspace Admin, s'il n'est pas celui du lanceur")
    arguments = parser.parse_args()

    from app.hybrid.admin_password import set_admin_password, workspace_database

    directory = arguments.workspace or WORKSPACES[arguments.version]
    try:
        database = workspace_database(directory)
    except (OSError, ValueError) as exc:
        sys.exit(f"{exc} Rien n'a changé.")
    print(f"Workspace Admin {arguments.version} : {directory}")
    print("12 caractères minimum. La saisie reste masquée.")
    try:
        password = getpass.getpass("Nouveau mot de passe : ")
        confirmation = getpass.getpass("Confirmer : ")
    except (KeyboardInterrupt, EOFError):
        sys.exit("\nAbandon. Rien n'a changé.")
    if confirmation != password:
        sys.exit("Les deux saisies diffèrent. Rien n'a changé.")
    try:
        set_admin_password(database, password)
    except ValueError as exc:
        sys.exit(f"{exc} Rien n'a changé.")
    print("Mot de passe enregistré. Les sessions Admin ouvertes sont fermées : rouvrez Admin depuis le lanceur.")


if __name__ == "__main__":
    main()
