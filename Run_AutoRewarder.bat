@echo off
setlocal
cd /d "%~dp0"

set "VENV_PY=%~dp0.venv\Scripts\python.exe"
set "VENV_PYW=%~dp0.venv\Scripts\pythonw.exe"

if exist "%VENV_PY%" goto check_deps

echo Installing Requirements...
set "SYS_PY="

where py >nul 2>&1
if errorlevel 1 goto try_python_cmd
py -3.12 -c "import sys" >nul 2>&1
if not errorlevel 1 (
    set "SYS_PY=py -3.12"
    goto create_venv
)
py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if not errorlevel 1 (
    set "SYS_PY=py -3"
    goto create_venv
)

:try_python_cmd
python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if not errorlevel 1 (
    set "SYS_PY=python"
    goto create_venv
)

for %%P in (
    "%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
    "%LOCALAPPDATA%\Programs\Python\Python311\python.exe"
    "%ProgramFiles%\Python312\python.exe"
    "C:\Python312\python.exe"
) do (
    if exist "%%~P" (
        set "SYS_PY=%%~P"
        goto create_venv
    )
)

where winget >nul 2>&1
if not errorlevel 1 (
    echo Python 3.12 not found. Installing Python 3.12...
    winget install -e --id Python.Python.3.12 --accept-source-agreements --accept-package-agreements
    if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" (
        set "SYS_PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
        goto create_venv
    )
    if exist "%ProgramFiles%\Python312\python.exe" (
        set "SYS_PY=%ProgramFiles%\Python312\python.exe"
        goto create_venv
    )
)

echo.
echo [ERROR] Python 3.12 was not found on this PC.
echo Please install Python 3.12 from https://www.python.org/downloads/ (check "Add python.exe to PATH") and run again.
pause
exit /b 1

:create_venv
echo Creating virtual environment...
"%SYS_PY%" -m venv "%~dp0.venv" 2>nul
if errorlevel 1 (
    %SYS_PY% -m venv "%~dp0.venv"
)
if not exist "%VENV_PY%" (
    echo [ERROR] Failed to create .venv virtual environment.
    pause
    exit /b 1
)

echo Installing Requirements...
"%VENV_PY%" -m pip install --upgrade pip
"%VENV_PY%" -m pip install -r "%~dp0requirements.txt"
if errorlevel 1 (
    echo [ERROR] Failed to install requirements.
    pause
    exit /b 1
)
goto launch

:check_deps
"%VENV_PY%" -c "import webview, patchright, selenium, requests, keyring, pystray, PIL" >nul 2>&1
if errorlevel 1 (
    echo Installing Requirements...
    "%VENV_PY%" -m pip install -r "%~dp0requirements.txt"
    if errorlevel 1 (
        echo [ERROR] Failed to install requirements.
        pause
        exit /b 1
    )
)

:launch
if exist "%VENV_PYW%" (
    start "" "%VENV_PYW%" "%~dp0AutoRewarder.py"
    exit /b 0
)
if exist "%VENV_PY%" (
    start "" "%VENV_PY%" "%~dp0AutoRewarder.py"
    exit /b 0
)

echo [ERROR] Virtual environment is incomplete ^(.venv\Scripts\pythonw.exe missing^).
echo Delete the .venv folder and run Run_AutoRewarder.bat again.
pause
exit /b 1
