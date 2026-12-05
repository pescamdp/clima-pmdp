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

# Los mismos archivos están en varios lugares: si uno falla, se prueba el siguiente.
BASES = [x.rstrip("/") for x in C.os.environ.get("ECMWF_BASE", "https://ecmwf-forecasts.s3.eu-central-1.amazonaws.com|"
         "https://storage.googleapis.com/ecmwf-open-data|https://data.ecmwf.int/forecasts").split("|") if x.strip()]
ATM = ["10u", "10v", "2t", "2d", "msl", "tp", "tcc", "10fg", "10fg3", "mucape"]
OLAS = ["swh", "mwd", "pp1d", "shww", "mdww", "mpww", "shts", "mdts", "mpts"]
CFG = {
    # La lluvia (tp) del IFS viene en metros; la del AIFS, en kg/m² (que ya son milímetros).
    "IFS": {"rutas": ["ifs"], "stream": "oper", "pasos": C.PASOS_3H, "horas": [0, 12], "params": ATM, "tp_metros": True},
    "AIFS": {"rutas": ["aifs-single", "aifs"], "stream": "oper", "pasos": C.PASOS_6H, "horas": [0, 6, 12, 18], "params": ATM, "tp_metros": False},
    "IFS-OLAS": {"rutas": ["ifs"], "stream": "wave", "pasos": C.PASOS_3H, "horas": [0, 12], "params": OLAS},
}


def url(c, ruta, stream, paso, base=None):
    f, hh = c.strftime("%Y%m%d"), c.hour
    return "%s/%s/%02dz/%s/0p25/%s/%s%02d0000-%dh-%s-fc.grib2" % (base or BASES[0], f, hh, ruta, stream, f, hh, paso, stream)


def pedir(c, ruta, stream, paso, sufijo="grib2", rango=None, cabeza=False, motivos=None):
    """Pide el archivo (o un pedazo) probando cada copia hasta que una responda."""
    for base in BASES:
        u = url(c, ruta, stream, paso, base)[:-6] + "." + sufijo
        r = C.pedir(u, rango, cabeza=cabeza, intentos=2, espera=60, motivos=motivos)
        if r:
            return r
    return None


def indice(c, ruta, stream, paso, motivos=None):
    t = pedir(c, ruta, stream, paso, "index", motivos=motivos)
    if not t:
        return None
    out = {}
    for ln in t.decode("utf-8", "replace").splitlines():
        try:
            x = json.loads(ln)
        except Exception:
            continue
        p = x.get("param")
        if p and p not in out and x.get("levtype", "sfc") in ("sfc", "hl", "") and "_offset" in x and "_length" in x:
            out[p] = (int(x["_offset"]), int(x["_length"]))
    return out


def disponible(cfg, c):
    for ruta in cfg["rutas"]:
        if pedir(c, ruta, cfg["stream"], cfg["pasos"][-1], "index", cabeza=True):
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

    motivos, vistos_idx = [], set()

    def paso(fh):
        idx = indice(c, ruta, cfg["stream"], fh, motivos)
        if idx is None:
            motivos.append("sin índice del paso %d" % fh)
            return fh, {}
        vistos_idx.update(idx.keys())
        res = {}
        for p in cfg["params"]:
            if p in idx:
                o, n = idx[p]
                b = pedir(c, ruta, cfg["stream"], fh, rango=(o, o + n - 1), motivos=motivos)
                g = C.leer_grib(b) if b and len(b) == n else None
                if g is not None:
                    res["10fg" if p == "10fg3" else p] = g
                elif b:
                    motivos.append("%s paso %d: llegaron %d bytes de %d" % (p, fh, len(b), n))
        return fh, res

    campos = {}
    with cf.ThreadPoolExecutor(max_workers=6) as pool:
        for fh, res in pool.map(paso, cfg["pasos"]):
            campos[fh] = res
    pasos = [fh for fh in cfg["pasos"] if campos.get(fh)]
    if len(pasos) < len(cfg["pasos"]) * 0.8:
        C.log(modelo, ": faltan pasos (%d de %d); no se manda." % (len(pasos), len(cfg["pasos"])))
        C.log(modelo, ": pasos que sí llegaron", pasos, "· variables en el índice", sorted(vistos_idx)[:40])
        C.log(modelo, ": motivos (muestra)", sorted(set(motivos))[:15])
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
        if "tp" in vistos:   # acumulado desde el inicio (metros en el IFS, mm en el AIFS) -> mm por hora de cada tramo
            fac = 1000.0 if cfg.get("tp_metros", True) else 1.0
            acum = [campos[fh]["tp"].v * fac if "tp" in campos[fh] else None for fh in pasos]
            # Control de unidad: en todo el pronóstico no llueven 3000 mm en ningún lado, ni menos de medio milímetro en toda la región.
            fin = next((a for a in reversed(acum) if a is not None), None)
            tope = float(np.nanmax(fin)) if fin is not None and np.isfinite(fin).any() else None
            if tope is not None and tope > 3000:
                C.log(modelo, ": la lluvia acumulada da %.0f mm; venía en mm y no en metros, se corrige." % tope)
                acum = [a / 1000.0 if a is not None else None for a in acum]
            elif tope is not None and fac == 1.0 and tope < 0.5:
                C.log(modelo, ": la lluvia acumulada da %.4f; venía en metros y no en mm, se corrige." % tope)
                acum = [a * 1000.0 if a is not None else None for a in acum]
            tz = C.tasas(acum, pasos)
            datos["pp"] = np.stack([x if x is not None else np.full((len(lats), len(lons)), np.nan) for x in tz])
    pasos_ts = [C.ts(c) + fh * 3600 for fh in pasos]
    # pp_mm: marca de que la lluvia ya va en la unidad correcta (el worker descarta la lluvia de paquetes del AIFS sin esta marca).
    paq = C.armar_paquete(modelo, corr, pasos_ts, lats, lons, datos, {"fuente": "ECMWF (CC BY 4.0)", "pp_mm": 1})
    C.log(modelo, ": paquete de %.1f MB" % (len(paq) / 1e6))
    return C.enviar(modelo, corr, paq)
