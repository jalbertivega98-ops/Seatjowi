# MAG Paradas: cómo está organizado el repositorio

```
documentacion/   Manuales, PDFs, CSV de ejemplo, capturas y zips antiguos (no es la app)
proyecto_prod/   La app TAL CUAL está en el servidor de producción (PC 10.201.221.163)
proyecto_cons/   La app de CONSOLIDACIÓN: aquí se hacen y se prueban los cambios
```

| | Carpeta | Dónde se ejecuta | Cómo se arranca | Dirección |
|---|---|---|---|---|
| **Productivo** | `proyecto_prod/` | PC servidor, su carpeta de OneDrive de siempre (no hace falta renombrarla) | `INICIAR_PARADAS.bat` | `http://10.201.221.163:8081` (u 8082) |
| **Consolidación** | `proyecto_cons/` | Tu PC, **fuera de OneDrive** (ej. `C:\LEGATO_CONSOLIDACION`) | `INICIAR_CONSOLIDACION.bat` | `http://127.0.0.1:8090` |

**Nunca están en GitHub** (ver `.gitignore`): `ADMIN/` (usuarios, contraseñas y sesiones),
`DATOS_PARADAS/` (CSV de planta) y `python/`. Cada PC tiene las suyas y nunca se copian de uno a otro.

Ramas: `main` es la referencia. `consolidacion` es la rama de trabajo (misma estructura).
Cada vez que se pasa algo a producción se crea una rama fija `productivo-AAAA-MM-DD` como copia de seguridad.

## Montar consolidación en tu PC (una vez)
1. En GitHub, *Code* → *Download ZIP*.
2. Copia **solo la carpeta `proyecto_cons`** a `C:\LEGATO_CONSOLIDACION` (no en OneDrive: el servidor se reinicia solo si ve cambios).
3. Para tener datos de prueba, copia unos CSV de LEGATO en `C:\LEGATO_CONSOLIDACION\DATOS_PARADAS`.
4. Ejecuta `INICIAR_CONSOLIDACION.bat`. Se abre `http://127.0.0.1:8090` y la primera vez pide crear un administrador de pruebas.

## Pasar un cambio de consolidación a productivo
1. Haces el cambio en `proyecto_cons` y lo pruebas en `127.0.0.1:8090`.
2. Copias los ficheros cambiados de `proyecto_cons` a `proyecto_prod` (salvo `INICIAR_CONSOLIDACION.bat`).
3. Lo subes a GitHub (rama `consolidacion` + *Pull request* a `main`, o pídeselo a Claude) y se crea `productivo-AAAA-MM-DD`.
4. Copias **solo los ficheros cambiados** de `proyecto_prod` a la carpeta del servidor en OneDrive.
   Nunca `ADMIN` ni `DATOS_PARADAS`, y `INICIAR_PARADAS.bat` solo con la ventana negra cerrada.
5. Compruebas en el *Panel admin* de producción la fecha del programa y de la app.

**Volver atrás:** descarga la rama `productivo-` anterior y copia sus ficheros de `proyecto_prod` igual que en el paso 4.

## Número de versión
La web enseña la versión en el menú lateral (p. ej. `v25 · 10/12/2026`), en la pantalla de acceso y en el pie de la app.
Al hacer clic se abre el **registro de cambios** con lo hecho en cada versión.
- La lista está al principio de `paradas_servidor.py` (`VERSIONES`). Para una versión nueva se añade una entrada **arriba**.
- La app HTML lleva su número en `<meta name="zlt-version" content="…">`. Si no coincide con el del servidor,
  el *Panel admin* avisa en rojo (has copiado uno de los dos ficheros y no el otro).
- `proyecto_prod/` y `proyecto_cons/` deben tener la misma versión cuando se pasa a producción.
