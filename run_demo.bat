@echo off
setlocal
cd /d "%~dp0"
where python >nul 2>nul
if %errorlevel%==0 (
  python server.py --host 127.0.0.1 --port 8000 --workers 1
) else (
  py -3 server.py --host 127.0.0.1 --port 8000 --workers 1
)
