#!/usr/bin/env bash
# PrixMalin — installation et lancement (Linux / macOS).
set -euo pipefail
cd "$(dirname "$0")"

PYTHON="${PYTHON:-python3}"
if ! command -v "$PYTHON" >/dev/null 2>&1; then
    echo "[ERREUR] Python est introuvable. Installez Python 3.11 ou plus récent : https://www.python.org/downloads/" >&2
    exit 1
fi
if ! "$PYTHON" -c 'import sys; sys.exit(sys.version_info < (3, 11))'; then
    echo "[ERREUR] Python 3.11 ou plus récent est requis (version trouvée : $("$PYTHON" -V 2>&1))." >&2
    exit 1
fi

if [ ! -d venv ]; then
    echo "[1/3] Création de l'environnement virtuel…"
    "$PYTHON" -m venv venv
fi
# shellcheck disable=SC1091
source venv/bin/activate

echo "[2/3] Installation des dépendances…"
python -m pip install --quiet --disable-pip-version-check -r requirements.txt
python -m playwright install chromium

echo "[3/3] Démarrage du serveur (Ctrl+C pour arrêter)…"
exec python -m backend.main
