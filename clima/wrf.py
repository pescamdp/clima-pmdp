"""
WRF del Servicio Meteorológico Nacional (4 km, Argentina y países vecinos): datos abiertos en Amazon sin cuenta
(bucket smn-ar-wrf), licencia CC BY 2.5 AR. Corridas 00/06/12/18 hasta 72 h, un archivo NetCDF por hora.
Se pasa a una grilla común de 0,1° promediando los puntos del WRF que caen en cada celda (unos 6 por celda).
Variables: temperatura, humedad (-> punto de rocío), viento y lluvia. El WRF abierto no trae ráfagas, nubosidad
ni presión a nivel del mar.
"""
import math
import os
import re
import urllib.parse
import xml.etree.ElementTree as ET

import numpy as np

from . import comun as C

BUCKET = os.environ.get("WRF_BUCKET", "https://smn-ar-wrf.s3.us-west-2.amazonaws.com").rstrip("/")
NS = "{http://s3.amazonaws.com/doc/2006-03-01/}"
D = 0.1
TMP = "/tmp/wrf_hora.nc"


def listar(prefijo):
    out, token = [], None
    while True:
        q = {"list-type": "2", "prefix": prefijo, "max-keys": "1000"}
        if token:
            q["continuation-token"] = token
        x = C.pedir(BUCKET + "/?" + urllib.parse.urlencode(q), espera=60)
        if not x:
            return out
        raiz = ET.fromstring(x)
        for c in raiz.findall(NS + "Contents"):
            out.append(c.find(NS + "Key").text)
        tok = raiz.find(NS + "NextContinuationToken")
        if tok is None:
            return out
        token = tok.text


def plazo(k):
    m = re.search(r"_(\d{3})\.nc$", k)
    return int(m.group(1)) if m else None


def buscar(corrida=None):
    cands = [C.corrida_dt(corrida)] if corrida else C.ultimas_corridas([0, 6, 12, 18], n=6, demora_min=3)
    for c in cands:
        pref = "DATA/WRF/DET/%s/" % c.strftime("%Y/%m/%d/%H")
        arch = {plazo(k): k for k in listar(pref) if "_01H_" in k and k.endswith(".nc") and plazo(k) is not None}
        if all(h in arch for h in range(1, 73)):
            return c, arch
        if arch:
            C.log("WRF %s incompleta todavía: %d de 72 horas" % (c.strftime("%Y%m%d%H"), len(arch)))
    return None, {}


def td_de(t, hr):
    a, b = 17.625, 243.04
    g = np.log(np.clip(hr, 1, 100) / 100.0) + a * t / (b + t)
    return b * g / (a - g)


def correr(modelo="WRF", corrida=None):
    import netCDF4
    c, arch = buscar(corrida)
    if not c:
        C.log("WRF: no hay una corrida completa publicada.")
        return False
    corr = c.strftime("%Y%m%d%H")
    if not corrida and C.ya_esta(modelo, corr):
        C.log(modelo, corr, "ya estaba en el worker; nada que hacer.")
        return True
    C.log("WRF corrida", corr)
    dom = C.DOMINIO
    lats = np.arange(dom["lat0"], dom["lat1"] + D / 2, D)
    lons = np.arange(dom["lon0"], dom["lon1"] + D / 2, D)
    nj, ni = len(lats), len(lons)
    idx = None
    horas = {}
    for h in range(1, 73):
        b = C.pedir(BUCKET + "/" + urllib.parse.quote(arch[h]), espera=180)
        if not b:
            C.log("WRF: no se pudo bajar la hora", h)
            continue
        with open(TMP, "wb") as f:
            f.write(b)
        with netCDF4.Dataset(TMP) as ds:
            if idx is None:
                LA = np.array(ds.variables["lat"][:], dtype="float64").ravel()
                LO = np.array(ds.variables["lon"][:], dtype="float64").ravel()
                jj = np.rint((LA - dom["lat0"]) / D).astype(np.int64)
                ii = np.rint((LO - dom["lon0"]) / D).astype(np.int64)
                idx = np.where((jj >= 0) & (jj < nj) & (ii >= 0) & (ii < ni), jj * ni + ii, -1)
                cant = np.bincount(idx[idx >= 0], minlength=nj * ni)

            def prom(a):
                v = np.asarray(a, dtype="float64").ravel()
                ok = (idx >= 0) & np.isfinite(v)
                s = np.bincount(idx[ok], weights=v[ok], minlength=nj * ni)
                n = np.bincount(idx[ok], minlength=nj * ni)
                with np.errstate(invalid="ignore", divide="ignore"):
                    return np.where(n > 0, s / np.maximum(n, 1), np.nan).reshape(nj, ni)
            var = ds.variables
            g = {}
            if "magViento10" in var and "dirViento10" in var:
                vel = np.array(var["magViento10"][0], dtype="float64")
                dr = np.radians(np.array(var["dirViento10"][0], dtype="float64"))
                g["u"], g["v"] = prom(-vel * np.sin(dr)), prom(-vel * np.cos(dr))
            if "T2" in var:
                g["t"] = prom(var["T2"][0])
            if "HR2" in var and "T2" in var:
                g["hr"] = prom(var["HR2"][0])
            if "PP" in var:
                g["pp"] = prom(var["PP"][0])
            horas[h] = g
    if len(horas) < 65:
        C.log("WRF: faltan horas (%d de 72); no se manda." % len(horas))
        return False
    # lluvia: según el SMN es lo de cada hora; si viniera acumulada desde el inicio, se pasa a horaria
    serie = [np.nanmax(horas[h]["pp"]) if h in horas and "pp" in horas[h] else np.nan for h in range(1, 73)]
    fin = [x for x in serie if np.isfinite(x)]
    acum = len(fin) > 2 and not (np.diff(fin) < -0.01).any() and fin[-1] > fin[0] + 1.0   # crece siempre y bastante
    if acum:
        C.log("WRF: la lluvia viene acumulada; se pasa a mm por hora.")
        prev = None
        for h in range(1, 73):
            if h in horas and "pp" in horas[h]:
                cur = horas[h]["pp"]
                horas[h]["pph"] = np.maximum(cur - prev, 0) if prev is not None else cur
                prev = cur
    pasos = [p for p in C.PASOS if p >= 1 and p in horas]
    vacio = np.full((nj, ni), np.nan)
    datos = {k: [] for k in ("u", "v", "t", "td", "pp")}
    ant = 0
    for p in pasos:
        g = horas[p]
        datos["u"].append(g.get("u", vacio))
        datos["v"].append(g.get("v", vacio))
        datos["t"].append(g.get("t", vacio))
        datos["td"].append(td_de(g["t"], g["hr"]) if "t" in g and "hr" in g else vacio)
        clave = "pph" if acum else "pp"
        tramo = [horas[h].get(clave) for h in range(ant + 1, p + 1) if h in horas]
        tramo = [x for x in tramo if x is not None]
        datos["pp"].append(np.sum(tramo, axis=0) / float(p - ant) if tramo else vacio)
        ant = p
    datos = {k: np.stack(v) for k, v in datos.items()}
    paq = C.armar_paquete("WRF", corr, [C.ts(c) + p * 3600 for p in pasos], lats, lons, datos,
                          {"fuente": "Servicio Meteorológico Nacional (CC BY 2.5 AR)"})
    C.log("WRF: paquete de %.1f MB" % (len(paq) / 1e6))
    try:
        os.remove(TMP)
    except Exception:
        pass
    return C.enviar("WRF", corr, paq)
