@echo off
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
cd /d "%~dp0"
for /f "tokens=2 delims=," %%p in ('powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | Where-Object { $_.CommandLine -like '*bridge.py*' } | Select-Object -ExpandProperty ProcessId" 2^>nul') do (
  taskkill /PID %%p /F >nul 2>&1
  echo stopped PID %%p
)
echo done
