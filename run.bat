@echo off
setlocal
set "PROJECT_DIR=%~dp0"
if exist "%PROJECT_DIR%.venv\Scripts\python.exe" (
    set "PYTHON=%PROJECT_DIR%.venv\Scripts\python.exe"
) else if exist "%LocalAppData%\Python\pythoncore-3.14-64\python.exe" (
    set "PYTHON=%LocalAppData%\Python\pythoncore-3.14-64\python.exe"
) else (
    set "PYTHON=python"
)
"%PYTHON%" "%PROJECT_DIR%src\sdp_sync.py" %*
set "EXIT_CODE=%ERRORLEVEL%"
endlocal & exit /b %EXIT_CODE%
