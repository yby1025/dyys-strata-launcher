@echo off
cd /d "%~dp0"
if not exist "python\pythonw.exe" (
  echo python\pythonw.exe is missing - the package is incomplete.
  pause
  exit /b 1
)
if not exist "python\python.exe" (
  echo python\python.exe is missing - the engine cannot start without it.
  pause
  exit /b 1
)
rem Writable dirs stay inside the package: nothing lands on C:
set "WEBVIEW2_USER_DATA_FOLDER=%~dp0data\webview"
set "TEMP=%~dp0data\temp"
set "TMP=%~dp0data\temp"
if not exist "%~dp0data\webview" mkdir "%~dp0data\webview"
if not exist "%~dp0data\temp" mkdir "%~dp0data\temp"
start "" "python\pythonw.exe" launcher.py
