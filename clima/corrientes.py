"""Corrientes del mar para el mapa de la app Pesca Mar del Plata (28/12).

Baja de Copernicus Marine la corriente de la superficie total, hora por hora, desde la hora anterior hasta 48 horas
adelante, en la misma zona que el satélite del mar (de 56° S a 30° S y de 70° O a 40° O), cada 1/12° (unos 9 km):
  conjunto cmems_mod_glo_phy_anfc_merged-uv_PT1H-i (SMOC), variables utotal y vtotal
  = la corriente general + la que empujan las olas + la de la marea (lo que arrastra algo que flota).

Cada hora queda como un archivo h/<hora unix>.bin: una grilla de norte a sur y de oeste a este, con u (hacia el este) y
v (hacia el norte) en un byte con signo cada una, en pasos de 2 cm/s (-128 = tierra o sin dato), comprimida con zlib.
Más indice.json (corrida, bordes, tamaño, escala, horas), y para la tarjeta del lugar (28/12):
  z/<fila>_<columna>.bin: cada zona de 24×24 celdas (2°) con todas las horas juntas ([hora][u,v][fila][columna], mismos
    bytes), así el worker lee una sola zona para dar la corriente de un lugar hora por hora (las zonas de pura tierra no van);
  media.bin: la corriente media de las próximas 24 horas (u y v, igual que una hora): sin el ir y venir de la marea, sirve
    para reconocer la corriente de Malvinas (fría, hacia el norte) y la de Brasil (cálida, hacia el sur). La tarea .github/workflows/corrientes.yml publica la carpeta en
la rama «corrientes-datos» de este repositorio (reemplazándola entera), y el worker pizarron-api la lee de ahí.

Usa los secretos COPERNICUSMARINE_SERVICE_USERNAME / PASSWORD del repositorio (los mismos de las olas MF-OLAS).
Para probar con un archivo propio: CORR_FALSO=archivo.nc. Carpeta de salida: CORR_SALIDA (por defecto salida-corrientes).
"""
import datetime as dt
import json
import math
import os
import sys
import time
import zlib

import numpy as np

DS = "cmems_mod_glo_phy_anfc_merged-uv_PT1H-i"
SUR, NORTE, OESTE, ESTE = -56.0, -30.0, -70.0, -40.0
HORAS = 48
ESCALA = 0.02            # m/s por unidad: de -2,54 a 2,54 m/s (más que eso se recorta)
FALSO = os.environ.get("CORR_FALSO", "")
SALIDA = os.environ.get("CORR_SALIDA", "salida-corrientes")
# puntos para revisar en el registro que los valores tengan sentido
CONTROL = [("Mar del Plata, 5 km mar adentro", -38.03, -57.47), ("Necochea", -38.62, -58.70), ("San Clemente", -36.35, -56.62),
           ("Golfo San Matías", -41.5, -64.5), ("Corriente de Malvinas", -45.0, -59.5)]


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def abrir(desde, hasta):
    if FALSO:
        import xarray as xr
        return xr.open_dataset(FALSO)
    import copernicusmarine as cm
    return cm.open_dataset(dataset_id=DS, variables=["utotal", "vtotal"], minimum_latitude=SUR, maximum_latitude=NORTE,
                           minimum_longitude=OESTE, maximum_longitude=ESTE, start_datetime=desde, end_datetime=hasta,
                           minimum_depth=0, maximum_depth=1)


def main():
    if not FALSO and not (os.environ.get("COPERNICUSMARINE_SERVICE_USERNAME") and os.environ.get("COPERNICUSMARINE_SERVICE_PASSWORD")):
        log("Faltan las claves COPERNICUSMARINE_SERVICE_USERNAME / PASSWORD en GitHub.")
        sys.exit(1)
    ahora = dt.datetime.now(dt.timezone.utc).replace(minute=0, second=0, microsecond=0)
    desde, hasta = ahora - dt.timedelta(hours=1), ahora + dt.timedelta(hours=HORAS)
    log("Copernicus corrientes: de", desde, "a", hasta, "UTC")
    ds = abrir(desde, hasta)
    u, v = ds["utotal"], ds["vtotal"]
    if "depth" in u.dims:
        u, v = u.isel(depth=0), v.isel(depth=0)
    lat = np.asarray(ds["latitude"].values, dtype="float64")
    lon = np.asarray(ds["longitude"].values, dtype="float64")
    tiempos = [int(np.datetime64(t, "s").astype("int64")) for t in ds["time"].values]
    U = np.asarray(u.values, dtype="float32")
    V = np.asarray(v.values, dtype="float32")
    if lat[0] < lat[-1]:                 # de norte a sur
        lat, U, V = lat[::-1], U[:, ::-1, :], V[:, ::-1, :]
    h, w = len(lat), len(lon)
    d_la, d_lo = abs(float(lat[1] - lat[0])), abs(float(lon[1] - lon[0]))
    bordes = [round(float(lat[-1]) - d_la / 2, 5), round(float(lon[0]) - d_lo / 2, 5), round(float(lat[0]) + d_la / 2, 5), round(float(lon[-1]) + d_lo / 2, 5)]
    mar = np.isfinite(U[0]) & np.isfinite(V[0])
    rap = np.hypot(U, V)
    log("Grilla %d x %d (cada %.4f°), %d horas, %.0f%% de agua; corriente más fuerte %.2f m/s (%.1f km/h), mediana %.2f m/s"
        % (w, h, d_la, len(tiempos), 100 * mar.mean(), float(np.nanmax(rap)), float(np.nanmax(rap)) * 3.6, float(np.nanmedian(rap))))
    recortes = float((rap > 127 * ESCALA).sum()) / max(1, np.isfinite(rap).sum())
    if recortes:
        log("Celdas que pasan de %.2f m/s (se recortan): %.3f%%" % (127 * ESCALA, 100 * recortes))
    for nom, la, lo in CONTROL:
        j, i = int(np.abs(lat - la).argmin()), int(np.abs(lon - lo).argmin())
        if not np.isfinite(U[0, j, i]):
            log("  %s: tierra o sin dato en esa celda" % nom)
            continue
        txt = []
        for k in range(0, len(tiempos), 6):
            vel = math.hypot(U[k, j, i], V[k, j, i]) * 3.6
            rumbo = (math.degrees(math.atan2(U[k, j, i], V[k, j, i])) + 360) % 360
            txt.append("%s %.1f km/h hacia %03.0f°" % (dt.datetime.fromtimestamp(tiempos[k] - 3 * 3600, dt.timezone.utc).strftime("%d %Hh"), vel, rumbo))
        log("  %s: %s" % (nom, " · ".join(txt)))

    def q8(a):
        return np.where(np.isfinite(a), np.clip(np.round(a / ESCALA), -127, 127), -128).astype("int8")

    def cuadro(k):
        return zlib.compress(q8(U[k]).tobytes() + q8(V[k]).tobytes(), 9)

    corrida = ahora.strftime("%Y%m%d%H")
    os.makedirs(os.path.join(SALIDA, "h"), exist_ok=True)
    tam = 0
    for k, t in enumerate(tiempos):
        z = cuadro(k); tam += len(z)
        with open(os.path.join(SALIDA, "h", "%d.bin" % t), "wb") as f:
            f.write(z)
    # zonas de 24×24 celdas con todas las horas (para la corriente de un lugar, hora por hora)
    ZONA = 24
    QU = q8(U); QV = q8(V)
    os.makedirs(os.path.join(SALIDA, "z"), exist_ok=True)
    nz = tz = 0
    for J in range(0, h, ZONA):
        for I in range(0, w, ZONA):
            bu, bv = QU[:, J:J + ZONA, I:I + ZONA], QV[:, J:J + ZONA, I:I + ZONA]
            if (bu == -128).all():
                continue
            z = zlib.compress(np.stack([bu, bv], axis=1).tobytes(), 9); tz += len(z); nz += 1
            with open(os.path.join(SALIDA, "z", "%d_%d.bin" % (J // ZONA, I // ZONA)), "wb") as f:
                f.write(z)
    # corriente media de las próximas 24 horas (sin la marea)
    k0 = next((k for k, t in enumerate(tiempos) if t >= int(time.time()) - 1800), 0)
    k1 = min(len(tiempos), k0 + 24)
    with np.errstate(invalid="ignore"):
        UM, VM = np.nanmean(U[k0:k1], axis=0), np.nanmean(V[k0:k1], axis=0)
    with open(os.path.join(SALIDA, "media.bin"), "wb") as f:
        f.write(zlib.compress(q8(UM).tobytes() + q8(VM).tobytes(), 9))
    log("Zonas: %d (%d KB); corriente media de %d horas desde la hora %d" % (nz, tz // 1024, k1 - k0, k0))
    with open(os.path.join(SALIDA, "indice.json"), "w") as f:
        json.dump({"corrida": corrida, "b": bordes, "w": w, "h": h, "escala": ESCALA, "horas": tiempos, "zona": ZONA,
                   "media": {"desde": tiempos[k0], "horas": k1 - k0},
                   "llego": int(time.time()), "fuente": "Copernicus Marine (SMOC): corriente total de la superficie"}, f, separators=(",", ":"))
    if len(tiempos) < 24:
        log("Llegaron solo %d horas: no se publica" % len(tiempos))
        sys.exit(1)
    log("Listas %d horas (%d KB comprimidas) en %s/" % (len(tiempos), tam // 1024, SALIDA))

if __name__ == "__main__":
    main()
