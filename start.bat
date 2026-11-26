@echo off
rem One-click start: the chat server and three clients, opened in the default browser.
rem Keep this file ASCII-only and CRLF (see .gitattributes).
cd /d "%~dp0"
where python >nul 2>nul
if errorlevel 1 set "PYTHON_LAUNCHER=py -3"
if not errorlevel 1 set "PYTHON_LAUNCHER=python"
%PYTHON_LAUNCHER% -X utf8 start.py
if errorlevel 1 pause
