"""Publish the running Structura Admin workspaces through a Cloudflare tunnel.

Structura itself is opened as usual from its launcher; this script only runs
the Cloudflare connector (cloudflared) beside it, and stops it with Ctrl+C.
The public hostnames, their local services and Cloudflare Access live in the
Cloudflare dashboard; the tunnel token stays in this Windows profile.

Before connecting, each local workspace must prove it serves the code that
knows it can be published (core/published_access.py): an older build would
offer its password-less entry points to the published page.
"""
import http.client
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time

# Local service of each published hostname, as declared in the tunnel.
SERVICES = (
    ("Structura (Vue)", 8000, "https://structura.tpadvisoryservices.com"),
    ("Structura React", 18108, "https://structura-react.tpadvisoryservices.com"),
)
LOCAL_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "StructuraPublication"
TOKEN_FILE = LOCAL_DIR / "tunnel-token.txt"
# Where `winget install Cloudflare.cloudflared` puts it, for a console opened
# before the installation updated PATH.
INSTALLED = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "cloudflared" / "cloudflared.exe"


class PublicationError(Exception):
    """A failure reported without exposing the token."""


def probe(port):
    """None if nothing listens; else whether the service hides its local
    entry points from a request relayed by Cloudflare."""
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
    try:
        connection.request("GET", "/api/auth/options", headers={"CF-Ray": "publication-check"})
        response = connection.getresponse()
        body = response.read()
    except OSError:
        return None
    finally:
        connection.close()
    return response.status == 200 and protected(json.loads(body or b"{}"))


def protected(options):
    """An Admin workspace answering a relayed request without its local
    entry points. Older code returns the portal address whatever the caller."""
    return options.get("admin_workbench") is True and options.get("platform_url") is None \
        and options.get("development_admin_enabled") is not True


def published_services():
    ready = []
    for name, port, url in SERVICES:
        state = probe(port)
        if state is None:
            print(f"  {name} : arrêté sur ce PC (port {port}), non publié.")
        elif not state:
            raise PublicationError(
                f"{name} (port {port}) sert une version qui ne se protège pas derrière le tunnel. "
                "Arrêtez Structura depuis son lanceur, mettez à jour cette version "
                "(« Mettre à jour React » pour React, `npm run build` pour Vue), puis rouvrez-la.")
        else:
            print(f"  {name} : prêt -> {url}")
            ready.append(name)
    if not ready:
        raise PublicationError("Aucun Structura Admin ne tourne. Ouvrez-le depuis le lanceur, puis relancez ce script.")
    return ready


def connector_command():
    local = LOCAL_DIR / "cloudflared.exe"
    command = str(local) if local.is_file() else shutil.which("cloudflared.exe") or shutil.which("cloudflared") \
        or (str(INSTALLED) if INSTALLED.is_file() else None)
    if not command:
        raise PublicationError(f"Installez cloudflared (winget install Cloudflare.cloudflared) ou placez cloudflared.exe dans {LOCAL_DIR}.")
    if not TOKEN_FILE.is_file() or TOKEN_FILE.stat().st_size == 0:
        raise PublicationError(f"Déposez le jeton du tunnel, seul sur une ligne, dans {TOKEN_FILE}.")
    return command


def stop(connector):
    if connector.poll() is not None:
        return
    try:
        connector.send_signal(signal.CTRL_BREAK_EVENT)
        connector.wait(timeout=6)
    except subprocess.TimeoutExpired:
        connector.terminate()
        connector.wait()
    except ProcessLookupError:
        connector.wait()


def run():
    command = connector_command()
    print("Contrôle des versions locales :")
    published_services()
    print("\nConnexion à Cloudflare. Ctrl+C ferme le tunnel ; Structura continue de tourner sur ce PC.")
    connector = subprocess.Popen([command, "tunnel", "run", "--token-file", str(TOKEN_FILE)],
                                 creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
    try:
        while connector.poll() is None:
            time.sleep(0.25)
        raise PublicationError(f"Le connecteur Cloudflare s'est arrêté (code {connector.returncode}).")
    finally:
        stop(connector)


if __name__ == "__main__":
    try:
        run()
    except KeyboardInterrupt:
        print("\nTunnel fermé. Structura n'est plus accessible depuis Internet.")
    except (PublicationError, OSError, ValueError) as error:
        print(f"\nErreur : {error}")
        input("Appuyez sur Entrée pour fermer cette fenêtre.")
        sys.exit(1)
