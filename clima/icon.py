"""
ICON (servicio meteorológico de Alemania, DWD): datos abiertos sin registro, licencia CC BY 4.0
("Fuente: Deutscher Wetterdienst"). Global de 13 km en grilla de triángulos (icosaédrica): se pasa a una grilla común
de 0,125° tomando, para cada punto, la celda del ICON más cercana. Corridas 00/06/12/18, cada hora hasta 78 h.
Cada variable y cada paso vienen en un archivo propio comprimido (.grib2.bz2) del mundo entero.
"""
import bz2
import concurrent.futures as cf

import numpy as np

from . import comun as C

BASE = C.os.environ.get("ICON_BASE", "https://opendata.dwd.de/weather/nwp/icon/grib").rstrip("/")
HORAS = [0, 6, 12, 18]
# variable del DWD -> clave del paquete
VARS = {"u_10m": "u", "v_10m": "v", "vmax_10m": "raf", "t_2m": "t", "td_2m": "td", "pmsl": "p",
        "tot_prec": "pp", "clct": "nub", "cape_ml": "cape"}
D = 0.125


def url(c, var, fh=None, invariante=False):
    corr, hh = c.strftime("%Y%m%d%H"), c.strftime("%H")
    if invariante:
        return "%s/%s/%s/icon_global_icosahedral_time-invariant_%s_%s.grib2.bz2" % (BASE, hh, var, corr, var.upper())
    return "%s/%s/%s/icon_global_icosahedral_single-level_%s_%03d_%s.grib2.bz2" % (BASE, hh, var, corr, fh, var.upper())


def valores(b):
    import eccodes as ec
    h = ec.codes_new_from_message(bz2.decompress(b))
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


def correr(modelo="ICON", corrida=None):
    from scipy.spatial import cKDTree
    pasos = C.PASOS
    cands = [C.corrida_dt(corrida)] if corrida else C.ultimas_corridas(HORAS, n=4, demora_min=4)
    c = None
    for x in cands:
        if C.pedir(url(x, "t_2m", pasos[-1]), cabeza=True):
            c = x
            break
    if not c:
        C.log("ICON: no hay una corrida completa publicada (el DWD guarda solo las últimas 24 h).")
        return False
    corr = c.strftime("%Y%m%d%H")
    if not corrida and C.ya_esta(modelo, corr):
        C.log(modelo, corr, "ya estaba en el worker; nada que hacer.")
        return True
    C.log("ICON corrida", corr)
    bla, blo = C.pedir(url(c, "clat", invariante=True)), C.pedir(url(c, "clon", invariante=True))
    if not bla or not blo:
        C.log("ICON: no se pudieron bajar las coordenadas de la grilla.")
        return False
    la = valores(bla).astype("float64")
    lo = valores(blo).astype("float64")
    if np.nanmax(np.abs(la)) <= 3.2:          # vienen en radianes
        la, lo = np.degrees(la), np.degrees(lo)
    lo = ((lo + 180.0) % 360.0) - 180.0
    dom = C.DOMINIO
    sel = np.where((la > dom["lat0"] - 1) & (la < dom["lat1"] + 1) & (lo > dom["lon0"] - 1) & (lo < dom["lon1"] + 1))[0]
    lats = np.arange(dom["lat0"], dom["lat1"] + D / 2, D)
    lons = np.arange(dom["lon0"], dom["lon1"] + D / 2, D)
    LA, LO = np.meshgrid(lats, lons, indexing="ij")

    def xyz(a, b):
        a, b = np.radians(a), np.radians(b)
        return np.stack([np.cos(a) * np.cos(b), np.cos(a) * np.sin(b), np.sin(a)], axis=-1)
    arbol = cKDTree(xyz(la[sel], lo[sel]))
    dist, idx = arbol.query(xyz(LA.ravel(), LO.ravel()))
    origen = sel[idx]
    lejos = dist * 6371.0 > 20.0               # sin celda del ICON a menos de 20 km
    C.log("ICON: celdas en la zona", len(sel), "· grilla común", LA.shape)

    def tarea(par):
        var, fh = par
        b = C.pedir(url(c, var, fh))
        if not b:
            return var, fh, None
        v = valores(b)[origen].reshape(LA.shape)
        v[lejos.reshape(LA.shape)] = np.nan
        return var, fh, v

    R = {}
    trabajos = [(v, fh) for v in VARS for fh in pasos]
    with cf.ThreadPoolExecutor(max_workers=12) as pool:
        for var, fh, v in pool.map(tarea, trabajos):
            if v is not None:
                R[(var, fh)] = v
    ok = [fh for fh in pasos if (("u_10m", fh) in R and ("t_2m", fh) in R)]
    C.log("ICON: archivos leídos", len(R), "de", len(trabajos), "· pasos completos", len(ok))
    if len(ok) < len(pasos) * 0.8:
        C.log("ICON: faltan demasiados pasos; no se manda.")
        return False
    vacio = np.full(LA.shape, np.nan, "float32")
    datos = {}
    for var, k in VARS.items():
        if not any((var, fh) in R for fh in ok):
            continue
        if var == "tot_prec":                   # mm acumulados desde el inicio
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
