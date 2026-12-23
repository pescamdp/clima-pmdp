"""
Dos modelos de olas más, gratis y sin registro (23/12):
  GEM-OLAS  : GDWPS, olas del servicio meteorológico de Canadá (WaveWatch III, forzado con el GEM), 0,25°,
              corridas 00 y 12 UTC. Licencia de Gobierno Abierto - Canadá.
              Archivos: {AAAAMMDD}T{HH}Z_MSC_GDWPS_{VARIABLE}_{NIVEL}_LatLon0.25_PT{hhh}H.grib2
  ICON-OLAS : GWAM, olas del servicio meteorológico de Alemania (DWD, forzado con el ICON), 0,25°,
              corridas 00 y 12 UTC. CC BY 4.0 ("Fuente: Deutscher Wetterdienst").

Como los dos servidores cambian de vez en cuando la carpeta o el nombre de los archivos, el programa lee la lista de
cada carpeta y reconoce las variables por su nombre (igual que con el GEM). Si no encuentra algo, deja en el registro
una muestra de los nombres que vio, para poder ajustarlo.
"""
import bz2
import concurrent.futures as cf
import re

import numpy as np

from . import comun as C

PASOS = C.PASOS_3H
# variables de olas del paquete, en el mismo formato que GFS-OLAS e IFS-OLAS
CLAVES = ["hs", "tp", "dir", "hs_mv", "tp_mv", "dir_mv", "hs_sw", "tp_sw", "dir_sw"]


def listar(u):
    t = C.pedir(u.rstrip("/") + "/", intentos=2, espera=60)
    if not t:
        return []
    return sorted(set(re.findall(r'href="([^"?]+)"', t.decode("utf-8", "replace"))))


def leer(b):
    if b and b[:3] == b"BZh":
        b = bz2.decompress(b)
    return C.leer_grib(b) if b else None


def armar(modelo, corr, c, R, pasos, fuente):
    ok = [fh for fh in pasos if "hs" in R.get(fh, {})]
    vistos = sorted({k for fh in ok for k in R[fh]})
    C.log(modelo, ": pasos con altura de ola", len(ok), "de", len(pasos), "· variables", vistos)
    if len(ok) < len(pasos) * 0.8:
        C.log(modelo, ": faltan pasos; no se manda.")
        return False
    ref = R[ok[-1]]["hs"]
    lats, lons = ref.lats, ref.lons
    vacio = np.full((len(lats), len(lons)), np.nan, "float32")
    datos = {}
    for k in vistos:
        a = np.stack([R[fh][k].v if k in R[fh] and R[fh][k].v.shape == vacio.shape else vacio for fh in ok]).astype("float64")
        if k.startswith("hs"):
            a = np.where((a < 0) | (a > 30), np.nan, a)          # alturas imposibles = sin dato (tierra, hielo)
        elif k.startswith("tp"):
            a = np.where((a <= 0) | (a > 40), np.nan, a)
        elif k.startswith("dir"):
            a = np.where((a < 0) | (a > 360), np.nan, a % 360.0)
        datos[k] = a
    paq = C.armar_paquete(modelo, corr, [C.ts(c) + fh * 3600 for fh in ok], lats, lons, datos, {"fuente": fuente})
    C.log(modelo, ": paquete de %.1f MB" % (len(paq) / 1e6))
    return C.enviar(modelo, corr, paq)


# ============================================================ GDWPS (Canadá)
# Carpeta oficial (documentación del SMC en GitHub, ECCC-MSC/open-data): https://dd.weather.gc.ca/today/model_gdwps/25km/{HH}/
BASES_GDWPS = [x.rstrip("/") for x in C.os.environ.get("GDWPS_BASES", "https://dd.weather.gc.ca/today/model_gdwps/25km|"
               "https://dd.weather.gc.ca/model_gdwps/25km").split("|") if x.strip()]
# clave -> nombre de la variable en el archivo (lista oficial GDWPS_Variables-List). Lo primero que aparezca, en orden.
PAT_GDWPS = {
    "hs": [r"_HTSGW_"],                       # altura significativa (mar de viento + mar de fondo)
    "tp": [r"_PWPER_"],                       # período pico (igual que el del Centro Europeo)
    "dir": [r"_WWSDIR_", r"_PWAVEDIR_"],      # dirección media; si no está, la del pico
    "hs_mv": [r"_WVHGT_"],                    # mar de viento
    "tp_mv": [r"_PPERWW_"],
    "dir_mv": [r"_WVDIR_"],
    "hs_sw": [r"_SWHFSWEL_"],                 # mar de fondo principal
    "tp_sw": [r"_PWPFSWEL_"],
    "dir_sw": [r"_MWDFSWEL_"],
}


def gdwps_archivos(base, c):
    """Lista de archivos de esa corrida: primero en la carpeta de la hora; si no están, en subcarpetas por paso."""
    hh = c.strftime("%H")
    marca = c.strftime("%Y%m%d") + "T" + hh + "Z"
    arch = [a for a in listar("%s/%s" % (base, hh)) if a.endswith(".grib2") and marca in a]
    if arch:
        return {"%s/%s/%s" % (base, hh, a.split("/")[-1]): a for a in arch}
    out = {}
    for fh in (PASOS[-1],):
        for a in listar("%s/%s/%03d" % (base, hh, fh)):
            if a.endswith(".grib2") and marca in a:
                out["%s/%s/%03d/%s" % (base, hh, fh, a.split("/")[-1])] = a
    if out:   # están por paso: se arma la lista completa
        out = {}
        for fh in PASOS:
            for a in listar("%s/%s/%03d" % (base, hh, fh)):
                if a.endswith(".grib2") and marca in a:
                    out["%s/%s/%03d/%s" % (base, hh, fh, a.split("/")[-1])] = a
    return out


def correr_gdwps(modelo="GEM-OLAS", corrida=None):
    cands = [C.corrida_dt(corrida)] if corrida else C.ultimas_corridas([0, 12], n=3, demora_min=5)
    elegido = None
    for c in cands:
        for base in BASES_GDWPS:
            arch = gdwps_archivos(base, c)
            if any(("PT%03dH" % PASOS[-1]) in u and "_HTSGW_" in u for u in arch):
                elegido = (c, base, arch)
                break
        if elegido:
            break
    if not elegido:
        C.log(modelo, ": no hay una corrida completa publicada (Canadá guarda solo el último día).")
        return False
    c, base, arch = elegido
    corr = c.strftime("%Y%m%d%H")
    if not corrida and C.ya_esta(modelo, corr):
        C.log(modelo, corr, "ya estaba en el worker; nada que hacer.")
        return True
    C.log(modelo, "corrida", corr, "en", base, "·", len(arch), "archivos")
    urls = sorted(arch)
    trabajos = []
    for fh in PASOS:
        del_paso = [u for u in urls if ("PT%03dH" % fh) in u]
        for k, pats in PAT_GDWPS.items():
            for p in pats:
                m = [u for u in del_paso if re.search(p, u.split("/")[-1], re.I)]
                if m:
                    trabajos.append((fh, k, m[0]))
                    break
    if not trabajos:
        C.log(modelo, ": no reconocí ninguna variable. Ejemplo de nombres:", [u.split("/")[-1] for u in urls[:20]])
        return False

    def tarea(t):
        fh, k, u = t
        return fh, k, leer(C.pedir(u))

    R = {}
    with cf.ThreadPoolExecutor(max_workers=8) as pool:
        for fh, k, g in pool.map(tarea, trabajos):
            if g is not None:
                R.setdefault(fh, {})[k] = g
    faltan = [k for k in CLAVES if not any(k in R.get(fh, {}) for fh in PASOS)]
    if faltan:
        C.log(modelo, ": variables no encontradas", faltan, "· ejemplo de nombres:", sorted({re.sub(r"PT\d+H", "PT…H", u.split("/")[-1]) for u in urls})[:20])
    return armar(modelo, corr, c, R, PASOS, "Environnement et Changement climatique Canada (GDWPS)")


# ============================================================ GWAM (Alemania)
# Carpeta oficial: https://opendata.dwd.de/weather/maritime/wave_models/gwam/grib/{HH}/{parámetro}/GWAM_{PARÁMETRO}_{AAAAMMDDHH}_{hhh}.grib2.bz2
# (parámetros publicados: swh mwd tm10 shww mdww mpww ppww shts mdts mpts ppts dd_10m sp_10m)
BASES_GWAM = [x.rstrip("/") for x in C.os.environ.get("GWAM_BASES", "https://opendata.dwd.de/weather/maritime/wave_models/gwam/grib").split("|") if x.strip()]
# clave -> carpeta del DWD. El período total del GWAM es solo el medio (tm10), más corto que el pico que usan los demás:
# no se baja, para no mezclar dos medidas distintas (la app toma el período de los otros modelos).
PAR_GWAM = {
    "hs": ["swh"], "dir": ["mwd"],
    "hs_mv": ["shww"], "tp_mv": ["mpww"], "dir_mv": ["mdww"],          # mar de viento (período medio, como GFS e IFS)
    "hs_sw": ["shts"], "tp_sw": ["mpts"], "dir_sw": ["mdts"],          # mar de fondo total
}


def correr_gwam(modelo="ICON-OLAS", corrida=None):
    cands = [C.corrida_dt(corrida)] if corrida else C.ultimas_corridas([0, 12], n=3, demora_min=5)
    elegido = None
    for c in cands:
        corr = c.strftime("%Y%m%d%H")
        for base in BASES_GWAM:
            hh = c.strftime("%H")
            carpetas = [a.strip("/").split("/")[-1].lower() for a in listar("%s/%s" % (base, hh)) if a.endswith("/") and not a.startswith("..")]
            if "swh" not in carpetas:
                continue
            arch_swh = listar("%s/%s/swh" % (base, hh))
            if any(corr in a and re.search(r"_0*%d\.grib2" % PASOS[-1], a) for a in arch_swh):
                elegido = (c, base, carpetas)
                break
        if elegido:
            break
    if not elegido:
        C.log(modelo, ": no hay una corrida completa publicada. Carpeta de ejemplo:", BASES_GWAM[0], "·",
              [a for a in listar(BASES_GWAM[0])][:15])
        return False
    c, base, carpetas = elegido
    corr, hh = c.strftime("%Y%m%d%H"), c.strftime("%H")
    if not corrida and C.ya_esta(modelo, corr):
        C.log(modelo, corr, "ya estaba en el worker; nada que hacer.")
        return True
    C.log(modelo, "corrida", corr, "en", base, "· parámetros", carpetas)
    trabajos = []
    for k, nombres in PAR_GWAM.items():
        par = next((n for n in nombres if n in carpetas), None)
        if not par:
            continue
        for a in listar("%s/%s/%s" % (base, hh, par)):
            m = re.search(r"_0*(\d+)\.grib2(\.bz2)?$", a)
            if corr in a and m and int(m.group(1)) in PASOS:
                trabajos.append((int(m.group(1)), k, "%s/%s/%s/%s" % (base, hh, par, a.split("/")[-1])))

    def tarea(t):
        fh, k, u = t
        return fh, k, leer(C.pedir(u))

    R = {}
    with cf.ThreadPoolExecutor(max_workers=8) as pool:
        for fh, k, g in pool.map(tarea, trabajos):
            if g is not None:
                R.setdefault(fh, {})[k] = g
    faltan = [k for k in PAR_GWAM if not any(k in R.get(fh, {}) for fh in PASOS)]
    if faltan:
        C.log(modelo, ": variables no encontradas", faltan, "· carpetas que hay:", carpetas)
    return armar(modelo, corr, c, R, PASOS, "Deutscher Wetterdienst (GWAM, CC BY 4.0)")
