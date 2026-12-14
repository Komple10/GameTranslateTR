@echo off
cd /d "%~dp0"
if exist ".venv\Scripts\pythonw.exe" goto :launch
call kurulum_ve_baslat.bat
exit /b
:launch
start "" ".venv\Scripts\pythonw.exe" main.py
