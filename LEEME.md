# clima-pmdp

Baja los modelos de pronóstico, los recorta a la Argentina y el mar (latitud −58 a −20, longitud −76 a −48)
y los manda al worker **clima-api** de Cloudflare. La página nueva de clima de Pesca Mar del Plata los lee de ahí,
para cualquier punto del país.

## Modelos

| Modelo | De quién | Grilla | Corridas (UTC) | Qué trae |
|---|---|---|---|---|
| WRF | SMN (Argentina) | 4 km (se guarda a 0,1°) | 00, 06, 12, 18 | viento, temperatura, humedad, lluvia — cada hora |
| IFS | ECMWF (Europa) | 0,1° (unos 9 km; si no está, 0,25°) | 00, 06, 12, 18 | viento, ráfagas, temperatura, rocío, presión, nubes (total y bajas / medias / altas), lluvia, energía para tormentas — cada 3 h |
| AIFS | ECMWF (inteligencia artificial) | 0,25° (no existe a 0,1°) | 00, 06, 12, 18 | lo mismo que IFS — cada 6 h |
| GFS | NOAA (EE. UU.) | 0,25° | 00, 06, 12, 18 | lo mismo (con nubes por capa) + visibilidad — cada hora hasta 24 h, después cada 3 h |
| ICON | DWD (Alemania) | 13 km (se guarda a 0,125°) | 00, 06, 12, 18 | lo mismo que IFS (con nubes por capa) |
| GEM | Canadá | 0,15° | 00, 12 | viento, ráfagas, temperatura, rocío, presión, nubes, lluvia — cada 3 h |
| ARPEGE | Météo-France | 0,25° | 00, 06, 12, 18 | viento, ráfagas, temperatura, humedad, presión, nubes, lluvia |
| GEFS | NOAA, 31 escenarios | 0,5° | 00, 06, 12, 18 | probabilidad de lluvia y de viento fuerte, rango probable de viento y temperatura |
| IFS-OLAS | ECMWF (WAM) | 0,1° (si no está, 0,25°) | 00, 06, 12, 18 | olas, mar de viento y mar de fondo |
| GFS-OLAS | NOAA (GFS-Wave) | 0,25° | 00, 06, 12, 18 | olas, mar de viento y mar de fondo |
| GEM-OLAS | Canadá (GDWPS) | 0,25° | 00, 12 | olas, mar de viento y mar de fondo |
| ICON-OLAS | DWD (GWAM) | 0,25° | 00, 12 | olas (sin período total), mar de viento y mar de fondo |
| MF-OLAS | Météo-France (MFWAM, por Copernicus Marine) | 1/12° (unos 9 km) | 2 por día | olas, mar de viento y mar de fondo — **solo si están los secretos de Copernicus** |

Todos son datos abiertos: SMN (CC BY 2.5 AR), ECMWF y DWD (CC BY 4.0), NOAA (dominio público),
Canadá (Licencia de Gobierno Abierto), Météo-France (Licence Ouverte 2.0), Copernicus Marine (licencia del servicio:
citar "E.U. Copernicus Marine Service Information"; la cuenta es gratis).

Notas:
- El IFS de 06 y 18 UTC se publica con otro nombre (scda / scwv); el programa lo resuelve solo.
- El IFS a 0,1° sale unas 2 horas después que el de 0,25°: mientras tanto queda la corrida anterior a 0,1°.
  Para volver al de 0,25° (por ejemplo si los paquetes resultan muy grandes) se agrega la variable `ECMWF_RESOL=0p25`
  al paso "Bajar, recortar y mandar".
- Canadá y Alemania cambian a veces carpetas o nombres: si una variable no aparece, el registro de la tarea muestra
  una muestra de los nombres que encontró.

## Cómo funciona

1. Cada 5 minutos el worker se fija si ya está publicada la corrida nueva de cada modelo. Si está y todavía no le llegó,
   le pide a GitHub que la procese (tarea **Clima (modelos)**, con ese modelo y esa corrida). Hasta 3 intentos.
2. La tarea baja solo las variables que hacen falta, recorta la zona y arma un paquete por corrida
   (teselas de 2° × 2°, comprimidas). Lo manda firmado al worker.
3. El worker guarda las 2 últimas corridas de cada modelo en R2. Para un punto lee solo la tesela que le toca.
4. Respaldo: cada 6 horas la tarea corre todos los modelos; los que ya llegaron se saltean.

## Secretos del repositorio (Settings → Secrets and variables → Actions)

- `CLIMA_WORKER_URL`: la dirección del worker, por ejemplo `https://clima-api.tu-subdominio.workers.dev` (sin barra al final).
- `CLIMA_SECRETO`: la misma clave que se carga en el worker.
- Opcionales, solo para MF-OLAS: `COPERNICUSMARINE_SERVICE_USERNAME` y `COPERNICUSMARINE_SERVICE_PASSWORD`
  (usuario y contraseña de la cuenta gratuita de Copernicus Marine). Sin ellos, MF-OLAS se saltea sin error.

## Probar a mano

Actions → **Clima (modelos)** → Run workflow → modelo `todos` (o uno solo) → corrida vacía.
Después: `CLIMA_WORKER_URL/v1/salud` muestra qué llegó de cada modelo.

En una computadora: `pip install -r requisitos.txt` y `CLIMA_SIN_ENVIO=1 python -m clima GFS` guarda el paquete en la carpeta
en vez de mandarlo.
