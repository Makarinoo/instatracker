@echo off
rem InstaTracker launcher: double-click this file.
rem Saved as UTF-8 without BOM with CRLF line endings; keep lines before "chcp 65001" ASCII only.
setlocal
set "IT_OLDCP="
for /f "tokens=2 delims=:." %%c in ('chcp') do set "IT_OLDCP=%%c"
if defined IT_OLDCP set "IT_OLDCP=%IT_OLDCP: =%"
chcp 65001 >nul

rem Always work from the InstaTracker folder (double-click, spaces in the path, network folder).
cd /d "%~dp0" 2>nul || pushd "%~dp0"

set "IT_VENV_PY=.venv\Scripts\python.exe"
set "IT_DEMO="
if /i "%~1"=="--demo" set "IT_DEMO=1"
if defined IT_DEMO (title InstaTracker - mode démo) else (title InstaTracker)

echo.
echo   ==================================================
echo     InstaTracker - le suivi de ton Instagram, en local
echo   ==================================================
echo.

if not exist "requirements.txt" goto :not_extracted
if not exist "instatracker\__init__.py" goto :not_extracted

rem ---------------------------------------------------------------- Python environment
if not exist "%IT_VENV_PY%" goto :create_venv
"%IT_VENV_PY%" -c "import sys" >nul 2>&1
if not errorlevel 1 goto :deps
echo L'environnement Python du dossier .venv ne fonctionne plus : je le recrée...
rmdir /s /q ".venv" >nul 2>&1
if exist "%IT_VENV_PY%" goto :venv_locked

:create_venv
call :find_python
if not defined IT_PY goto :no_python
echo Premier lancement : préparation de l'environnement Python...
%IT_PY% -m venv .venv
if errorlevel 1 goto :venv_failed
if not exist "%IT_VENV_PY%" goto :venv_failed

rem ---------------------------------------------------------------- Dependencies
:deps
fc /b "requirements.txt" ".venv\requirements.installed" >nul 2>&1
if not errorlevel 1 goto :run
echo.
echo Installation des composants nécessaires : 1 à 3 minutes, une seule fois.
echo Une connexion internet est nécessaire pour cette étape.
echo.
"%IT_VENV_PY%" -m pip install --disable-pip-version-check --no-input -r requirements.txt
if errorlevel 1 goto :pip_failed
copy /y "requirements.txt" ".venv\requirements.installed" >nul
echo.
echo Installation terminée.

rem ---------------------------------------------------------------- Start the app
:run
echo.
if defined IT_DEMO echo Lancement d'InstaTracker en mode démo : faux compte, rien n'est envoyé à Instagram.
if not defined IT_DEMO echo Lancement d'InstaTracker...
echo Garde cette fenêtre ouverte : la fermer arrête InstaTracker.
echo.
"%IT_VENV_PY%" -m instatracker %*
if errorlevel 1 goto :app_failed
goto :end

rem ---------------------------------------------------------------- Errors
:app_failed
set "IT_CODE=%errorlevel%"
echo.
echo [ERREUR] InstaTracker s'est arrêté à cause d'une erreur, code %IT_CODE%.
echo Lis le message ci-dessus. Le journal détaillé se trouve dans data\logs
echo ou data-demo\logs en mode démo. Tu peux ensuite relancer start.bat.
goto :fail

:not_extracted
echo [ERREUR] Fichiers d'InstaTracker introuvables à côté de start.bat.
echo Si tu as ouvert le ZIP sans l'extraire : clic droit sur le ZIP, « Extraire tout... »,
echo puis lance start.bat depuis le dossier extrait.
goto :fail

:no_python
echo.
echo [ERREUR] Python 3.12 est introuvable sur ce PC.
echo   1. Télécharge Python 3.12 sur https://www.python.org/downloads/windows/
echo   2. Pendant l'installation, coche « Add python.exe to PATH ».
echo   3. Relance start.bat.
goto :fail

:venv_failed
echo.
echo [ERREUR] Impossible de créer l'environnement Python dans le dossier .venv.
echo Vérifie que le dossier d'InstaTracker n'est pas en lecture seule, puis relance start.bat.
echo Si le chemin du dossier est très long, déplace InstaTracker dans un dossier plus court,
echo par exemple C:\InstaTracker, puis relance start.bat.
goto :fail

:venv_locked
echo.
echo [ERREUR] Impossible de supprimer l'ancien dossier .venv : InstaTracker tourne peut-être déjà.
echo Ferme les autres fenêtres d'InstaTracker, puis relance start.bat.
goto :fail

:pip_failed
echo.
echo [ERREUR] L'installation des composants a échoué.
echo Vérifie ta connexion internet, puis relance start.bat.
echo Si le problème continue, supprime le dossier .venv puis relance start.bat.
echo Si le chemin du dossier est très long, déplace aussi InstaTracker dans un dossier plus court,
echo par exemple C:\InstaTracker.
goto :fail

:fail
echo.
pause
call :restore_cp
endlocal & exit /b 1

:end
call :restore_cp
endlocal & exit /b 0

rem ---------------------------------------------------------------- Subroutines
:find_python
rem Sets IT_PY to a command running Python 3.12 or newer: "py -3.12", then "python", then "py -3".
set "IT_PY="
py -3.12 -c "import sys" >nul 2>&1
if not errorlevel 1 set "IT_PY=py -3.12"
if defined IT_PY goto :eof
python -c "import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)" >nul 2>&1
if not errorlevel 1 set "IT_PY=python"
if defined IT_PY goto :eof
py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 12) else 1)" >nul 2>&1
if not errorlevel 1 set "IT_PY=py -3"
goto :eof

:restore_cp
if defined IT_OLDCP chcp %IT_OLDCP% >nul
goto :eof
