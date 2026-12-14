@echo off
rem ===================================================================
rem  GC-MS Automat - diagnostic tool for RT drift and spectral similarity.
rem  Double-click to run. First run creates diagnostika\vstup.xlsx.
rem  ASCII only, no parentheses blocks (same rules as spustit.bat).
rem ===================================================================
setlocal

rem This switches into the folder of this script (pushd also works on network drives).
pushd "%~dp0"

rem This stops early if the ZIP was not extracted (Python is missing).
if not exist "python\python.exe" goto :not_extracted

set "PYTHONNOUSERSITE=1"
set "PYTHONUTF8=1"
title GC-MS Automat - diagnostika

rem This runs the diagnostic tool and waits until it ends.
"python\python.exe" "app\diagnostika.py"
if not "%errorlevel%"=="0" goto :failed
echo.
pause
popd
exit /b 0

:failed
echo.
echo Diagnostika skoncila s chybou nebo s upozornenim, viz text vyse.
pause
popd
exit /b 1

:not_extracted
echo.
echo Nenalezen soubor python\python.exe.
echo Nejprve ZIP rozbalte a pak spustte diagnostika.bat z rozbalene slozky.
echo.
pause
popd
exit /b 1
