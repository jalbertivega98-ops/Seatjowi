@echo off
REM Abre en el cortafuegos de Windows los puertos 8081 (MAG Paradas).
REM Solo hay que ejecutarlo UNA vez. Necesita permisos de administrador (los pide solo).
net session >nul 2>&1
if %errorlevel% neq 0 (
  echo Pidiendo permisos de administrador...
  powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs"
  exit /b
)
echo.
echo Creando reglas de entrada en el Firewall de Windows...
netsh advfirewall firewall delete rule name="ZLT LEGATO Paradas 8081" >nul 2>&1
netsh advfirewall firewall add rule name="ZLT LEGATO Paradas 8081" dir=in action=allow protocol=TCP localport=8081 profile=any
echo.
echo Desactivando la suspension del PC cuando esta enchufado (para que la web no se caiga)...
powercfg /change standby-timeout-ac 0
powercfg /change hibernate-timeout-ac 0
echo.
echo Listo. Ahora ejecuta INICIAR_PARADAS.bat
echo (Si aparece "Error" arriba, la politica de la empresa bloquea el cortafuegos: pide a IT abrir TCP 8081.)
pause
