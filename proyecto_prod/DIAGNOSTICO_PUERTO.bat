@echo off
echo === Puertos reservados por Windows (TCP) ===
netsh interface ipv4 show excludedportrange protocol=tcp
echo.
echo === Programas usando el 8081 ===
netstat -ano | findstr ":8081"
echo.
echo === IP de este PC ===
ipconfig | findstr /i "IPv4"
echo.
echo Haz una captura de esta ventana y mandala.
pause
