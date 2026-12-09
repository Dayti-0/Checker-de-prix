@echo off
chcp 65001 >nul 2>&1
title PrixMalin - Comparateur de prix
cd /d "%~dp0"

echo ========================================
echo   PrixMalin - Comparateur de prix
echo ========================================
echo.

REM Verifier que Python 3.11+ est installe
python --version >nul 2>&1
if errorlevel 1 (
    echo [ERREUR] Python n'est pas installe ou n'est pas dans le PATH.
    echo Telechargez Python 3.11 ou plus recent sur https://www.python.org/downloads/
    echo et cochez "Add python.exe to PATH" pendant l'installation.
    pause
    exit /b 1
)
python -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>&1
if errorlevel 1 (
    echo [ERREUR] Python 3.11 ou plus recent est requis. Version installee :
    python --version
    pause
    exit /b 1
)

REM Creer l'environnement virtuel s'il n'existe pas
if not exist "venv\Scripts\activate.bat" (
    echo [1/4] Creation de l'environnement virtuel...
    python -m venv venv
    if errorlevel 1 (
        echo [ERREUR] Impossible de creer l'environnement virtuel.
        pause
        exit /b 1
    )
) else (
    echo [1/4] Environnement virtuel existant detecte.
)

call venv\Scripts\activate.bat

echo [2/4] Installation des dependances...
python -m pip install --quiet --disable-pip-version-check -r requirements.txt
if errorlevel 1 (
    echo [ERREUR] Echec de l'installation des dependances.
    pause
    exit /b 1
)

echo [3/4] Installation du navigateur Chromium (Playwright)...
python -m playwright install chromium
if errorlevel 1 (
    echo [ATTENTION] Chromium n'a pas pu etre installe : seules les enseignes
    echo sans navigateur (Aldi) fonctionneront.
)

echo [4/4] Demarrage du serveur...
echo.
echo   L'application est accessible sur : http://localhost:8000
echo   (ou le port defini par PRIXMALIN_PORT dans le fichier .env)
echo   Appuyez sur Ctrl+C pour arreter le serveur.
echo.

python -m backend.main
pause
