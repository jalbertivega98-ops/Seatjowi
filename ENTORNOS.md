# MAG Paradas: productivo y consolidación

| Entorno | Dónde vive en GitHub | Dónde se ejecuta | Puerto |
|---|---|---|---|
| **Productivo** | rama `main` + una rama fija `productivo-AAAA-MM-DD` por cada versión | PC 10.201.221.163, carpeta de OneDrive | 8081/8082 (el que le deje Windows) |
| **Consolidación** | rama `consolidacion` | Tu PC, carpeta **fuera de OneDrive** (ej. `C:\LEGATO_CONSOLIDACION`) | 8090, `http://127.0.0.1:8090` |

La aplicación está en la carpeta `ZLT_LEGATO_ALUMINIO_REPORT/`.

**Nunca están en GitHub** (ver `.gitignore`): `ADMIN/` (usuarios, contraseñas y sesiones),
`DATOS_PARADAS/` (CSV de planta) y `python/` (el PC servidor ya tiene Python 3.13).
Cada entorno tiene sus propias carpetas `ADMIN` y `DATOS_PARADAS`, y nunca se copian de uno a otro.

## Montar consolidación en tu PC (una vez)
1. En GitHub, rama `consolidacion` → *Code* → *Download ZIP* (o `git clone -b consolidacion`).
2. Descomprímelo en `C:\LEGATO_CONSOLIDACION` (**no** en OneDrive: el servidor se reinicia solo si ve cambios).
3. Para tener datos de prueba, copia unos CSV de LEGATO en `ZLT_LEGATO_ALUMINIO_REPORT\DATOS_PARADAS`.
4. Ejecuta `INICIAR_CONSOLIDACION.bat`. Se abre `http://127.0.0.1:8090` y la primera vez pide crear un administrador de pruebas.

## Pasar un cambio de consolidación a productivo
1. Haces el cambio en consolidación (HTML o `.py`) y lo pruebas en `127.0.0.1:8090`.
2. Lo subes a la rama `consolidacion` en GitHub.
3. En GitHub: *Pull request* de `consolidacion` → `main`, lo revisas y *Merge*.
4. Se crea la rama `productivo-AAAA-MM-DD` desde `main` (foto fija de lo que hay en producción; no se toca más).
5. Copias **solo los ficheros cambiados** (`ZLT_LEGATO_PARADAS_Aplicacion.html`, `paradas_servidor.py`…)
   a la carpeta de producción en OneDrive. Nunca `ADMIN`, `DATOS_PARADAS` ni `INICIAR_*.bat` con la ventana abierta.
6. Compruebas en el *Panel admin* de producción la fecha del programa y de la app.

**Volver atrás:** descarga la rama `productivo-` anterior desde GitHub y copia sus ficheros igual que en el paso 5.
