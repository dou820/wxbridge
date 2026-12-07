@echo off
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
set TMP=D:\wxbridge\tmp
set TEMP=D:\wxbridge\tmp
cd /d "%~dp0"
".venv\Scripts\python.exe" bridge.py %*
pause
