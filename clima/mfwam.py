"""
MF-OLAS: MFWAM, el modelo de olas de Météo-France, a 1/12° (unos 9 km), del Copernicus Marine Service
(producto GLOBAL_ANALYSISFORECAST_WAV_001_027). Es gratis pero pide una cuenta de Copernicus Marine.

Solo corre si en el repositorio están los secretos COPERNICUSMARINE_SERVICE_USERNAME y COPERNICUSMARINE_SERVICE_PASSWORD
(los carga Eugenio en GitHub; acá no se escriben nunca). Sin ellos, se saltea sin error.
Se baja solo el recorte de la Argentina y el mar, de las próximas 72 horas cada 3 horas, con la herramienta oficial
copernicusmarine. Con la misma cuenta se baja también la temperatura del agua en superficie (modelo del océano de
Copernicus, GLOBAL_ANALYSISFORECAST_PHY_001_024), que va en el mismo paquete. Licencia: Copernicus Marine Service (citar "E.U. Copernicus Marine Service Information").
"""
import datetime as dt
import os
import tempfile

import numpy as np

from . import comun as C

DATASET = os.environ.get("MFWAM_DATASET", "cmems_mod_glo_wav_anfc_0.083deg_PT3H-i")
# temperatura del agua (23/12): el modelo del océano de Copernicus (Mercator), campos de superficie cada hora, 1/12°
DATASET_AGUA = os.environ.get("MFWAM_DATASET_AGUA", "cmems_mod_glo_phy_anfc_0.083deg_PT1H-m")
# variable de Copernicus -> clave del paquete (mismo formato que las otras olas)
VARS = {"VHM0": "hs", "VTPK": "tp", "VMDR": "dir",                       # total: altura, período pico, dirección media
        "VHM0_WW": "hs_mv", "VTM01_WW": "tp_mv", "VMDR_WW": "dir_mv",    # mar de viento
        "VHM0_SW1": "hs_sw", "VTM01_SW1": "tp_sw", "VMDR_SW1": "dir_sw"}  # mar de fondo principal


def bajar_agua(cm, Dataset, num2date, usuario, clave, c, fin, lats, lons, tiempos):
    """thetao en superficie, llevado a la grilla y a los pasos de las olas (las dos son de 1/12°)."""
    D, m = C.DOMINIO, 0.5
    with tempfile.TemporaryDirectory() as td:
        cm.subset(dataset_id=DATASET_AGUA, variables=["thetao"],
                  minimum_longitude=D["lon0"] - m, maximum_longitude=D["lon1"] + m,
                  minimum_latitude=D["lat0"] - m, maximum_latitude=D["lat1"] + m,
                  start_datetime=c.strftime("%Y-%m-%dT%H:%M:%S"), end_datetime=fin.strftime("%Y-%m-%dT%H:%M:%S"),
                  output_directory=td, output_filename="agua.nc", username=usuario, password=clave)
        hay = os.listdir(td)
        if not hay:
            return None
        with Dataset(os.path.join(td, "agua.nc" if "agua.nc" in hay else hay[0])) as nc:
            nl = next(n for n in ("latitude", "lat") if n in nc.variables)
            no = next(n for n in ("longitude", "lon") if n in nc.variables)
            la, lo = np.array(nc.variables[nl][:], "float64"), np.array(nc.variables[no][:], "float64")
            tv = nc.variables["time"]
            ts = [C.ts(dt.datetime(x.year, x.month, x.day, x.hour, x.minute, tzinfo=dt.timezone.utc))
                  for x in num2date(tv[:], tv.units, getattr(tv, "calendar", "standard"))]
            a = np.ma.filled(np.ma.masked_invalid(nc.variables["thetao"][:].astype("float64")), np.nan)
    if a.ndim == 4:
        a = a[:, 0]
    il, io = np.argsort(la), np.argsort(lo)
    la, lo, a = la[il], lo[io], a[:, il][:, :, io]
    # misma grilla que las olas, punto más cercano (a lo sumo media celda)
    iy = np.abs(la[None, :] - lats[:, None]).argmin(axis=1)
    ix = np.abs(lo[None, :] - lons[:, None]).argmin(axis=1)
    lejos = (np.abs(la[iy] - lats)[:, None] > 0.05) | (np.abs(lo[ix] - lons)[None, :] > 0.05)
    idx = {t: i for i, t in enumerate(ts)}
    out = []
    for t in tiempos:
        # campos de media horaria: se toma la hora de ese paso o la más cercana dentro de 2 horas
        i = idx.get(t)
        if i is None:
            cerca = [k for k in idx if abs(k - t) <= 7200]
            i = idx[min(cerca, key=lambda k: abs(k - t))] if cerca else None
        if i is None:
            out.append(np.full((len(lats), len(lons)), np.nan))
            continue
        v = a[i][np.ix_(iy, ix)]
        v[lejos] = np.nan
        out.append(v)
    out = np.stack(out)
    return out if np.isfinite(out).any() else None


def correr(modelo="MF-OLAS", corrida=None):
    usuario = os.environ.get("COPERNICUSMARINE_SERVICE_USERNAME", "").strip()
    clave = os.environ.get("COPERNICUSMARINE_SERVICE_PASSWORD", "").strip()
    if not usuario or not clave:
        C.log(modelo, ": no están los secretos de Copernicus Marine; se saltea (no es un error).")
        return True
    try:
        import copernicusmarine as cm
        from netCDF4 import Dataset, num2date
    except ImportError as e:
        C.log(modelo, ": falta una biblioteca:", e)
        return False
    if corrida:
        c = C.corrida_dt(corrida)
    else:   # el pronóstico se renueva dos veces por día: se toma como "corrida" la última hora 00 o 12 UTC
        a = dt.datetime.now(dt.timezone.utc)
        c = a.replace(hour=0 if a.hour < 12 else 12, minute=0, second=0, microsecond=0)
    corr = c.strftime("%Y%m%d%H")
    if not corrida and C.ya_esta(modelo, corr):
        C.log(modelo, corr, "ya estaba en el worker; nada que hacer.")
        return True
    D, m = C.DOMINIO, 0.5
    fin = c + dt.timedelta(hours=C.PASOS_3H[-1])
    C.log(modelo, "corrida", corr, "· dataset", DATASET)
    with tempfile.TemporaryDirectory() as td:
        try:
            cm.subset(dataset_id=DATASET, variables=list(VARS),
                      minimum_longitude=D["lon0"] - m, maximum_longitude=D["lon1"] + m,
                      minimum_latitude=D["lat0"] - m, maximum_latitude=D["lat1"] + m,
                      start_datetime=c.strftime("%Y-%m-%dT%H:%M:%S"), end_datetime=fin.strftime("%Y-%m-%dT%H:%M:%S"),
                      output_directory=td, output_filename="mfwam.nc", username=usuario, password=clave)
        except Exception as e:
            C.log(modelo, ": Copernicus no entregó el recorte:", str(e)[:300])
            return False
        ruta = os.path.join(td, "mfwam.nc")
        if not os.path.exists(ruta):
            hay = os.listdir(td)
            if not hay:
                C.log(modelo, ": no se generó el archivo.")
                return False
            ruta = os.path.join(td, hay[0])
        with Dataset(ruta) as nc:
            nl = next(n for n in ("latitude", "lat") if n in nc.variables)
            no = next(n for n in ("longitude", "lon") if n in nc.variables)
            lats, lons = np.array(nc.variables[nl][:], "float64"), np.array(nc.variables[no][:], "float64")
            tv = nc.variables["time"]
            tiempos = [C.ts(dt.datetime(x.year, x.month, x.day, x.hour, x.minute, tzinfo=dt.timezone.utc))
                       for x in num2date(tv[:], tv.units, getattr(tv, "calendar", "standard"))]
            il, io = np.argsort(lats), np.argsort(lons)
            lats, lons = lats[il], lons[io]
            datos = {}
            for v, k in VARS.items():
                if v not in nc.variables:
                    C.log(modelo, ": no vino la variable", v)
                    continue
                a = np.ma.filled(np.ma.masked_invalid(nc.variables[v][:].astype("float64")), np.nan)
                if a.ndim == 4:   # (tiempo, profundidad, lat, lon)
                    a = a[:, 0]
                datos[k] = a[:, il][:, :, io]
    if "hs" not in datos:
        C.log(modelo, ": no vino la altura de ola; no se manda.")
        return False
    # temperatura del agua: si no llega, el paquete sale igual con las olas
    try:
        agua = bajar_agua(cm, Dataset, num2date, usuario, clave, c, fin, lats, lons, tiempos)
        if agua is not None:
            datos["agua"] = agua
            C.log(modelo, ": temperatura del agua incluida.")
    except Exception as e:
        C.log(modelo, ": sin temperatura del agua:", str(e)[:300])
    # solo los pasos de cada 3 horas que usa la app (por si el recorte trae más)
    quiero = {C.ts(c) + h * 3600 for h in C.PASOS_3H}
    sel = [i for i, t in enumerate(tiempos) if t in quiero]
    if len(sel) < len(C.PASOS_3H) * 0.8:
        C.log(modelo, ": llegaron %d pasos de %d; no se manda." % (len(sel), len(C.PASOS_3H)))
        return False
    for k in list(datos):
        datos[k] = datos[k][sel]
    pasos_ts = [tiempos[i] for i in sel]
    paq = C.armar_paquete(modelo, corr, pasos_ts, lats, lons, datos, {"fuente": "E.U. Copernicus Marine Service Information (MFWAM, Météo-France)"})
    C.log(modelo, ": paquete de %.1f MB" % (len(paq) / 1e6))
    return C.enviar(modelo, corr, paq)
