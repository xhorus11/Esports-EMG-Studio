@echo off
setlocal
cd /d "%~dp0"
if exist "dist\Esports_EMG_Studio\Esports_EMG_Studio.exe" (
    start "" "dist\Esports_EMG_Studio\Esports_EMG_Studio.exe" %*
) else (
    echo Ejecutable no encontrado. Ejecutando desde Python...
    python "main.py" %*
)
endlocal
