@echo off
rem Starts the recorder without a console window.
start "" "%~dp0runtime\pythonw.exe" "%~dp0app\basler_ir_recorder.py"
