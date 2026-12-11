@echo off
rem Signal Recorder: double-click to start.
rem Works in a folder unzipped from make_package.bat's zip (no git needed) or in a git clone.
rem The first start sets everything up inside this folder (needs internet): uv, Python 3.12 and
rem the packages in .runtime\. Later starts open the app straight away and install packages again
rem only when requirements.txt changed. Closing this window closes the app.
rem "run.bat --viewer [file]" starts the Signal Viewer instead (run_viewer.bat does that).
setlocal
set "APP_NAME=Signal Recorder"
set "APP_LOG=signal_recorder.log"
set "VIEWER="
set "OPEN="
if /i not "%~1"=="--viewer" goto :app_chosen
set "VIEWER=1"
set "APP_NAME=Signal Viewer"
set "APP_LOG=signal_viewer.log"
rem A recording's file dropped on run_viewer.bat: its full path, before the folder changes
if not "%~2"=="" set "OPEN=%~f2"
:app_chosen
cd /d "%~dp0"
title %APP_NAME%

rem Windows allows 260 characters per path and the packages add up to 170 (PyQt6's files)
set "FOLDER=%CD%"
if not "%FOLDER:~90,1%"=="" goto :too_long

set "UV_VERSION=0.9.5"
set "UV=%CD%\.runtime\uv-%UV_VERSION%\uv.exe"
rem uv's own Python goes into .runtime too, so deleting this folder removes everything
set "UV_PYTHON_INSTALL_DIR=%CD%\.runtime\python"
set "UV_PYTHON_PREFERENCE=only-managed"
set "UV_LINK_MODE=copy"
rem The app's venv (not .venv, which belongs to development)
set "VENV=%CD%\.runtime\venv"
set "PY=%VENV%\Scripts\python.exe"

if exist "%UV%" goto :have_uv
echo Downloading uv %UV_VERSION% ...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$ProgressPreference = 'SilentlyContinue'; $ErrorActionPreference = 'Stop'; $zip = Join-Path $env:TEMP 'uv-%UV_VERSION%.zip'; Invoke-WebRequest -UseBasicParsing 'https://github.com/astral-sh/uv/releases/download/%UV_VERSION%/uv-x86_64-pc-windows-msvc.zip' -OutFile $zip; Expand-Archive -Force $zip '.runtime\uv-%UV_VERSION%'; Remove-Item $zip"
if errorlevel 1 goto :failed
:have_uv

rem A venv only works where it was made: make it again when this folder was copied or moved
set "MADE_IN="
if exist "%VENV%\made_in.txt" set /p MADE_IN=<"%VENV%\made_in.txt"
if /i "%MADE_IN%"=="%CD%" goto :have_venv
if exist "%VENV%" rmdir /s /q "%VENV%"
echo Creating the Python 3.12 environment ...
"%UV%" venv "%VENV%" --python 3.12
if errorlevel 1 goto :failed
>"%VENV%\made_in.txt" echo %CD%
:have_venv

"%PY%" tools\setup_env.py --uv "%UV%"
if errorlevel 1 goto :failed
if defined VIEWER goto :start_viewer

echo Starting Signal Recorder - closing this window closes the app.
"%PY%" run_gui.py
if errorlevel 1 goto :failed
exit /b 0

:start_viewer
echo Starting Signal Viewer - closing this window closes the app.
if defined OPEN "%PY%" run_viewer.py "%OPEN%"
if not defined OPEN "%PY%" run_viewer.py
if errorlevel 1 goto :failed
exit /b 0

:too_long
echo This folder's path is too long for the Python packages:
echo   %CD%
echo Move the folder to a shorter path, e.g. C:\signal_recorder, and start run.bat again.
pause
exit /b 1

:failed
echo.
echo %APP_NAME% stopped with an error - see the messages above and logs\%APP_LOG%.
pause
exit /b 1
