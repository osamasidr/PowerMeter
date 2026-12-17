@echo off
chcp 65001 >nul
title PowerMeter - Full install in one step
echo.
echo  ==================================================
echo   PowerMeter  -  Full install (one step)
echo   1) Python   2) PC check   3) Shortcuts + start
echo  ==================================================
echo.
call :installpy
if errorlevel 1 goto failed
echo.
echo  Python is ready. Opening the PC check...
echo  Press the green button there to create the shortcuts and start PowerMeter.
start "" "%PYW%" "%~dp0PowerMeter\check_system.pyw" --continue
exit /b 0

:failed
echo.
echo  Could not install Python automatically.
echo  Check your internet connection, or install it manually from:
echo    https://www.python.org/downloads/windows/
echo  (choose "Windows installer (64-bit)" and tick "Add python.exe to PATH")
start "" https://www.python.org/downloads/windows/
echo.
pause
exit /b 1

:installpy
call :findpy
if defined PYW (
  echo  [OK] Python found: %PYW%
  exit /b 0
)
echo  Installing the official Python 3.14 (signed by the Python Software Foundation)...
echo  This can take a few minutes. Please keep this window open.
echo.
where winget >nul 2>nul
if %errorlevel%==0 (
  winget install -e --id Python.Python.3.14 --scope user --silent --accept-package-agreements --accept-source-agreements
  call :findpy
)
if defined PYW exit /b 0
echo.
echo  winget did not work, downloading the installer from python.org instead...
curl -L --fail -o "%TEMP%\python-3.14-installer.exe" https://www.python.org/ftp/python/3.14.11/python-3.14.11-amd64.exe
if errorlevel 1 exit /b 1
"%TEMP%\python-3.14-installer.exe" /quiet InstallAllUsers=0 PrependPath=1 Include_launcher=1 InstallLauncherAllUsers=0 Include_test=0 Include_tcltk=1 AssociateFiles=1
call :findpy
if defined PYW exit /b 0
exit /b 1

:findpy
set "PYW="
for %%V in (314 313 312 311 310) do (
  if not defined PYW if exist "%LOCALAPPDATA%\Programs\Python\Python%%V\pythonw.exe" set "PYW=%LOCALAPPDATA%\Programs\Python\Python%%V\pythonw.exe"
  if not defined PYW if exist "%ProgramFiles%\Python%%V\pythonw.exe" set "PYW=%ProgramFiles%\Python%%V\pythonw.exe"
)
exit /b 0
