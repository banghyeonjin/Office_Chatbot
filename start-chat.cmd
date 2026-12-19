@echo off
setlocal
title Office Chatbot
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File "%~dp0scripts\start-chat.ps1" -OpenBrowser
if errorlevel 1 (
    echo Office Chatbot could not start. Check the error above.
    pause
    exit /b 1
)
