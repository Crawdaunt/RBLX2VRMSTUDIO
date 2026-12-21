@echo off
title Update RBLX2VRM OBS Overlay
cd /d "%~dp0"
echo ===============================================================
echo   Updating RBLX2VRM Overlay in OBS Studio (Live, No OBS Close)
echo ===============================================================
python app\update_obs_overlay.py %*
if errorlevel 1 (
    echo.
    echo [!] Overlay update encountered an issue. See message above.
    pause
    exit /b 1
)
echo.
timeout /t 4 >nul
