@echo off
rem InspectDB - lancement.
rem Les comptes d'acces sont dans le coffre (coffre\inspectdb.kdbx), que seul
rem ce poste ouvre avec son fichier cle : ce fichier ne porte aucun secret.
setlocal
cd /d "%~dp0"
set "PYTHON=venv\Scripts\python.exe"
if not exist "%PYTHON%" set "PYTHON=python"
"%PYTHON%" -m inspectdb %*
endlocal
