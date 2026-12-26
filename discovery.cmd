@echo off
set PYTHONPATH=%~dp0
"%~dp0.venv\Scripts\python.exe" -X utf8 -m discovery_team %*
