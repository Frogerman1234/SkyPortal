@echo off
rem Builds release\SkyPortal-Setup.exe. Run on 64-bit Windows; needs internet.
setlocal
cd /d "%~dp0"

py -3.12 --version >nul 2>&1
if errorlevel 1 (
  echo Installing Python 3.12 for the build...
  winget install --id Python.Python.3.12 --exact --scope user --silent --accept-package-agreements --accept-source-agreements
)
set "PY=py -3.12"
%PY% --version >nul 2>&1
if errorlevel 1 set PY="%LocalAppData%\Programs\Python\Python312\python.exe"
%PY% --version || goto :fail

if not exist .build\Scripts\python.exe %PY% -m venv .build || goto :fail
.build\Scripts\python -m pip install --upgrade pip || goto :fail
.build\Scripts\python -m pip install -r requirements.txt pyinstaller pytest || goto :fail
.build\Scripts\python packaging\collect_licenses.py || goto :fail
.build\Scripts\python -m PyInstaller --noconfirm --clean packaging\SkyPortal.spec || goto :fail

call :find_iscc
if not defined ISCC (
  echo Installing Inno Setup for the build...
  winget install --id JRSoftware.InnoSetup --exact --silent --accept-package-agreements --accept-source-agreements
  call :find_iscc
)
if not defined ISCC (
  echo Inno Setup 6 was not found. The program itself is ready in dist\SkyPortal.
  goto :fail
)
"%ISCC%" /Qp packaging\SkyPortal.iss || goto :fail
echo.
echo Done: release\SkyPortal-Setup.exe
if not defined CI pause
exit /b 0

:find_iscc
set "ISCC="
for %%D in ("%ProgramFiles(x86)%\Inno Setup 6" "%ProgramFiles%\Inno Setup 6" "%LocalAppData%\Programs\Inno Setup 6") do if exist "%%~D\ISCC.exe" set "ISCC=%%~D\ISCC.exe"
exit /b 0

:fail
echo.
echo Build failed. The first error above is the one to look at.
if not defined CI pause
exit /b 1
