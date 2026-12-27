@echo off
setlocal
pushd "%~dp0" || exit /b 1
if not exist ".venv\Scripts\pythonw.exe" goto missing
if not exist "otoraw.py" goto missing
set "PYTHONUTF8=1"
set "OTORA_DEV=1"
if /i "%~1"=="--check" goto check
rem Dev-only A/B setting for first-use raster stalls. Keep D3D11/WebGL enabled.
if not defined WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS set "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=--disable-skia-graphite"
start "" ".venv\Scripts\pythonw.exe" "otoraw.py" %*
goto done

:check
".venv\Scripts\python.exe" "tools\native_smoke.py" "assets\scenes"

:done
set "status=%errorlevel%"
popd
exit /b %status%

:missing
echo OTORA development files are missing. See docs\packaging.md for setup.
popd
pause
exit /b 1
