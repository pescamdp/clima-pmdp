"""
ICON (servicio meteorológico de Alemania, DWD): datos abiertos sin registro, licencia CC BY 4.0
("Fuente: Deutscher Wetterdienst"). Global de 13 km en grilla de triángulos (icosaédrica): se pasa a una grilla común
de 0,125° tomando, para cada punto, la celda del ICON más cercana. Corridas 00/06/12/18, cada hora hasta 78 h.
Desde diciembre de 2026 el DWD publica con la estructura nueva ("v1"): un archivo GRIB2 por variable y paso,
https://opendata.dwd.de/weather/nwp/v1/m/icon/p/T_2M/r/2026-12-04T06%3A00/s/PT072H00M.grib2
"""
import bz2
import concurrent.futures as cf
import os

import numpy as np

from . import comun as C

BASE = C.os.environ.get("ICON_BASE", "https://opendata.dwd.de/weather/nwp/v1/m/icon").rstrip("/")
# grilla R3B07 del ICON (la misma siempre): si el DWD no publica las coordenadas, se toman del archivo de grilla oficial
GRILLA_URL = C.os.environ.get("ICON_GRILLA_URL", "http://icon-downloads.mpimet.mpg.de/grids/public/edzw/icon_grid_0026_R03B07_G.nc")
CACHE = os.path.expanduser(C.os.environ.get("CLIMA_CACHE", "~/.cache/clima"))
HORAS = [0, 6, 12, 18]
# variable del DWD -> clave del paquete
VARS = {"U_10M": "u", "V_10M": "v", "VMAX_10M": "raf", "T_2M": "t", "TD_2M": "td", "PMSL": "p",
        "TOT_PREC": "pp", "CLCT": "nub", "CAPE_ML": "cape",
        "CLCL": "nub_b", "CLCM": "nub_m", "CLCH": "nub_a"}   # nubes bajas, medias y altas (23/12)
D = 0.125


def url(c, var, fh):
    return "%s/p/%s/r/%sT%s%%3A00/s/PT%03dH00M.grib2" % (BASE, var, c.strftime("%Y-%m-%d"), c.strftime("%H"), fh)


def valores(b):
    import eccodes as ec
    if b[:3] == b"BZh":
        b = bz2.decompress(b)
    h = ec.codes_new_from_message(b)
    try:
        v = ec.codes_get_values(h).astype("float32")
        try:
            if ec.codes_get(h, "bitmapPresent"):
                v[v == ec.codes_get(h, "missingValue")] = np.nan
        except Exception:
            pass
        return v
    finally:
        ec.codes_release(h)


def coordenadas(c, n_celdas):
    """Latitud y longitud (grados) de las celdas del ICON dentro de la zona. Devuelve (índices, lat, lon) o None."""
    dom = C.DOMINIO
    archivo = os.path.join(CACHE, "icon_celdas_%d_%g_%g_%g_%g.npz" % (n_celdas, dom["lat0"], dom["lat1"], dom["lon0"], dom["lon1"]))
    if os.path.exists(archivo):
        z = np.load(archivo)
        C.log("ICON: coordenadas de la grilla desde la caché")
        return z["sel"], z["la"], z["lo"]
    la = lo = None
    # 1) las coordenadas que publica el DWD con cada corrida (si están)
    for x in [c] + [c - C.dt.timedelta(hours=6 * k) for k in range(1, 4)]:
        bla, blo = C.pedir(url(x, "CLAT", 0), intentos=1), C.pedir(url(x, "CLON", 0), intentos=1)
        if bla and blo:
            la, lo = valores(bla).astype("float64"), valores(blo).astype("float64")
            C.log("ICON: coordenadas del DWD (corrida %s)" % x.strftime("%Y%m%d%H"))
            break
    # 2) el archivo de grilla oficial
    if la is None:
        C.log("ICON: el DWD no publica las coordenadas; se baja el archivo de grilla oficial")
        ruta = "/tmp/icon_grilla.nc"
        if C.bajar_a_archivo(GRILLA_URL, ruta):
            import netCDF4
            with netCDF4.Dataset(ruta) as ds:
                la, lo = np.array(ds.variables["clat"][:], "float64"), np.array(ds.variables["clon"][:], "float64")
            os.remove(ruta)
    if la is None:
        return None
    if len(la) != n_celdas:
        C.log("ICON: la grilla tiene %d celdas y los datos %d; no coinciden" % (len(la), n_celdas))
        return None
    if np.nanmax(np.abs(la)) <= 3.2:          # vienen en radianes
        la, lo = np.degrees(la), np.degrees(lo)
    lo = ((lo + 180.0) % 360.0) - 180.0
    sel = np.where((la > dom["lat0"] - 1) & (la < dom["lat1"] + 1) & (lo > dom["lon0"] - 1) & (lo < dom["lon1"] + 1))[0]
    try:
        os.makedirs(CACHE, exist_ok=True)
        np.savez(archivo, sel=sel.astype("int32"), la=la[sel].astype("float32"), lo=lo[sel].astype("float32"))
    except Exception:
        pass
    return sel, la[sel], lo[sel]


def correr(modelo="ICON", corrida=None):
    from scipy.spatial import cKDTree
    pasos = C.PASOS
    cands = [C.corrida_dt(corrida)] if corrida else C.ultimas_corridas(HORAS, n=4, demora_min=4)
    c = None
    for x in cands:
        if C.pedir(url(x, "T_2M", pasos[-1]), cabeza=True):
            c = x
            break
    if not c:
        C.log("ICON: no hay una corrida completa publicada (el DWD guarda solo las últimas 24 h). Probé:", url(cands[0], "T_2M", pasos[-1]))
        return False
    corr = c.strftime("%Y%m%d%H")
    if not corrida and C.ya_esta(modelo, corr):
        C.log(modelo, corr, "ya estaba en el worker; nada que hacer.")
        return True
    C.log("ICON corrida", corr)
    muestra = C.pedir(url(c, "T_2M", 0))
    if not muestra:
        C.log("ICON: no se pudo bajar el primer archivo.")
        return False
    n_celdas = len(valores(muestra))
    co = coordenadas(c, n_celdas)
    if co is None:
        C.log("ICON: no se pudieron conseguir las coordenadas de la grilla.")
        return False
    sel, la_s, lo_s = co
    dom = C.DOMINIO
    lats = np.arange(dom["lat0"], dom["lat1"] + D / 2, D)
    lons = np.arange(dom["lon0"], dom["lon1"] + D / 2, D)
    LA, LO = np.meshgrid(lats, lons, indexing="ij")

    def xyz(a, b):
        a, b = np.radians(a), np.radians(b)
        return np.stack([np.cos(a) * np.cos(b), np.cos(a) * np.sin(b), np.sin(a)], axis=-1)
    arbol = cKDTree(xyz(la_s.astype("float64"), lo_s.astype("float64")))
    dist, idx = arbol.query(xyz(LA.ravel(), LO.ravel()))
    origen = sel[idx]
    lejos = dist * 6371.0 > 20.0               # sin celda del ICON a menos de 20 km
    C.log("ICON: celdas en la zona", len(sel), "· grilla común", LA.shape)

    def tarea(par):
        var, fh = par
        b = C.pedir(url(c, var, fh))
        if not b:
            return var, fh, None
        v = valores(b)
        if len(v) != n_celdas:
            return var, fh, None
        v = v[origen].reshape(LA.shape)
        v[lejos.reshape(LA.shape)] = np.nan
        return var, fh, v

    R = {}
    trabajos = [(v, fh) for v in VARS for fh in pasos]
    with cf.ThreadPoolExecutor(max_workers=12) as pool:
        for var, fh, v in pool.map(tarea, trabajos):
            if v is not None:
                R[(var, fh)] = v
    ok = [fh for fh in pasos if (("U_10M", fh) in R and ("T_2M", fh) in R)]
    C.log("ICON: archivos leídos", len(R), "de", len(trabajos), "· pasos completos", len(ok))
    if len(ok) < len(pasos) * 0.8:
        C.log("ICON: faltan demasiados pasos; no se manda.")
        return False
    vacio = np.full(LA.shape, np.nan, "float32")
    datos = {}
    for var, k in VARS.items():
        if not any((var, fh) in R for fh in ok):
            continue
        if var == "TOT_PREC":                   # mm acumulados desde el inicio
            tz = C.tasas([R.get((var, fh)) for fh in ok], ok)
            datos["pp"] = np.stack([x if x is not None else vacio for x in tz])
            continue
        a = np.stack([R.get((var, fh), vacio) for fh in ok]).astype("float64")
        if k in ("t", "td"):
            a = a - 273.15
        elif k == "p":
            a = a / 100.0
        datos[k] = a
    paq = C.armar_paquete("ICON", corr, [C.ts(c) + fh * 3600 for fh in ok], lats, lons, datos, {"fuente": "Deutscher Wetterdienst (CC BY 4.0)"})
    C.log("ICON: paquete de %.1f MB" % (len(paq) / 1e6))
    return C.enviar("ICON", corr, paq)
