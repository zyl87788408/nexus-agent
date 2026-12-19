@echo off
setlocal
set "ROOT=%~dp0"
for %%I in ("%ROOT%.") do set "ROOT=%%~fI"

if not exist "%ROOT%\runtime\python\pythonw.exe" (
    echo NEXUS runtime is missing: runtime\python\pythonw.exe
    echo Extract the complete ZIP again and keep the folder intact.
    pause
    exit /b 1
)

if not exist "%ROOT%\launcher.py" (
    echo NEXUS launcher is missing: launcher.py
    echo Extract the complete ZIP again and keep the folder intact.
    pause
    exit /b 1
)

start "" /D "%ROOT%" "%ROOT%\runtime\python\pythonw.exe" "%ROOT%\launcher.py"
exit /b 0
