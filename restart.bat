@echo off
REM Updates the runner from GitHub and restarts it cleanly.
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0restart.ps1"
