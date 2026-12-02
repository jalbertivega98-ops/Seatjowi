@echo off
title CONSOLIDACION (pruebas) - MAG Paradas - http://127.0.0.1:8090 - NO ES PRODUCCION
cd /d "%~dp0"
echo %~dp0 | findstr /i "OneDrive" >nul
if %errorlevel%==0 (
  echo ==============================================================
  echo   ALTO: esta carpeta esta dentro de OneDrive.
  echo   Consolidacion debe estar FUERA de OneDrive, por ejemplo en
  echo   C:\LEGATO_CONSOLIDACION, para no tocar el servidor de produccion.
  echo ==============================================================
  pause
  exit /b 1
)
echo ==============================================================
echo   MAG PARADAS - CONSOLIDACION (entorno de pruebas)
echo   Abre http://127.0.0.1:8090 en este PC.
echo   Usa sus propias carpetas ADMIN y DATOS_PARADAS (las de aqui).
echo ==============================================================
echo.
set PY=
if exist "%~dp0python\python.exe" set PY="%~dp0python\python.exe"
if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" set PY="%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
if not defined PY (py -c "import sys" >nul 2>&1 && set PY=py)
if not defined PY (python -c "import sys" >nul 2>&1 && set PY=python)
if not defined PY (
  echo ERROR: no se encuentra Python. Instala Python 3 desde python.org.
  pause
  exit /b 1
)
echo Usando: %PY%
:arranque
%PY% paradas_servidor.py --port=8090
if %errorlevel%==3 goto arranque
echo.
echo El servidor de pruebas se ha parado. Pulsa una tecla para arrancarlo otra vez.
pause
goto arranque
