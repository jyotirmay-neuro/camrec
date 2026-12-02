@echo off
title Basler IR Recorder - system check
"%~dp0runtime\python.exe" "%~dp0app\basler_ir_recorder.py" --self-check
echo.
pause
