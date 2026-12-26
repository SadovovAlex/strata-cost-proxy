@echo off
start "" python strata_proxy.py
timeout /t 2 /nobreak >nul
start chrome http://127.0.0.1:47832

