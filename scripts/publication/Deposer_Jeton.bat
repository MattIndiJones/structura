@echo off
setlocal
set "PYTHON=%~dp0..\..\.venv\Scripts\python.exe"
if not exist "%PYTHON%" (
    echo Python du projet introuvable. Verifiez le dossier .venv de Structura.
    pause
    exit /b 1
)
"%PYTHON%" -u "%~dp0deposer_jeton.py"
echo.
pause
