@echo off
title RBLX2VRM Studio — PUBLIC WEB SERVER (0.0.0.0:8765)
cd /d "%~dp0"
set PUBLIC_WEB_MODE=true
echo ======================================================================
echo   RBLX2VRM Studio — PUBLIC MULTI-USER WEB SERVER
echo   - Listening on:      http://0.0.0.0:8765 (LAN / Public / Tunnel)
echo   - Host Mic/Hotkeys:  DISABLED (Public Multi-Tenant Isolation Active)
echo   - Quick Public URL:  Run `cloudflared tunnel --url http://127.0.0.1:8765`
echo ======================================================================
python -m uvicorn app.server:app --host 0.0.0.0 --port 8765
pause
