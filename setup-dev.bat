@echo off
setlocal
pushd "%~dp0" || exit /b 1
set "PYTHONUTF8=1"
set "PYTHONPATH="
set "PYTHONHOME="
set "PY=.venv\Scripts\python.exe"
if exist "%PY%" goto install
py -3.11-64 -V >nul 2>&1
if errorlevel 1 goto fallback
py -3.11-64 -m venv .venv || goto failed
goto install

:fallback
python -c "import sys; assert sys.version_info[:2]==(3,11) and sys.maxsize>2**32" >nul 2>&1 || goto missing
python -m venv .venv || goto failed

:install
"%PY%" -c "import sys,platform; assert sys.platform=='win32' and sys.version_info[:2]==(3,11) and sys.maxsize>2**32 and platform.machine().lower()=='amd64' and sys.prefix!=sys.base_prefix" || goto missing
"%PY%" -m pip --disable-pip-version-check install -r requirements-dev.txt || goto failed
"%PY%" -m pip check || goto failed
echo OTORA development environment ready. See README.md for optional test signals.
popd
exit /b 0

:missing
echo This project needs CPython 3.11 x64 for Windows. Check Python and the project .venv.
:failed
echo Setup failed. See the messages above.
popd
if /i not "%~1"=="--no-pause" pause
exit /b 1
