@echo off
title ZLT LEGATO - MAG Paradas (servidor en red, puerto 8081) - NO CERRAR
cd /d "%~dp0"
echo ==============================================================
echo   MAG PARADAS - SERVIDOR EN RED
echo   La direccion para los companeros sale mas abajo (normalmente
echo   http://10.201.221.163:8081; si ese puerto esta ocupado, usa otro).
echo   NO cierres esta ventana mientras se use la web.
echo ==============================================================
echo.
set PY=
if exist "%~dp0python\python.exe" set PY="%~dp0python\python.exe"
if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Python313\python.exe" set PY="%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
if not defined PY if exist "C:\Users\VRZYBAB\AppData\Local\Programs\Python\Python313\python.exe" set PY="C:\Users\VRZYBAB\AppData\Local\Programs\Python\Python313\python.exe"
if not defined PY (py -c "import sys" >nul 2>&1 && set PY=py)
if not defined PY (python -c "import sys" >nul 2>&1 && set PY=python)
if not defined PY (
  echo ERROR: no se encuentra Python.
  echo Descomprime el ZIP completo: la carpeta "python" tiene que estar junto a este .bat.
  pause
  exit /b 1
)
echo Usando: %PY%
:arranque
%PY% paradas_servidor.py
if %errorlevel%==3 goto arranque
echo.
echo El servidor se ha parado. Se vuelve a arrancar en 15 segundos.
echo (Para pararlo del todo, cierra esta ventana.)
timeout /t 15 /nobreak >nul
goto arranque
