@echo off
setlocal
set "ROOT=%~dp0"
for %%I in ("%ROOT%.") do set "ROOT=%%~fI"
set "PYTHONPATH=%ROOT%\app"
set "PYEXE=%ROOT%\runtime\python\python.exe"

echo ============================================================
echo NEXUS offline agent - Windows startup diagnostics
echo Folder: %ROOT%
echo Processor: %PROCESSOR_ARCHITECTURE% / %PROCESSOR_ARCHITEW6432%
echo ============================================================
echo.

if not exist "%PYEXE%" (
    echo [FAIL] Bundled Python was not found:
    echo        %PYEXE%
    echo        Extract the complete ZIP into a new folder before retrying.
    goto :failed
)

if not exist "%ROOT%\app\nexus\__main__.py" (
    echo [FAIL] NEXUS application files were not found:
    echo        %ROOT%\app\nexus\__main__.py
    echo        Extract the complete ZIP into a new folder before retrying.
    goto :failed
)

echo [CHECK] Python and Tk runtime...
"%PYEXE%" -X faulthandler -c "import sys, tkinter; print('Python', sys.version.split()[0], 'Tk', tkinter.TkVersion)"
if errorlevel 1 goto :python_failed

echo.
echo [CHECK] NEXUS application import...
"%PYEXE%" -X faulthandler -c "import nexus; print('NEXUS', nexus.__version__)"
if errorlevel 1 goto :app_failed

echo.
echo [CHECK] NEXUS environment report...
"%PYEXE%" -X faulthandler -m nexus check --html "%ROOT%\NEXUS-diagnostic-report.html"
if errorlevel 1 goto :check_failed

echo.
echo [OK] Diagnostics completed.
echo Report: %ROOT%\NEXUS-diagnostic-report.html
echo.
start "" "%ROOT%\NEXUS-diagnostic-report.html"
pause
exit /b 0

:python_failed
echo.
echo [FAIL] Bundled Python or Tcl/Tk could not start.
echo        This package requires 64-bit Windows 10 or Windows 11.
goto :failed

:app_failed
echo.
echo [FAIL] NEXUS application could not be imported.
echo        The detail above is required to identify the cause.
goto :failed

:check_failed
echo.
echo [FAIL] NEXUS environment check failed.
echo        The detail above is required to identify the cause.
goto :failed

:failed
echo.
echo Diagnostics stopped. Copy the text above when asking for support.
pause
exit /b 1
