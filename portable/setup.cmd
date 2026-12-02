@echo off
rem Started by BaslerRecorder_Setup.exe inside its unpack folder.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
