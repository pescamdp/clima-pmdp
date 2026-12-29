"""
Centro Europeo (ECMWF): datos abiertos, licencia CC BY 4.0, en Amazon sin cuenta (bucket ecmwf-forecasts).
  IFS       : modelo físico a 0,1° (unos 9 km; desde el 20/10/2026 el Centro Europeo lo publica gratis, unas 2 horas
              después que el de 0,25°), corridas 00/06/12/18 UTC, cada 3 h. Con nubes bajas, medias y altas.
              Si el 0,1° no aparece en ninguna de las últimas corridas, se usa el de 0,25° (y se avisa en el registro).
  AIFS      : modelo con inteligencia artificial 0,25° (solo existe a esa resolución), cada 6 h.
  IFS-OLAS  : olas del Centro Europeo (WAM) a 0,1°, cada 3 h (con el mismo respaldo a 0,25°).
Se bajan solo los campos necesarios pidiendo por rango de bytes (cada archivo trae un índice JSON).
A 0,1° cada paso viene partido en dos archivos: superficie ("-sfc", el único que usamos) y niveles de presión ("-pl").
(Para las olas a 0,1° se prueba con "-sfc" y, si no está, sin esa cola.)
Desde el ciclo 50r1 del IFS (13/05/2026) las corridas de 06 y 18 UTC usan los mismos nombres que las de 00 y 12
(oper para la atmósfera y wave para las olas): los viejos scda / scwv ya no existen.
"""
import concurrent.futures as cf
import json

import numpy as np

from . import comun as C

# Los mismos archivos están en varios lugares: si uno falla, se prueba el siguiente.
BASES = [x.rstrip("/") for x in C.os.environ.get("ECMWF_BASE", "https://ecmwf-forecasts.s3.eu-central-1.amazonaws.com|"
         "https://storage.googleapis.com/ecmwf-open-data|https://data.ecmwf.int/forecasts").split("|") if x.strip()]
ATM = ["10u", "10v", "2t", "2d", "msl", "tp", "tcc", "lcc", "mcc", "hcc", "10fg", "10fg3", "mucape", "sp"]
# temperatura en altura (29/12): 925 hPa (unos 750 m) y 850 hPa (unos 1500 m). A 0,25° vienen en el mismo archivo;
# a 0,1°, en el de niveles de presión ("-pl"). Con la presión en superficie (sp) se ve si hay «tapa» y si el viento de arriba baja.
PL = [("t", "925"), ("t", "850"), ("u", "925"), ("v", "925"), ("u", "850"), ("v", "850")]   # + viento en altura (29/12)
OLAS = ["swh", "mwd", "pp1d", "shww", "mdww", "mpww", "shts", "mdts", "mpts"]
CFG = {
    # La lluvia (tp) del IFS viene en metros; la del AIFS, en kg/m² (que ya son milímetros).
    # resol: resoluciones a probar, en orden de preferencia (ECMWF_RESOL=0p25 vuelve al de 25 km)
    "IFS": {"rutas": ["ifs"], "stream": "oper", "pasos": C.PASOS_3H, "horas": [0, 6, 12, 18], "params": ATM, "pl": PL, "tp_metros": True, "resol": ["0p1", "0p25"]},
    "AIFS": {"rutas": ["aifs-single", "aifs"], "stream": "oper", "pasos": C.PASOS_6H, "horas": [0, 6, 12, 18], "params": ATM, "pl": PL, "tp_metros": False, "resol": ["0p25"]},
    "IFS-OLAS": {"rutas": ["ifs"], "stream": "wave", "pasos": C.PASOS_3H, "horas": [0, 6, 12, 18], "params": OLAS, "resol": ["0p1", "0p25"]},
}
if C.os.environ.get("ECMWF_RESOL", "").strip() == "0p25":
    for _k in ("IFS", "IFS-OLAS"):
        CFG[_k]["resol"] = ["0p25"]


def stream_de(cfg, c, ruta):
    """Desde el 13/05/2026 todas las corridas (00, 06, 12 y 18) se llaman oper / wave (antes, las de 06 y 18 eran scda / scwv)."""
    return cfg["stream"]


def colas_de(resol):
    """Cola del nombre del archivo: a 0,1° "-sfc" (superficie); se prueba también sin cola por si las olas no la llevan."""
    return ["-sfc", ""] if resol == "0p1" else [""]


def url(c, ruta, stream, paso, base=None, resol="0p25", cola=None):
    """0,25°: .../ifs/0p25/oper/20261223000000-24h-oper-fc.grib2 · 0,1°: .../ifs/0p1/oper/20261223000000-24h-oper-fc-sfc.grib2"""
    f, hh = c.strftime("%Y%m%d"), c.hour
    if cola is None:
        cola = colas_de(resol)[0]
    return "%s/%s/%02dz/%s/%s/%s/%s%02d0000-%dh-%s-fc%s.grib2" % (base or BASES[0], f, hh, ruta, resol, stream, f, hh, paso, stream, cola)


def pedir(c, ruta, stream, paso, sufijo="grib2", rango=None, cabeza=False, motivos=None, resol="0p25", cola=None):
    """Pide el archivo (o un pedazo) probando cada copia hasta que una responda."""
    for base in BASES:
        u = url(c, ruta, stream, paso, base, resol, cola)[:-6] + "." + sufijo
        r = C.pedir(u, rango, cabeza=cabeza, intentos=2, espera=60, motivos=motivos)
        if r:
            return r
    return None


def indice(c, ruta, stream, paso, motivos=None, resol="0p25", cola=None):
    t = pedir(c, ruta, stream, paso, "index", motivos=motivos, resol=resol, cola=cola)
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
        elif p and x.get("levtype") == "pl" and "_offset" in x and "_length" in x:
            k = "%s@%s" % (p, str(x.get("levelist", "")).strip())
            if k not in out:
                out[k] = (int(x["_offset"]), int(x["_length"]))
    return out


def disponible(cfg, c, resol="0p25"):
    """Devuelve (carpeta, cola) de la primera combinación publicada, o (None, None)."""
    for ruta in cfg["rutas"]:
        for cola in colas_de(resol):
            if pedir(c, ruta, stream_de(cfg, c, ruta), cfg["pasos"][-1], "index", cabeza=True, resol=resol, cola=cola):
                return ruta, cola
    return None, None


def correr(modelo, corrida=None):
    cfg = CFG[modelo]
    cands = [C.corrida_dt(corrida)] if corrida else C.ultimas_corridas(cfg["horas"], n=4, demora_min=5)
    c, ruta, resol, cola = None, None, None, None
    # 1) la corrida más nueva que esté completa en la resolución preferida; 2) si esa resolución no aparece en ninguna, la siguiente.
    #    (El 0,1° sale unas 2 horas después que el 0,25°: mientras tanto se queda la corrida anterior a 0,1°, que ya está en el worker.)
    for rs in cfg["resol"]:
        for x in cands:
            r_, cl = disponible(cfg, x, rs)
            if r_:
                c, ruta, resol, cola = x, r_, rs, cl
                break
        if c:
            break
        if rs != cfg["resol"][-1]:
            C.log(modelo, ": no encontré la resolución", rs, "en las últimas corridas; pruebo la siguiente.")
    if not c:
        C.log(modelo, ": no hay una corrida completa publicada.")
        return False
    corr = c.strftime("%Y%m%d%H")
    if not corrida and C.ya_esta(modelo, corr):
        C.log(modelo, corr, "ya estaba en el worker; nada que hacer.")
        return True
    st = stream_de(cfg, c, ruta)
    C.log(modelo, "corrida", corr, "carpeta", ruta, "resolución", resol, "stream", st, "cola", cola or "(sin cola)")

    motivos, vistos_idx = [], set()

    def paso(fh):
        idx = indice(c, ruta, st, fh, motivos, resol, cola)
        if idx is None:
            motivos.append("sin índice del paso %d" % fh)
            return fh, {}
        vistos_idx.update(idx.keys())
        res = {}
        for p in cfg["params"]:
            if p in idx:
                o, n = idx[p]
                b = pedir(c, ruta, st, fh, rango=(o, o + n - 1), motivos=motivos, resol=resol, cola=cola)
                g = C.leer_grib(b) if b and len(b) == n else None
                if g is not None:
                    res["10fg" if p == "10fg3" else p] = g
                elif b:
                    motivos.append("%s paso %d: llegaron %d bytes de %d" % (p, fh, len(b), n))
        pl = cfg.get("pl") or []
        if pl:
            claves = ["%s@%s" % x for x in pl]
            fuente_pl, idx_pl = cola, idx
            if not any(k in idx for k in claves) and resol == "0p1":
                fuente_pl = "-pl"
                idx_pl = indice(c, ruta, st, fh, None, resol, fuente_pl) or {}
            for k in claves:
                if k not in idx_pl:
                    continue
                o, n = idx_pl[k]
                b = pedir(c, ruta, st, fh, rango=(o, o + n - 1), motivos=motivos, resol=resol, cola=fuente_pl)
                g = C.leer_grib(b) if b and len(b) == n else None
                # solo si viene en la misma grilla que la superficie (si no, no se puede apilar con el resto y se descarta)
                ref_sfc = next(iter(res.values()), None)
                if g is not None and ref_sfc is not None and g.v.shape == ref_sfc.v.shape:
                    res[k] = g
                elif g is not None:
                    motivos.append("%s paso %d: grilla distinta a la de superficie" % (k, fh))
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
        nubes = lambda a: np.where(a <= 1.0001, a * 100.0, a)   # vienen de 0 a 1
        if "tcc" in vistos:
            datos["nub"] = serie("tcc", nubes)
        for p, k in (("lcc", "nub_b"), ("mcc", "nub_m"), ("hcc", "nub_a")):   # nubes por capa (23/12)
            if p in vistos:
                datos[k] = serie(p, nubes)
        if "mucape" in vistos:
            datos["cape"] = serie("mucape")
        if "sp" in vistos:
            datos["ps"] = serie("sp", lambda a: a / 100.0)
        for p, lev in cfg.get("pl") or []:   # temperatura (°C) y viento (m/s) en altura (29/12)
            k = "%s@%s" % (p, lev)
            if k in vistos:
                datos[p + lev] = serie(k, (lambda a: a - 273.15) if p == "t" else (lambda a: a))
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
    paq = C.armar_paquete(modelo, corr, pasos_ts, lats, lons, datos, {"fuente": "ECMWF (CC BY 4.0)", "pp_mm": 1, "resol": 0.1 if resol == "0p1" else 0.25})
    if len(paq) > 60e6 and resol == "0p1":
        # seguro: si el paquete a 0,1° sale demasiado grande para el worker, se toma un punto de cada dos (0,2°, igual mejor que 0,25°)
        C.log(modelo, ": paquete de %.1f MB, muy grande; se arma a 0,2°." % (len(paq) / 1e6))
        datos = {k: a[:, ::2, ::2] for k, a in datos.items()}
        paq = C.armar_paquete(modelo, corr, pasos_ts, lats[::2], lons[::2], datos, {"fuente": "ECMWF (CC BY 4.0)", "pp_mm": 1, "resol": 0.2})
    C.log(modelo, ": paquete de %.1f MB" % (len(paq) / 1e6))
    return C.enviar(modelo, corr, paq)
