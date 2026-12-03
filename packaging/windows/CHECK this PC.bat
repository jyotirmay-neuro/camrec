@echo off
set "CAMREC_PORTABLE=%~dp0"
"%~dp0runtime\python.exe" -m camrec self-check
pause
