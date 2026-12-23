"""
MF-OLAS: MFWAM, el modelo de olas de Météo-France, a 1/12° (unos 9 km), del Copernicus Marine Service
(producto GLOBAL_ANALYSISFORECAST_WAV_001_027). Es gratis pero pide una cuenta de Copernicus Marine.

Solo corre si en el repositorio están los secretos COPERNICUSMARINE_SERVICE_USERNAME y COPERNICUSMARINE_SERVICE_PASSWORD
(los carga Eugenio en GitHub; acá no se escriben nunca). Sin ellos, se saltea sin error.
Se baja solo el recorte de la Argentina y el mar, de las próximas 72 horas cada 3 horas, con la herramienta oficial
copernicusmarine. Licencia: Copernicus Marine Service (citar "E.U. Copernicus Marine Service Information").
"""
import datetime as dt
import os
import tempfile

import numpy as np

from . import comun as C

DATASET = os.environ.get("MFWAM_DATASET", "cmems_mod_glo_wav_anfc_0.083deg_PT3H-i")
# variable de Copernicus -> clave del paquete (mismo formato que las otras olas)
VARS = {"VHM0": "hs", "VTPK": "tp", "VMDR": "dir",                       # total: altura, período pico, dirección media
        "VHM0_WW": "hs_mv", "VTM01_WW": "tp_mv", "VMDR_WW": "dir_mv",    # mar de viento
        "VHM0_SW1": "hs_sw", "VTM01_SW1": "tp_sw", "VMDR_SW1": "dir_sw"}  # mar de fondo principal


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
