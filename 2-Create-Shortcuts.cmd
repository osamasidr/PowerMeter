@echo off
chcp 65001 >nul
title PowerMeter - Step 2: Shortcuts
call :findpy
if not defined PYW (
  echo.
  echo  Python was not found. Run step 1 first.
  echo.
  pause
  exit /b 1
)
echo.
echo  Creating shortcuts on the Desktop and in the Start menu...
start "" "%PYW%" "%~dp0PowerMeter\make_shortcuts.pyw"
exit /b 0

:findpy
set "PYW="
for %%V in (314 313 312 311 310) do (
  if not defined PYW if exist "%LOCALAPPDATA%\Programs\Python\Python%%V\pythonw.exe" set "PYW=%LOCALAPPDATA%\Programs\Python\Python%%V\pythonw.exe"
  if not defined PYW if exist "%ProgramFiles%\Python%%V\pythonw.exe" set "PYW=%ProgramFiles%\Python%%V\pythonw.exe"
)
exit /b 0
