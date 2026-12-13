@echo off
title camrec - keep this terminal open
echo ================================================================
echo   CAMREC IS RUNNING
echo   !! DO NOT CLOSE THIS TERMINAL WHILE THE APP IS OPEN !!
echo   Closing it will stop recording and may leave video to recover.
echo   Close camrec from its window after recordings are verified.
echo ================================================================
set "CAMREC_PORTABLE=%~dp0"
"%~dp0runtime\python.exe" -m camrec
if errorlevel 1 (
    echo.
    echo CAMREC STOPPED WITH AN ERROR. Read the message above.
    pause
)
