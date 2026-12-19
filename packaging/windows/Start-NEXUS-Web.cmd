@echo off
setlocal
set "ROOT=%~dp0"
for %%I in ("%ROOT%.") do set "ROOT=%%~fI"

if not exist "%ROOT%\runtime\python\python.exe" (
    echo NEXUS runtime is missing: runtime\python\python.exe
    echo Extract the complete ZIP again and keep the folder intact.
    pause
    exit /b 1
)

set "PYTHONPATH=%ROOT%\app"
"%ROOT%\runtime\python\python.exe" -m nexus web --open %*
if errorlevel 1 (
    echo.
    echo NEXUS Web Console stopped with an error.
    pause
    exit /b 1
)
