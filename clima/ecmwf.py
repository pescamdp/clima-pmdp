"""
Centro Europeo (ECMWF): datos abiertos, licencia CC BY 4.0, en Amazon sin cuenta (bucket ecmwf-forecasts).
  IFS       : modelo físico 0,25°, corridas 00 y 12 UTC, cada 3 h.
  AIFS      : modelo con inteligencia artificial 0,25°, cada 6 h.
  IFS-OLAS  : olas del Centro Europeo (WAM) 0,25°, cada 3 h.
Se bajan solo los campos necesarios pidiendo por rango de bytes (cada archivo trae un índice JSON).
"""
import concurrent.futures as cf
import json

import numpy as np

from . import comun as C

BASE = C.os.environ.get("ECMWF_BASE", "https://ecmwf-forecasts.s3.eu-central-1.amazonaws.com").rstrip("/")
ATM = ["10u", "10v", "2t", "2d", "msl", "tp", "tcc", "10fg", "mucape"]
OLAS = ["swh", "mwd", "pp1d", "shww", "mdww", "mpww", "shts", "mdts", "mpts"]
CFG = {
    "IFS": {"rutas": ["ifs"], "stream": "oper", "pasos": C.PASOS_3H, "horas": [0, 12], "params": ATM},
    "AIFS": {"rutas": ["aifs-single", "aifs"], "stream": "oper", "pasos": C.PASOS_6H, "horas": [0, 6, 12, 18], "params": ATM},
    "IFS-OLAS": {"rutas": ["ifs"], "stream": "wave", "pasos": C.PASOS_3H, "horas": [0, 12], "params": OLAS},
}


def url(c, ruta, stream, paso):
    f, hh = c.strftime("%Y%m%d"), c.hour
    return "%s/%s/%02dz/%s/0p25/%s/%s%02d0000-%dh-%s-fc.grib2" % (BASE, f, hh, ruta, stream, f, hh, paso, stream)


def indice(u):
    t = C.pedir(u[:-6] + ".index")
    if not t:
        return None
    out = {}
    for ln in t.decode("utf-8", "replace").splitlines():
        try:
            x = json.loads(ln)
        except Exception:
            continue
        p = x.get("param")
        if p and p not in out and x.get("levtype", "sfc") == "sfc":
            out[p] = (int(x["_offset"]), int(x["_length"]))
    return out


def disponible(cfg, c):
    for ruta in cfg["rutas"]:
        if C.pedir(url(c, ruta, cfg["stream"], cfg["pasos"][-1])[:-6] + ".index", cabeza=True):
            return ruta
    return None


def correr(modelo, corrida=None):
    cfg = CFG[modelo]
    cands = [C.corrida_dt(corrida)] if corrida else C.ultimas_corridas(cfg["horas"], n=4, demora_min=5)
    c, ruta = None, None
    for x in cands:
        ruta = disponible(cfg, x)
        if ruta:
            c = x
            break
    if not c:
        C.log(modelo, ": no hay una corrida completa publicada.")
        return False
    corr = c.strftime("%Y%m%d%H")
    if not corrida and C.ya_esta(modelo, corr):
        C.log(modelo, corr, "ya estaba en el worker; nada que hacer.")
        return True
    C.log(modelo, "corrida", corr, "carpeta", ruta)

    def paso(fh):
        u = url(c, ruta, cfg["stream"], fh)
        idx = indice(u) or {}
        res = {}
        for p in cfg["params"]:
            if p in idx:
                o, n = idx[p]
                b = C.pedir(u, (o, o + n - 1))
                if b:
                    res[p] = C.leer_grib(b)
        return fh, res

    campos = {}
    with cf.ThreadPoolExecutor(max_workers=8) as pool:
        for fh, res in pool.map(paso, cfg["pasos"]):
            campos[fh] = res
    pasos = [fh for fh in cfg["pasos"] if campos.get(fh)]
    if len(pasos) < len(cfg["pasos"]) * 0.8:
        C.log(modelo, ": faltan pasos (%d de %d); no se manda." % (len(pasos), len(cfg["pasos"])))
        return False
    ref = next(iter(campos[pasos[-1]].values()))
    lats, lons = ref.lats, ref.lons
    vistos = sorted({p for fh in pasos for p in campos[fh]})
    C.log(modelo, ": pasos", len(pasos), "· variables", vistos)

    def serie(p, conv=lambda a: a):
        return np.stack([conv(campos[fh][p].v) if p in campos[fh] else np.full((len(lats), len(lons)), np.nan, "float32") for fh in pasos])

    datos = {}
    if cfg["stream"] == "wave":
        mapa = {"swh": "hs", "mwd": "dir", "pp1d": "tp", "shww": "hs_mv", "mdww": "dir_mv", "mpww": "tp_mv", "shts": "hs_sw", "mdts": "dir_sw", "mpts": "tp_sw"}
        for p, k in mapa.items():
            if p in vistos:
                datos[k] = serie(p)
    else:
        if "10u" in vistos:
            datos["u"], datos["v"] = serie("10u"), serie("10v")
        if "2t" in vistos:
            datos["t"] = serie("2t", lambda a: a - 273.15)
        if "2d" in vistos:
            datos["td"] = serie("2d", lambda a: a - 273.15)
        if "msl" in vistos:
            datos["p"] = serie("msl", lambda a: a / 100.0)
        if "10fg" in vistos:
            datos["raf"] = serie("10fg")
        if "tcc" in vistos:
            datos["nub"] = serie("tcc", lambda a: np.where(a <= 1.0001, a * 100.0, a))
        if "mucape" in vistos:
            datos["cape"] = serie("mucape")
        if "tp" in vistos:   # metros acumulados desde el inicio -> mm por hora de cada tramo
            acum = [campos[fh]["tp"].v * 1000.0 if "tp" in campos[fh] else None for fh in pasos]
            tz = C.tasas(acum, pasos)
            datos["pp"] = np.stack([x if x is not None else np.full((len(lats), len(lons)), np.nan) for x in tz])
    pasos_ts = [C.ts(c) + fh * 3600 for fh in pasos]
    paq = C.armar_paquete(modelo, corr, pasos_ts, lats, lons, datos, {"fuente": "ECMWF (CC BY 4.0)"})
    C.log(modelo, ": paquete de %.1f MB" % (len(paq) / 1e6))
    return C.enviar(modelo, corr, paq)
