"""Store the Cloudflare tunnel token where Publier_Structura.bat reads it.

The token is taken from the clipboard, copied from the tunnel's page in the
Cloudflare dashboard; failing that, it is pasted at a masked prompt. The whole
install command shown by Cloudflare is accepted too: the token is the word of
it that decodes as one. The token is checked, written to TOKEN_FILE and never
printed.
"""
import base64
import binascii
import getpass
import json
import subprocess
import sys

from publier_structura import LOCAL_DIR, TOKEN_FILE, PublicationError

# The tunnel created for this PC on 10/12/2026 (Networking -> Tunnels). Another
# tunnel's token is refused: a tunnel whose connector runs on two PCs splits
# the requests between them.
TUNNEL_NAME = "structura-pc-bureau"
TUNNEL_ID = "be8022cc-bdca-40aa-93d8-3c6cf1ad744a"


def tunnel_of(word):
    """Tunnel id carried by a Cloudflare tunnel token, None for anything else.
    A token is base64 JSON holding the account (a), tunnel (t) and secret (s)."""
    try:
        fields = json.loads(base64.b64decode(word + "=" * (-len(word) % 4), validate=True))
    except (binascii.Error, ValueError):
        return None
    if not isinstance(fields, dict) or not all(isinstance(fields.get(key), str) and fields[key] for key in "ats"):
        return None
    return fields["t"]


def find_token(text):
    """The token in a pasted text (the token alone or the install command)."""
    return next((word for word in (text or "").split() if tunnel_of(word)), None)


def clipboard():
    try:
        result = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", "Get-Clipboard -Raw"],
                                capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return result.stdout if result.returncode == 0 else ""


def clear_clipboard():
    subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                    "Add-Type -AssemblyName System.Windows.Forms; [System.Windows.Forms.Clipboard]::Clear()"],
                   capture_output=True, timeout=15)


def store(token):
    tunnel = tunnel_of(token)
    if tunnel != TUNNEL_ID:
        raise PublicationError(
            f"Ce jeton ouvre un autre tunnel ({tunnel}) que {TUNNEL_NAME}. Copiez celui de {TUNNEL_NAME} : "
            "un tunnel dont le connecteur tourne sur deux PC partage les visites entre eux.")
    LOCAL_DIR.mkdir(parents=True, exist_ok=True)
    TOKEN_FILE.write_text(token, encoding="ascii")


def run():
    token = find_token(clipboard())
    from_clipboard = token is not None
    if not from_clipboard:
        print("Le presse-papiers ne contient pas de jeton de tunnel Cloudflare.")
        print("Collez-le ici (clic droit ou Ctrl+V). Il ne s'affiche pas ; validez par Entrée.")
        token = find_token(getpass.getpass("Jeton : "))
        if token is None:
            raise PublicationError(
                "Ce texte n'est pas un jeton de tunnel Cloudflare. Sur la page du tunnel, onglet Overview, "
                "copiez le cadre « Tunnel token ».")
    replaced = TOKEN_FILE.is_file()
    store(token)
    if from_clipboard:
        clear_clipboard()
    print(f"Jeton du tunnel {TUNNEL_NAME} {'remplacé' if replaced else 'enregistré'} dans {TOKEN_FILE}.")
    if from_clipboard:
        print("Le presse-papiers a été vidé.")
    print("Vous pouvez fermer la page Cloudflare. Publier_Structura.bat est prêt à l'emploi.")


if __name__ == "__main__":
    try:
        run()
    except (PublicationError, OSError) as error:
        print(f"\nErreur : {error}")
        sys.exit(1)
