"""
NOAA (dominio público), en Amazon sin cuenta:
  GFS       : 0,25°, corridas 00/06/12/18, cada hora hasta 24 h y cada 3 h hasta 72 h.
  GFS-OLAS  : olas GFS-Wave 0,25°, con mar de viento y mar de fondo.
  GEFS      : 31 escenarios a 0,5°, cada 3 h: probabilidad de lluvia y de viento fuerte y rango probable.
Se bajan solo los campos necesarios pidiendo por rango de bytes, con el índice (.idx) de cada archivo.
"""
import concurrent.futures as cf

import numpy as np

from . import comun as C

BASE = C.os.environ.get("GFS_BASE", "https://noaa-gfs-bdp-pds.s3.amazonaws.com").rstrip("/")
BASE_GEFS = C.os.environ.get("GEFS_BASE", "https://noaa-gefs-pds.s3.amazonaws.com").rstrip("/")
HORAS = [0, 6, 12, 18]
ATM = [("UGRD", "10 m above ground", "u"), ("VGRD", "10 m above ground", "v"), ("GUST", "surface", "raf"),
       ("TMP", "2 m above ground", "t"), ("DPT", "2 m above ground", "td"), ("PRMSL", "mean sea level", "p"),
       ("TCDC", "entire atmosphere", "nub"), ("PRATE", "surface", "pp"), ("VIS", "surface", "vis"), ("CAPE", "surface", "cape"),
       # nubes por capa (23/12): las bajas y medias tapan el sol; las altas (cirros) casi no
       ("LCDC", "low cloud layer", "nub_b"), ("MCDC", "middle cloud layer", "nub_m"), ("HCDC", "high cloud layer", "nub_a"),
       # temperatura en altura y presión en superficie (29/12): para ver si hay «tapa» y el viento de arriba no baja en ráfagas
       ("TMP", "925 mb", "t925"), ("TMP", "850 mb", "t850"), ("PRES", "surface", "ps"),
       # viento en altura (29/12): cuánto viento hay arriba para bajar en ráfagas si el aire se mezcla
       ("UGRD", "925 mb", "u925"), ("VGRD", "925 mb", "v925"), ("UGRD", "850 mb", "u850"), ("VGRD", "850 mb", "v850")]
OLAS = [("HTSGW", "surface", "hs"), ("PERPW", "surface", "tp"), ("DIRPW", "surface", "dir"),
        ("WVHGT", "surface", "hs_mv"), ("WVPER", "surface", "tp_mv"), ("WVDIR", "surface", "dir_mv"),
        ("SWELL", "1 in sequence", "hs_sw"), ("SWPER", "1 in sequence", "tp_sw"), ("SWDIR", "1 in sequence", "dir_sw")]
GEFS_PED = [("APCP", "surface", "pp"), ("UGRD", "10 m above ground", "u"), ("VGRD", "10 m above ground", "v"), ("TMP", "2 m above ground", "t")]
MIEMBROS = ["gec00"] + ["gep%02d" % i for i in range(1, 31)]


def url_atm(c, fh):
    f, hh = c.strftime("%Y%m%d"), c.strftime("%H")
    return "%s/gfs.%s/%s/atmos/gfs.t%sz.pgrb2.0p25.f%03d" % (BASE, f, hh, hh, fh)


def url_ola(c, fh):
    f, hh = c.strftime("%Y%m%d"), c.strftime("%H")
    return "%s/gfs.%s/%s/wave/gridded/gfswave.t%sz.global.0p25.f%03d.grib2" % (BASE, f, hh, hh, fh)


def url_gefs(c, miembro, fh):
    f, hh = c.strftime("%Y%m%d"), c.strftime("%H")
    return "%s/gefs.%s/%s/atmos/pgrb2ap5/%s.t%sz.pgrb2a.0p50.f%03d" % (BASE_GEFS, f, hh, miembro, hh, fh)


def bajar(u, pedidos, preferir_ventana=("pp",)):
    """{clave: Campo}, {clave: (desde, hasta)} para los campos que son promedio o acumulado de un período."""
    t = C.pedir(u + ".idx")
    if not t:
        return {}, {}
    filas = C.leer_idx_noaa(t.decode("utf-8", "replace"))
    out, vent = {}, {}
    for var, nivel, k in pedidos:
        cands = [x for x in filas if x[2] == var and x[3] == nivel]
        if not cands:
            continue
        conv = [x for x in cands if C.RE_VENTANA.match(x[4])]
        inst = [x for x in cands if not C.RE_VENTANA.match(x[4])]
        f = (conv or inst)[0] if k in preferir_ventana else (inst or conv)[0]
        b = C.pedir(u, (f[0], f[1]))
        if not b:
            continue
        g = C.leer_grib(b)
        if g is None:
            continue
        out[k] = g
        m = C.RE_VENTANA.match(f[4])
        if m:
            vent[k] = (int(m.group(1)), int(m.group(2)))
    return out, vent


def por_tramo(valores, ventanas, pasos, es_promedio):
    """
    NOAA da la lluvia como promedio (PRATE, kg/m2/s) o acumulado (APCP, mm) desde el último reinicio de su ventana.
    Devuelve, para cada paso, la lluvia en mm por hora del tramo (paso anterior, paso].
    """
    out, previo = [], {}
    ant = None
    for k, fh in enumerate(pasos):
        x, w = valores[k], ventanas[k]
        if x is None or w is None:
            out.append(None)
            ant = fh
            continue
        a, b = w
        total = x * 3600.0 * (b - a) if es_promedio else x      # mm en la ventana (a, b]
        if ant is None or a >= ant:
            tramo, desde = total, a
        elif a in previo and previo[a][0] == ant:
            tramo, desde = total - previo[a][1], ant
        else:
            tramo, desde = None, ant
        previo[a] = (fh, total)
        out.append(None if tramo is None else np.maximum(tramo, 0.0) / float(fh - desde))
        ant = fh
    return out


def ultima(urlf, ultimo_paso, corrida=None, n=6):
    cands = [C.corrida_dt(corrida)] if corrida else C.ultimas_corridas(HORAS, n=n, demora_min=3)
    for c in cands:
        if C.pedir(urlf(c, ultimo_paso) + ".idx", cabeza=True):
            return c
    return None


def agua_gfs(c, pasos, lats, lons):
    """Temperatura del agua (23/12): sobre el mar, la temperatura de la superficie del GFS es la del agua.
    Se separa el mar de la tierra con la máscara LAND del mismo archivo y se pasa a la grilla de las olas."""
    ped = [("TMP", "surface", "ts"), ("LAND", "surface", "tierra")]
    with cf.ThreadPoolExecutor(max_workers=8) as pool:
        R = dict(zip(pasos, pool.map(lambda fh: bajar(url_atm(c, fh), ped)[0], pasos)))
    mascara, filas = None, []
    for fh in pasos:
        r = R.get(fh) or {}
        if r.get("tierra") is not None:
            mascara = r["tierra"]   # la tierra no cambia: si un paso no la trae, sirve la anterior
        t = r.get("ts")
        if t is None or mascara is None or mascara.v.shape != t.v.shape:
            filas.append(None)
            continue
        v = np.where(mascara.v < 0.5, t.v.astype("float64") - 273.15, np.nan)
        iy = np.clip(np.searchsorted(t.lats, lats), 0, len(t.lats) - 1)
        iy = np.where(np.abs(t.lats[np.maximum(iy - 1, 0)] - lats) < np.abs(t.lats[iy] - lats), np.maximum(iy - 1, 0), iy)
        ix = np.clip(np.searchsorted(t.lons, lons), 0, len(t.lons) - 1)
        ix = np.where(np.abs(t.lons[np.maximum(ix - 1, 0)] - lons) < np.abs(t.lons[ix] - lons), np.maximum(ix - 1, 0), ix)
        v = v[np.ix_(iy, ix)]
        lejos = (np.abs(t.lats[iy] - lats)[:, None] > 0.13) | (np.abs(t.lons[ix] - lons)[None, :] > 0.13)
        v[lejos] = np.nan
        v[(v < -3) | (v > 40)] = np.nan
        filas.append(v)
    if all(f is None for f in filas):
        return None
    vacio = np.full((len(lats), len(lons)), np.nan)
    return np.stack([f if f is not None else vacio for f in filas])


def correr_gfs(modelo, corrida=None):
    olas = modelo == "GFS-OLAS"
    urlf, ped = (url_ola, OLAS) if olas else (url_atm, ATM)
    pasos = C.PASOS
    c = ultima(urlf, pasos[-1], corrida)
    if not c:
        C.log(modelo, ": no hay una corrida completa publicada.")
        return False
    corr = c.strftime("%Y%m%d%H")
    if not corrida and C.ya_esta(modelo, corr):
        C.log(modelo, corr, "ya estaba en el worker; nada que hacer.")
        return True
    C.log(modelo, "corrida", corr)
    res = {}
    with cf.ThreadPoolExecutor(max_workers=8) as pool:
        for fh, r in zip(pasos, pool.map(lambda fh: bajar(urlf(c, fh), ped), pasos)):
            res[fh] = r
    ok = [fh for fh in pasos if res[fh][0]]
    if len(ok) < len(pasos) * 0.8:
        C.log(modelo, ": faltan pasos (%d de %d); no se manda." % (len(ok), len(pasos)))
        return False
    ref = next(iter(res[ok[-1]][0].values()))
    lats, lons = ref.lats, ref.lons
    vacio = np.full((len(lats), len(lons)), np.nan, "float32")
    claves = sorted({k for fh in ok for k in res[fh][0]})
    C.log(modelo, ": pasos", len(ok), "· variables", claves)
    datos = {}
    for k in claves:
        if k == "pp":
            vals = [res[fh][0]["pp"].v if "pp" in res[fh][0] else None for fh in ok]
            vents = [res[fh][1].get("pp") for fh in ok]
            tz = por_tramo(vals, vents, ok, es_promedio=True)
            datos["pp"] = np.stack([x if x is not None else vacio for x in tz])
            continue
        a = np.stack([res[fh][0][k].v if k in res[fh][0] else vacio for fh in ok]).astype("float64")
        if k in ("t", "td", "t925", "t850"):
            a = a - 273.15
        elif k in ("p", "ps"):
            a = a / 100.0
        elif k == "vis":
            a = np.minimum(a / 1000.0, 300.0)
        datos[k] = a
    if olas:
        try:
            agua = agua_gfs(c, ok, lats, lons)
        except Exception as e:
            agua = None
            C.log(modelo, ": no se pudo armar la temperatura del agua:", str(e)[:200])
        if agua is not None:
            datos["agua"] = agua
            C.log(modelo, ": temperatura del agua incluida.")
        else:
            C.log(modelo, ": sin temperatura del agua (no llegó la temperatura de superficie o la máscara de tierra).")
    paq = C.armar_paquete(modelo, corr, [C.ts(c) + fh * 3600 for fh in ok], lats, lons, datos, {"fuente": "NOAA"})
    C.log(modelo, ": paquete de %.1f MB" % (len(paq) / 1e6))
    return C.enviar(modelo, corr, paq)


def correr_gefs(modelo="GEFS", corrida=None):
    pasos = list(range(3, 73, 3))
    cands = [C.corrida_dt(corrida)] if corrida else C.ultimas_corridas(HORAS, n=6, demora_min=4)
    c = None
    for x in cands:
        if C.pedir(url_gefs(x, MIEMBROS[-1], pasos[-1]) + ".idx", cabeza=True):
            c = x
            break
    if not c:
        C.log("GEFS: no hay una corrida completa publicada.")
        return False
    corr = c.strftime("%Y%m%d%H")
    if not corrida and C.ya_esta(modelo, corr):
        C.log(modelo, corr, "ya estaba en el worker; nada que hacer.")
        return True
    C.log("GEFS corrida", corr, "·", len(MIEMBROS), "escenarios ·", len(pasos), "pasos")

    def tarea(par):
        mi, fh = par
        g, v = bajar(url_gefs(c, MIEMBROS[mi], fh), GEFS_PED)
        return mi, fh, g, v

    D = {}
    with cf.ThreadPoolExecutor(max_workers=16) as pool:
        for mi, fh, g, v in pool.map(tarea, [(mi, fh) for mi in range(len(MIEMBROS)) for fh in pasos]):
            if "u" in g:
                D[(mi, fh)] = (g, v)
    C.log("GEFS: archivos leídos", len(D), "de", len(MIEMBROS) * len(pasos))
    if len(D) < len(MIEMBROS) * len(pasos) * 0.7:
        C.log("GEFS: faltan demasiados archivos; no se manda.")
        return False
    ref = next(iter(D.values()))[0]["u"]
    lats, lons = ref.lats, ref.lons
    forma = (len(lats), len(lons))
    vel = np.full((len(MIEMBROS), len(pasos)) + forma, np.nan, "float32")
    tem = np.full_like(vel, np.nan)
    llu = np.full_like(vel, np.nan)
    for mi in range(len(MIEMBROS)):
        vals, vents = [], []
        for k, fh in enumerate(pasos):
            d = D.get((mi, fh))
            if not d:
                vals.append(None)
                vents.append(None)
                continue
            g, v = d
            vel[mi, k] = np.hypot(g["u"].v, g["v"].v)
            if "t" in g:
                tem[mi, k] = g["t"].v - 273.15
            vals.append(g["pp"].v if "pp" in g else None)
            vents.append(v.get("pp"))
        for k, x in enumerate(por_tramo(vals, vents, pasos, es_promedio=False)):
            if x is not None:
                llu[mi, k] = x
    with np.errstate(invalid="ignore"):
        n_ll = np.sum(np.isfinite(llu), axis=0)
        frac = lambda a, umbral, n: np.where(n >= 10, np.sum(a >= umbral, axis=0) / np.maximum(n, 1), np.nan)
        n_v = np.sum(np.isfinite(vel), axis=0)
        datos = {"pll": frac(llu, 0.2, n_ll), "pllf": frac(llu, 2.0, n_ll),
                 "pv25": frac(vel, 25 / 3.6, n_v), "pv40": frac(vel, 40 / 3.6, n_v),
                 "v10": np.nanpercentile(vel, 10, axis=0), "v50": np.nanpercentile(vel, 50, axis=0), "v90": np.nanpercentile(vel, 90, axis=0),
                 "t10": np.nanpercentile(tem, 10, axis=0), "t50": np.nanpercentile(tem, 50, axis=0), "t90": np.nanpercentile(tem, 90, axis=0)}
    paq = C.armar_paquete("GEFS", corr, [C.ts(c) + fh * 3600 for fh in pasos], lats, lons, datos, {"fuente": "NOAA", "miembros": len({mi for mi, _ in D})})
    C.log("GEFS: paquete de %.1f MB" % (len(paq) / 1e6))
    return C.enviar("GEFS", corr, paq)
