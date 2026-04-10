@echo off
cd /d "%~dp0"
title Financial News Monitor

echo ============================================================
echo  Financial News Monitor - Starting...
echo ============================================================
echo.

echo [1/2] Fetching summaries (already-fetched videos are skipped)...
echo.
python fetch_summaries.py
if errorlevel 1 (
    echo.
    echo [WARNING] fetch_summaries.py failed. Check your .env settings.
    echo           Starting server anyway...
)

echo.
echo [2/2] Starting local server...
netstat -an | findstr ":8080" | findstr "LISTENING" >nul 2>&1
if not errorlevel 1 (
    echo       Port 8080 already in use. Opening browser...
    start "" "http://localhost:8080/news-monitor.html"
    echo.
    echo  Done. Check your browser.
    pause
    exit /b 0
)

echo       Serving at http://localhost:8080  (Ctrl+C to stop)
start "" "http://localhost:8080/news-monitor.html"
echo.
python -m http.server 8080
pause
