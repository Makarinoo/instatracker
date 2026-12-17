#!/usr/bin/env bash
# InstaTracker launcher for Linux/macOS (equivalent of start.bat).
# Usage : ./start.sh [--demo] [--port N] [--no-browser]

set -u

# Always work from the InstaTracker folder (symlink, spaces in the path, launched from elsewhere).
cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" || exit 1

VENV_DIR=".venv"
VENV_PY="$VENV_DIR/bin/python"
DEMO=""
for arg in "$@"; do
    [[ "$arg" == "--demo" ]] && DEMO=1
done

if [[ -n "$DEMO" ]]; then
    printf '\033]0;InstaTracker - mode démo\007'
else
    printf '\033]0;InstaTracker\007'
fi

echo
echo "  =================================================="
echo "    InstaTracker - le suivi de ton Instagram, en local"
echo "  =================================================="
echo

# ---------------------------------------------------------------- Errors
fail() {
    echo
    if [[ -t 0 ]]; then
        read -rp "Appuie sur Entrée pour fermer..." _
    fi
    exit 1
}

if [[ ! -f "requirements.txt" || ! -f "instatracker/__init__.py" ]]; then
    echo "[ERREUR] Fichiers d'InstaTracker introuvables à côté de start.sh."
    echo "Extrais d'abord le ZIP (unzip InstaTracker.zip), puis lance start.sh depuis le dossier extrait."
    fail
fi

# ---------------------------------------------------------------- Python environment
# Sets PY to a Python 3.12 or newer interpreter.
find_python() {
    PY=""
    local candidate
    for candidate in python3.12 python3.13 python3.14 python3 python; do
        if command -v "$candidate" >/dev/null 2>&1 &&
           "$candidate" -c "import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)" >/dev/null 2>&1; then
            PY="$candidate"
            return 0
        fi
    done
    return 1
}

if [[ -x "$VENV_PY" ]] && ! "$VENV_PY" -c "import sys" >/dev/null 2>&1; then
    echo "L'environnement Python du dossier .venv ne fonctionne plus : je le recrée..."
    if ! rm -rf "$VENV_DIR"; then
        echo
        echo "[ERREUR] Impossible de supprimer l'ancien dossier .venv."
        echo "Vérifie les droits du dossier, puis relance start.sh."
        fail
    fi
fi

if [[ ! -x "$VENV_PY" ]]; then
    if ! find_python; then
        echo
        echo "[ERREUR] Python 3.12 ou plus récent est introuvable."
        echo "  Arch          : sudo pacman -S python"
        echo "  Debian/Ubuntu : sudo apt install python3 python3-venv"
        echo "  Puis relance start.sh."
        fail
    fi
    echo "Premier lancement : préparation de l'environnement Python ($("$PY" --version))..."
    if ! "$PY" -m venv "$VENV_DIR" || [[ ! -x "$VENV_PY" ]]; then
        rm -rf "$VENV_DIR"
        echo
        echo "[ERREUR] Impossible de créer l'environnement Python dans le dossier .venv."
        echo "Vérifie que le dossier n'est pas en lecture seule."
        echo "Sur Debian/Ubuntu, installe aussi le module venv : sudo apt install python3-venv"
        fail
    fi
fi

# ---------------------------------------------------------------- Dependencies
if ! cmp -s "requirements.txt" "$VENV_DIR/requirements.installed"; then
    echo
    echo "Installation des composants nécessaires : 1 à 3 minutes, une seule fois."
    echo "Une connexion internet est nécessaire pour cette étape."
    echo
    if ! "$VENV_PY" -m pip install --disable-pip-version-check --no-input -r requirements.txt; then
        echo
        echo "[ERREUR] L'installation des composants a échoué."
        echo "Vérifie ta connexion internet, puis relance start.sh."
        echo "Si le problème continue, supprime le dossier .venv (rm -rf .venv) puis relance start.sh."
        fail
    fi

    # Sur Windows la fenêtre de connexion utilise Edge ou Chrome. Sous Linux on
    # installe le Chromium de Playwright (dans ~/.cache/ms-playwright).
    echo
    echo "Installation du navigateur Chromium utilisé pour la connexion à Instagram..."
    if ! "$VENV_PY" -m playwright install chromium; then
        echo
        echo "[ATTENTION] Chromium n'a pas pu être installé : la connexion à Instagram ne marchera pas."
        echo "Le mode démo fonctionne quand même. Pour réessayer : rm -f .venv/requirements.installed"
        echo "puis relance start.sh."
    fi

    cp -f "requirements.txt" "$VENV_DIR/requirements.installed"
    echo
    echo "Installation terminée."
fi

# ---------------------------------------------------------------- Start the app
echo
if [[ -n "$DEMO" ]]; then
    echo "Lancement d'InstaTracker en mode démo : faux compte, rien n'est envoyé à Instagram."
else
    echo "Lancement d'InstaTracker..."
fi
echo "Garde ce terminal ouvert : Ctrl+C ou fermer le terminal arrête InstaTracker."
echo

"$VENV_PY" -m instatracker "$@"
code=$?

if [[ $code -ne 0 ]]; then
    echo
    echo "[ERREUR] InstaTracker s'est arrêté à cause d'une erreur, code $code."
    echo "Lis le message ci-dessus. Le journal détaillé se trouve dans data/logs"
    echo "ou data-demo/logs en mode démo. Tu peux ensuite relancer start.sh."
    fail
fi
exit 0
