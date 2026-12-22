@echo off
rem Starts SkyPortal. The first run sets everything up inside this folder.
setlocal
cd /d "%~dp0"
if exist .venv\ready.txt goto :start

call :find_python
if not defined PY (
  echo Python was not found. Installing Python 3.12 from python.org through winget...
  winget install --id Python.Python.3.12 --exact --scope user --silent --accept-package-agreements --accept-source-agreements
  call :find_python
)
if not defined PY goto :no_python

echo Setting up SkyPortal. This takes a few minutes the first time.
%PY% -m venv .venv || goto :fail
.venv\Scripts\python -m pip install -r requirements.txt || goto :fail
echo ok>.venv\ready.txt

:start
start "" .venv\Scripts\pythonw -m portal_app %*
exit /b 0

:find_python
set "PY="
for %%V in (3.12 3.13 3.11) do if not defined PY (
  py -%%V -c "import sys; sys.exit(sys.maxsize < 2**32)" >nul 2>&1 && set "PY=py -%%V"
)
if not defined PY if exist "%LocalAppData%\Programs\Python\Python312\python.exe" set PY="%LocalAppData%\Programs\Python\Python312\python.exe"
exit /b 0

:no_python
echo.
echo Python could not be installed automatically.
echo Install 64-bit Python 3.12 from https://www.python.org/downloads/release/python-31210/
echo and then run this file again.
pause
exit /b 1

:fail
echo.
echo Setup failed. Check your internet connection and run this file again.
echo If it keeps failing, copy the text above into a bug report.
pause
exit /b 1
