@echo off
title Apply RBLX2VRM to OBS Studio
cd /d "%~dp0"
echo ===============================================================
echo   Applying RBLX2VRM Avatar + Keybinds to OBS Studio
echo ===============================================================
python app\apply_to_obs.py %*
if errorlevel 1 (
    echo.
    echo [!] Setup encountered an issue. Check message above.
    pause
)
