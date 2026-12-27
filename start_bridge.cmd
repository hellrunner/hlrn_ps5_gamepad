@echo off
title DS5 Bridge
cd /d "%~dp0"
python -u run_bridge.py %*
pause
