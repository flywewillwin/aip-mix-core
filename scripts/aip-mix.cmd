@echo off
rem Run the CLI from a source checkout without installing it.
setlocal
set "ROOT=%~dp0.."
set "PYTHONPATH=%ROOT%\src;%PYTHONPATH%"
if "%PYTHON%"=="" set "PYTHON=python"
"%PYTHON%" -m aip_mix %*
exit /b %ERRORLEVEL%
