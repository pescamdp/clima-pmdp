"""
GEM / GDPS (servicio meteorológico de Canadá, ECCC): datos abiertos con uso comercial permitido
(Licencia de Gobierno Abierto - Canadá, "Contiene información de Environnement et Changement climatique Canada").
Global de 15 km en grilla regular 0,15°, corridas 00 y 12 UTC, cada 3 h.
Cada variable y cada paso vienen en un archivo propio. Como Canadá cambió hace poco los nombres y la carpeta de sus
archivos, el programa lee la lista de cada carpeta y reconoce las variables por nombre nuevo o viejo.
"""
import concurrent.futures as cf
import re

import numpy as np

from . import comun as C

BASES = [x.rstrip("/") for x in C.os.environ.get("GEM_BASES", "https://dd.weather.gc.ca/today/model_gdps/15km|"
         "https://dd.weather.gc.ca/today/model_gem_global/15km/grib2/lat_lon|"
         "https://dd.weather.gc.ca/model_gem_global/15km/grib2/lat_lon").split("|")]
HORAS = [0, 12]
# clave -> expresiones que reconocen el archivo (nombres nuevos y viejos)
PATRONES = {
    "u": [r"_(UGRD|WindU)[_-](TGL|AGL)[_-]10m?_", r"UGRD_TGL_10_"],
    "v": [r"_(VGRD|WindV)[_-](TGL|AGL)[_-]10m?_", r"VGRD_TGL_10_"],
    "raf": [r"_(GUST|WindGust)[_-]?(TGL|AGL)?[_-]?10m?_", r"_GUST_"],
    "t": [r"_(TMP|AirTemp)[_-](TGL|AGL)[_-]2m?_"],
    "td": [r"_(DPT|DewPoint)[_-](TGL|AGL)[_-]2m?_"],
    "p": [r"_(PRMSL[_-]MSL|Pressure[_-]MSL|MSLP)"],
    "pp": [r"_(APCP[_-]SFC[_-]0|Precip-Accum_Sfc|PrecipAccum|Precip_Sfc)_"],
    "nub": [r"_(TCDC[_-]SFC[_-]0|TotalCloud|TCDC_EATM)"],
    "cape": [r"_(CAPE[_-]ETAL[_-]10000|CAPE[_-]SFC|CAPE)"],
}
PASOS = C.PASOS_3H


def listar(u):
    t = C.pedir(u + "/")
    if not t:
        return []
    return sorted(set(re.findall(r'href="([^"]+\.grib2)"', t.decode("utf-8", "replace"))))


def elegir(archivos):
    out = {}
    for k, pats in PATRONES.items():
        for p in pats:
            m = [a for a in archivos if re.search(p, a, re.I) and not re.search(r"(Accum3h|Accum6h|_ISBL_|_PRES_|Accum-\d)", a, re.I)]
            if m:
                out[k] = m[0]
                break
    return out


def carpeta(base, c, fh):
    return "%s/%s/%03d" % (base, c.strftime("%H"), fh)


def correr(modelo="GEM", corrida=None):
    cands = [C.corrida_dt(corrida)] if corrida else C.ultimas_corridas(HORAS, n=3, demora_min=5)
    elegido = None
    for c in cands:
        corr = c.strftime("%Y%m%d%H")
        for base in BASES:
            arch = [a for a in listar(carpeta(base, c, PASOS[-1])) if corr in a.replace("T", "").replace("Z", "") or corr in a]
            if arch:
                elegido = (c, base)
                break
        if elegido:
            break
    if not elegido:
        C.log("GEM: no hay una corrida completa publicada (Canadá guarda solo el último día).")
        return False
    c, base = elegido
    corr = c.strftime("%Y%m%d%H")
    if not corrida and C.ya_esta(modelo, corr):
        C.log(modelo, corr, "ya estaba en el worker; nada que hacer.")
        return True
    C.log("GEM corrida", corr, "en", base)

    def paso(fh):
        d = carpeta(base, c, fh)
        arch = listar(d)
        sel = elegir(arch)
        res = {}
        for k, a in sel.items():
            b = C.pedir(d + "/" + a.split("/")[-1])
            if b:
                g = C.leer_grib(b)
                if g is not None:
                    res[k] = g
        return fh, res, arch

    R, muestra = {}, []
    with cf.ThreadPoolExecutor(max_workers=8) as pool:
        for fh, res, arch in pool.map(paso, PASOS):
            R[fh] = res
            if not muestra and arch:
                muestra = arch
    ok = [fh for fh in PASOS if "u" in R[fh] and "t" in R[fh]]
    vistos = sorted({k for fh in PASOS for k in R[fh]})
    C.log("GEM: pasos completos", len(ok), "de", len(PASOS), "· variables", vistos)
    if len(ok) < len(PASOS) * 0.8:
        C.log("GEM: faltan pasos. Archivos de ejemplo en la carpeta:", [a.split("/")[-1] for a in muestra[:40]])
        return False
    faltan = [k for k in PATRONES if k not in vistos]
    if faltan:
        C.log("GEM: variables no encontradas:", faltan, "· ejemplo de nombres:", [a.split("/")[-1] for a in muestra[:25]])
    ref = R[ok[-1]]["u"]
    lats, lons = ref.lats, ref.lons
    vacio = np.full((len(lats), len(lons)), np.nan, "float32")
    datos = {}
    for k in vistos:
        if k == "pp":     # mm (kg/m2) acumulados desde el inicio
            tz = C.tasas([R[fh]["pp"].v if "pp" in R[fh] else None for fh in ok], ok)
            datos["pp"] = np.stack([x if x is not None else vacio for x in tz])
            continue
        a = np.stack([R[fh][k].v if k in R[fh] else vacio for fh in ok]).astype("float64")
        if k in ("t", "td") and np.nanmean(a) > 150:
            a = a - 273.15
        elif k == "p" and np.nanmean(a) > 5000:
            a = a / 100.0
        elif k == "nub" and np.nanmax(a) <= 1.0001:
            a = a * 100.0
        datos[k] = a
    paq = C.armar_paquete("GEM", corr, [C.ts(c) + fh * 3600 for fh in ok], lats, lons, datos,
                          {"fuente": "Environnement et Changement climatique Canada"})
    C.log("GEM: paquete de %.1f MB" % (len(paq) / 1e6))
    return C.enviar("GEM", corr, paq)
