@echo off
setlocal
set "PYTHON=%~dp0..\..\.venv\Scripts\python.exe"
set "SCRIPT=%~dp0..\set_admin_password.py"
if not exist "%PYTHON%" (
    echo Python du projet introuvable. Verifiez le dossier .venv de Structura.
    pause
    exit /b 1
)
choice /c VRD /n /m "Mot de passe Admin de Vue (V), de React (R) ou des deux (D) ? "
set "PICK=%errorlevel%"
if "%PICK%"=="2" goto react
echo.
echo === Structura (Vue) ===
"%PYTHON%" -u "%SCRIPT%" vue
if "%PICK%"=="1" goto end
:react
echo.
echo === Structura React ===
"%PYTHON%" -u "%SCRIPT%" react
:end
echo.
pause
