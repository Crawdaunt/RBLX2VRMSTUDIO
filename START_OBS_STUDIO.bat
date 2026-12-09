@echo off
title RBLX2VRM Studio + OBS VTuber Server
cd /d "%~dp0"
echo ========================================================
echo   RBLX2VRM Studio + OBS VTuber Plugin Server
echo   - Studio UI:         http://127.0.0.1:8765
echo   - OBS Overlay URL:   http://127.0.0.1:8765/obs
echo   - OBS Control Dock:  http://127.0.0.1:8765/dock
echo ========================================================
python -m uvicorn app.server:app --host 127.0.0.1 --port 8765
pause
