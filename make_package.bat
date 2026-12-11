@echo off
rem Makes dist\signal_recorder_<date>.zip to copy to another Windows PC without git:
rem unzip it there and double-click run.bat. Run it here, on the development PC (needs .venv,
rem git and access to the cortivision repositories); see tools\make_package.py.
setlocal
cd /d "%~dp0"
title Signal Recorder - make package

if exist ".venv\Scripts\python.exe" goto :have_venv
echo The development environment .venv is missing (see README "Requirements").
goto :failed
:have_venv

".venv\Scripts\python.exe" tools\make_package.py --open
if errorlevel 1 goto :failed
pause
exit /b 0

:failed
echo.
echo The package was not made - see the messages above.
pause
exit /b 1
