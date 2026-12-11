@echo off
rem Signal Viewer: double-click to start, or drop any file of a recording on it to open it.
rem It sets up and runs like run.bat (the first start installs everything, see run.bat).
call "%~dp0run.bat" --viewer %1
