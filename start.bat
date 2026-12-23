@echo off
title yotube1
cd /d "%~dp0"

set "PY=py -3"
%PY% -c "import sys; sys.exit(sys.version_info < (3, 11))" >nul 2>nul || set "PY=python"
%PY% run.py

if errorlevel 9009 echo Python 3.11 or newer is required: https://www.python.org/downloads/
if errorlevel 1 pause
