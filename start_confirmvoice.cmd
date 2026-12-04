@echo off
setlocal
cd /d "%~dp0"
set "PYTHONPATH=%~dp0src;%~dp0.deps"
python -m confirmvoice.public_demo
if errorlevel 1 pause
