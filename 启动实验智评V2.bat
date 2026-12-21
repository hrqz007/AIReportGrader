@echo off
chcp 65001 >nul
title Experiment Grader V2 Launcher
setlocal
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\start.ps1"
pause
