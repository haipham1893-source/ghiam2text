@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Chua cai dat. Bam dup CaiDat.bat truoc.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" ghiam2text.py
if errorlevel 1 pause
