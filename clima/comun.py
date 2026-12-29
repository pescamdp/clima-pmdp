"""
Piezas comunes del repositorio de clima de Pesca Mar del Plata.

- Dominio: todo el país y el mar cercano (lat -58 a -20, lon -76 a -48), en teselas de 2° x 2°.
- Cada modelo se guarda en su propia grilla (sin mezclar): el pronóstico combinado lo arma el worker para cada lugar.
- Pasos de tiempo: cada hora hasta 24 h y cada 3 h hasta 72 h (lo que el modelo tenga).
- Unidades del paquete: viento y ráfaga en m/s, temperatura y punto de rocío en °C, presión en hPa, lluvia en mm por
  hora (del tramo que termina en ese paso), nubosidad en % (total y, si el modelo las da, bajas / medias / altas),
  energía para tormentas (CAPE) en J/kg, visibilidad en km,
  olas en m, s y grados.
"""
import calendar
import datetime as dt
import gzip
import hashlib
import hmac
import io
import json
import math
import os
import re
import struct
import sys
import time
import urllib.error
import urllib.request

import numpy as np

DOMINIO = {"lat0": -58.0, "lat1": -20.0, "lon0": -76.0, "lon1": -48.0}
TESELA = 2.0
PASOS = list(range(0, 25)) + list(range(27, 73, 3))     # 41 pasos
PASOS_3H = list(range(0, 73, 3))
PASOS_6H = list(range(0, 73, 6))
UA = {"User-Agent": "PescaMDP-clima/1.0 (+https://pescamardelplata.app)"}
WORKER = os.environ.get("CLIMA_WORKER_URL", "").rstrip("/")
SECRETO = os.environ.get("CLIMA_SECRETO", "")
SIN_ENVIO = os.environ.get("CLIMA_SIN_ENVIO") == "1"

# variables del paquete: clave -> (escala, desplazamiento). Valor guardado = round((x - desp) / escala) en int16.
VARS = {
    "u": (0.01, 0.0), "v": (0.01, 0.0), "raf": (0.01, 0.0), "t": (0.01, 0.0), "td": (0.01, 0.0),
    "p": (0.01, 1000.0), "pp": (0.01, 0.0), "cape": (1.0, 0.0), "vis": (0.01, 0.0),
    # nubes (%): total y bajas, medias y altas (23/12). Se guardan de a 1 %, que alcanza y comprime mucho mejor
    # (la escala va en la cabecera de cada paquete, así que los paquetes viejos se siguen leyendo bien)
    "nub": (1.0, 0.0), "nub_b": (1.0, 0.0), "nub_m": (1.0, 0.0), "nub_a": (1.0, 0.0),
    "hs": (0.001, 0.0), "tp": (0.01, 0.0), "dir": (0.02, 0.0),
    "hs_mv": (0.001, 0.0), "tp_mv": (0.01, 0.0), "dir_mv": (0.02, 0.0),
    "hs_sw": (0.001, 0.0), "tp_sw": (0.01, 0.0), "dir_sw": (0.02, 0.0),
    "agua": (0.01, 0.0),   # temperatura del agua en superficie (°C), con las olas (23/12)
    # temperatura en altura (°C) a 925 hPa (unos 750 m) y 850 hPa (unos 1500 m), y presión en superficie (hPa) para saber a
    # qué altura real quedan esos niveles en cada lugar (29/12): con eso se ve si hay «tapa» y si el viento de arriba baja en ráfagas
    "t925": (0.01, 0.0), "t850": (0.01, 0.0), "ps": (0.1, 800.0),
    # viento en altura (m/s) a 925 y 850 hPa (29/12): si el aire se mezcla, la ráfaga llega más o menos a ese viento
    "u925": (0.01, 0.0), "v925": (0.01, 0.0), "u850": (0.01, 0.0), "v850": (0.01, 0.0),
    "pll": (0.001, 0.0), "pllf": (0.001, 0.0), "pv25": (0.001, 0.0), "pv40": (0.001, 0.0),
    "v10": (0.01, 0.0), "v50": (0.01, 0.0), "v90": (0.01, 0.0), "t10": (0.01, 0.0), "t50": (0.01, 0.0), "t90": (0.01, 0.0),
}
FALTA = -32768


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def pedir(url, rango=None, cabeza=False, intentos=3, espera=90, motivos=None):
    """GET (o HEAD) con reintentos. Devuelve bytes, True (HEAD) o None (no existe o no respondió).
    Si se pasa la lista `motivos`, anota ahí por qué falló (para el registro)."""
    h = dict(UA)
    if rango:
        h["Range"] = "bytes=%d-%s" % (rango[0], "" if rango[1] is None else rango[1])
    for k in range(intentos):
        try:
            req = urllib.request.Request(url, headers=h, method="HEAD" if cabeza else "GET")
            with urllib.request.urlopen(req, timeout=espera) as r:
                if cabeza:
                    return True
                d = r.read()
                if rango and r.status == 200 and rango[1] is not None:   # el servidor ignoró el rango
                    d = d[rango[0]:rango[1] + 1]
                return d
        except urllib.error.HTTPError as e:
            if motivos is not None:
                motivos.append("HTTP %d %s" % (e.code, url.split("/")[2]))
            if e.code in (403, 404, 410):
                return None
        except Exception as e:
            if motivos is not None:
                motivos.append("%s %s" % (type(e).__name__, url.split("/")[2]))
        time.sleep(2 + 3 * k)
    return None


def bajar_a_archivo(url, ruta, espera=900):
    """Baja un archivo grande directo al disco (sin cargarlo entero en memoria). Devuelve True si quedó completo."""
    try:
        req = urllib.request.Request(url, headers=UA)
        with urllib.request.urlopen(req, timeout=espera) as r, open(ruta, "wb") as f:
            while True:
                b = r.read(1 << 20)
                if not b:
                    break
                f.write(b)
        return os.path.getsize(ruta) > 0
    except Exception as e:
        log("No se pudo bajar", url, "·", type(e).__name__, e)
        return False


def ts(fecha_hora):
    """datetime UTC -> segundos unix."""
    return calendar.timegm(fecha_hora.utctimetuple())


def corrida_dt(corrida):
    return dt.datetime.strptime(corrida, "%Y%m%d%H").replace(tzinfo=dt.timezone.utc)


def ultimas_corridas(horas, n=4, demora_min=3.0):
    """Corridas candidatas (datetime UTC), de la más nueva a la más vieja, de las horas de corrida dadas (p. ej. [0, 12])."""
    ahora = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=demora_min)
    c = ahora.replace(minute=0, second=0, microsecond=0)
    out = []
    while len(out) < n:
        if c.hour in horas:
            out.append(c)
        c -= dt.timedelta(hours=1)
    return out


# ---------------------------------------------------------------- lectura de GRIB2 en grilla regular lat/lon
class Campo:
    """Un campo GRIB2 en grilla regular, recortado al dominio y ordenado de sur a norte y de oeste a este."""

    def __init__(self, lats, lons, valores):
        self.lats, self.lons, self.v = lats, lons, valores


def leer_grib(mensaje, dominio=DOMINIO, margen=0.5):
    import eccodes as ec
    h = ec.codes_new_from_message(mensaje)
    try:
        ni, nj = ec.codes_get(h, "Ni"), ec.codes_get(h, "Nj")
        la1 = ec.codes_get(h, "latitudeOfFirstGridPointInDegrees")
        lo1 = ec.codes_get(h, "longitudeOfFirstGridPointInDegrees")
        dla = ec.codes_get(h, "jDirectionIncrementInDegrees")
        dlo = ec.codes_get(h, "iDirectionIncrementInDegrees")
        sube = ec.codes_get(h, "jScansPositively") == 1
        vals = ec.codes_get_values(h).astype("float32")
        try:
            falta = ec.codes_get(h, "missingValue")
            if ec.codes_get(h, "bitmapPresent"):
                vals[vals == falta] = np.nan
        except Exception:
            pass
    finally:
        ec.codes_release(h)
    vals = vals.reshape(nj, ni)
    lats = la1 + (np.arange(nj) * dla if sube else -np.arange(nj) * dla)
    lons = ((lo1 + np.arange(ni) * dlo + 180.0) % 360.0) - 180.0
    # recorte con margen y orden ascendente
    ok_la = np.where((lats >= dominio["lat0"] - margen) & (lats <= dominio["lat1"] + margen))[0]
    ok_lo = np.where((lons >= dominio["lon0"] - margen) & (lons <= dominio["lon1"] + margen))[0]
    if not len(ok_la) or not len(ok_lo):
        return None
    sub = vals[np.ix_(ok_la, ok_lo)]
    la, lo = lats[ok_la], lons[ok_lo]
    i1, i2 = np.argsort(la), np.argsort(lo)
    return Campo(la[i1].astype("float64"), lo[i2].astype("float64"), sub[np.ix_(i1, i2)])


# ---------------------------------------------------------------- lluvia acumulada -> mm por hora
def tasas(acum, horas):
    """acum[k] = lluvia acumulada (mm) desde el inicio hasta horas[k]. Devuelve mm/h del tramo que termina en cada paso."""
    out = [None] * len(horas)
    for k in range(len(horas)):
        if k == 0 or acum[k] is None or acum[k - 1] is None:
            out[k] = None if k else (np.zeros_like(acum[0]) if acum[0] is not None else None)
            continue
        out[k] = np.maximum(acum[k] - acum[k - 1], 0.0) / float(horas[k] - horas[k - 1])
    return out


# ---------------------------------------------------------------- paquete binario
_ULTIMO = {}   # lo último que se empaquetó, para la verificación (ver verificar())


def armar_paquete(modelo, corrida, pasos_ts, lats, lons, datos, extra=None):
    """
    datos: {clave: np.array [paso, lat, lon] (float, NaN = falta)} en la grilla lats x lons (ascendentes, paso regular).
    Formato: 'PMDP' + uint32 largo de la cabecera + cabecera JSON + teselas (int16 little-endian, gzip),
    cada tesela con las variables en el orden de la cabecera: [variable][paso][lat][lon].
    """
    _ULTIMO.clear()
    _ULTIMO.update(modelo=modelo, corrida=corrida, pasos=list(pasos_ts), lats=lats, lons=lons, datos=datos)
    claves = [k for k in datos.keys() if k in VARS]
    dla = float(lats[1] - lats[0]) if len(lats) > 1 else 0.25
    dlo = float(lons[1] - lons[0]) if len(lons) > 1 else 0.25
    q = {}
    for k in claves:
        esc, off = VARS[k]
        a = np.asarray(datos[k], dtype="float64")
        x = np.where(np.isfinite(a), np.clip(np.round((a - off) / esc), -32767, 32767), FALTA)
        q[k] = x.astype("<i2")
    blobs, teselas, pos = [], {}, 0
    nti = int(round((DOMINIO["lat1"] - DOMINIO["lat0"]) / TESELA))
    ntj = int(round((DOMINIO["lon1"] - DOMINIO["lon0"]) / TESELA))
    for i in range(nti):
        la0 = DOMINIO["lat0"] + i * TESELA
        ja = max(0, int(np.searchsorted(lats, la0 - 1e-6, "right")) - 1)
        jb = min(len(lats) - 1, int(np.searchsorted(lats, la0 + TESELA + 1e-6, "left")))
        for j in range(ntj):
            lo0 = DOMINIO["lon0"] + j * TESELA
            ia = max(0, int(np.searchsorted(lons, lo0 - 1e-6, "right")) - 1)
            ib = min(len(lons) - 1, int(np.searchsorted(lons, lo0 + TESELA + 1e-6, "left")))
            if jb < ja or ib < ia:
                continue
            bloque = np.stack([q[k][:, ja:jb + 1, ia:ib + 1] for k in claves])
            if not (bloque != FALTA).any():
                continue
            b = gzip.compress(np.ascontiguousarray(bloque).tobytes(), compresslevel=6)
            teselas["%d_%d" % (i, j)] = [pos, len(b), round(float(lats[ja]), 5), dla, jb - ja + 1, round(float(lons[ia]), 5), dlo, ib - ia + 1]
            blobs.append(b)
            pos += len(b)
    cab = {"v": 1, "modelo": modelo, "corrida": corrida, "emitido": int(time.time()), "pasos": [int(x) for x in pasos_ts],
           "vars": [{"k": k, "esc": VARS[k][0], "off": VARS[k][1]} for k in claves], "dominio": DOMINIO, "tesela": TESELA,
           "teselas": teselas}
    if extra:
        cab.update(extra)
    cj = json.dumps(cab, separators=(",", ":")).encode("utf-8")
    return b"PMDP" + struct.pack("<I", len(cj)) + cj + b"".join(blobs)


def leer_paquete(b):
    """Para las pruebas: abre un paquete y devuelve (cabecera, función que da el bloque de una tesela)."""
    assert b[:4] == b"PMDP"
    n = struct.unpack("<I", b[4:8])[0]
    cab = json.loads(b[8:8 + n])
    base = 8 + n

    def tesela(clave):
        off, ln, la0, dla, nla, lo0, dlo, nlo = cab["teselas"][clave]
        a = np.frombuffer(gzip.decompress(b[base + off:base + off + ln]), dtype="<i2")
        return a.reshape(len(cab["vars"]), len(cab["pasos"]), nla, nlo)
    return cab, tesela


def enviar(modelo, corrida, paquete):
    """Manda el paquete al worker, firmado. Con CLIMA_SIN_ENVIO=1 lo guarda en disco."""
    nombre = "paquete-%s-%s.bin" % (modelo, corrida)
    if SIN_ENVIO:
        with open(nombre, "wb") as f:
            f.write(paquete)
        log("Guardado", nombre, "(%.1f MB)" % (len(paquete) / 1e6))
        return True
    if not WORKER or not SECRETO:
        log("Faltan CLIMA_WORKER_URL o CLIMA_SECRETO")
        return False
    firma = hmac.new(SECRETO.encode("utf-8"), paquete, hashlib.sha256).hexdigest()
    url = "%s/interno/paquete?modelo=%s&corrida=%s" % (WORKER, modelo, corrida)
    for k in range(3):
        try:
            req = urllib.request.Request(url, data=paquete, method="POST",
                                         headers={"Content-Type": "application/octet-stream", "X-Firma": firma, **UA})
            with urllib.request.urlopen(req, timeout=180) as r:
                log("Worker:", r.status, r.read()[:200].decode("utf-8", "replace"))
            try:
                verificar(modelo, corrida)
            except Exception as e:   # la verificación nunca frena el envío del pronóstico
                log("Verificación: no se pudo registrar:", str(e)[:200])
            return True
        except urllib.error.HTTPError as e:
            log("Worker respondió", e.code, e.read()[:300].decode("utf-8", "replace"))
            if e.code in (400, 401, 413):
                return False
        except Exception as e:
            log("No se pudo enviar:", e)
        time.sleep(5 + 10 * k)
    return False


def ya_esta(modelo, corrida):
    """Pregunta al worker si esa corrida ya llegó (para no repetir trabajo en las corridas programadas)."""
    if not WORKER or SIN_ENVIO:
        return False
    try:
        with urllib.request.urlopen(urllib.request.Request(WORKER + "/v1/corridas", headers=UA), timeout=20) as r:
            j = json.loads(r.read())
        return any(x.get("modelo") == modelo and x.get("corrida") == corrida for x in j.get("corridas", []))
    except Exception:
        return False


def leer_idx_noaa(texto):
    """Líneas tipo '12:345678:d=2026112812:UGRD:10 m above ground:3 hour fcst:' -> [[inicio, fin, var, nivel, plazo]]"""
    filas = []
    for ln in texto.splitlines():
        p = ln.split(":")
        if len(p) < 5 or not p[1].isdigit():
            continue
        filas.append([int(p[1]), None, p[3], p[4], p[5] if len(p) > 5 else ""])
    for i in range(len(filas) - 1):
        filas[i][1] = filas[i + 1][0] - 1
    return filas


RE_VENTANA = re.compile(r"^(\d+)-(\d+) hour (ave|acc)")


# ============================================================ VERIFICACIÓN (23/12)
# Cuando sale una corrida, se guarda lo que pronostica para los aeropuertos del país (los que manda METAR), a 6, 12, 24,
# 36, 48 y 72 horas. El worker después lo cruza con lo medido. Solo las corridas de 00 y 12 UTC (alcanza y gasta menos).
VERIF_MODELOS = {"IFS", "AIFS", "GFS", "GEFS", "ICON", "GEM", "ARPEGE", "WRF"}
VERIF_PLAZOS = [6, 12, 24, 36, 48, 72]


def _bilineal(A, lats, lons, la, lo):
    """Valor en (la, lo) de una grilla regular ascendente; con esquinas sin dato, promedia las que hay."""
    if not (lats[0] <= la <= lats[-1] and lons[0] <= lo <= lons[-1]):
        return None
    fy = (la - lats[0]) / (lats[1] - lats[0]); fx = (lo - lons[0]) / (lons[1] - lons[0])
    i, j = min(int(fy), len(lats) - 2), min(int(fx), len(lons) - 2)
    dy, dx = fy - i, fx - j
    w = np.array([(1 - dy) * (1 - dx), (1 - dy) * dx, dy * (1 - dx), dy * dx])
    v = np.array([A[i, j], A[i, j + 1], A[i + 1, j], A[i + 1, j + 1]], dtype="float64")
    ok = np.isfinite(v)
    if not ok.any() or w[ok].sum() <= 0:
        return None
    return float((v[ok] * w[ok]).sum() / w[ok].sum())


def verificar(modelo, corrida):
    U = dict(_ULTIMO)
    if modelo not in VERIF_MODELOS or U.get("modelo") != modelo or U.get("corrida") != corrida or int(corrida[8:10]) not in (0, 12):
        return
    if not WORKER or not SECRETO:
        return
    with urllib.request.urlopen(urllib.request.Request(WORKER + "/v1/verif/estaciones", headers=UA), timeout=20) as r:
        est = json.loads(r.read()).get("estaciones") or []
    if not est:
        log("Verificación: el worker todavía no tiene la lista de aeropuertos.")
        return
    lats, lons, D = np.asarray(U["lats"], "float64"), np.asarray(U["lons"], "float64"), U["datos"]
    base = calendar.timegm(time.strptime(corrida, "%Y%m%d%H"))
    pasos = [int(x) for x in U["pasos"]]
    arr = {k: np.asarray(D[k], dtype="float64") for k in ("u", "v", "t", "pp", "nub", "nub_b", "nub_m", "nub_a", "v50", "t50", "raf") if k in D}
    puntos = []
    for e in est:
        la, lo = float(e["lat"]), float(e["lng"])
        filas = []
        for pl in VERIF_PLAZOS:
            ts = base + pl * 3600
            if ts not in pasos:
                continue
            k = pasos.index(ts)
            g = lambda c: _bilineal(arr[c][k], lats, lons, la, lo) if c in arr else None
            vel = dr = None
            if "u" in arr and "v" in arr:
                u, v = g("u"), g("v")
                if u is not None and v is not None:
                    vel = math.hypot(u, v) * 3.6
                    dr = (math.degrees(math.atan2(-u, -v)) + 360) % 360 if math.hypot(u, v) >= 0.05 else None
            elif "v50" in arr:
                x = g("v50"); vel = x * 3.6 if x is not None else None
            tt = g("t") if "t" in arr else g("t50")
            mm = g("pp")
            b, m, a = g("nub_b"), g("nub_m"), g("nub_a")
            if b is not None or m is not None:   # nubes que tapan el sol, igual que la app
                f = lambda x, q: 1 - min(100, max(0, x or 0)) / 100 * q
                nub = 100 * (1 - f(b, 1) * f(m, 1) * f(a, 1 / 3))
            else:
                nub = g("nub")
            if vel is None and tt is None:
                continue
            raf = g("raf")   # 28/12: la ráfaga, para calificarla contra el METAR (m/s → km/h)
            raf = raf * 3.6 if raf is not None and math.isfinite(raf) else None
            r = lambda x, d=1: None if x is None or not math.isfinite(x) else round(x, d)
            filas.append([time.strftime("%Y-%m-%dT%H", time.gmtime(ts - 3 * 3600)), pl, r(vel), r(dr, 0), r(tt), r(mm, 2), r(nub, 0), r(raf)])
        if filas:
            puntos.append({"id": e["id"], "v": filas})
    if not puntos:
        log("Verificación: ningún aeropuerto cae en la grilla.")
        return
    cuerpo = json.dumps({"modelo": modelo, "corrida": corrida, "puntos": puntos}, separators=(",", ":")).encode("utf-8")
    firma = hmac.new(SECRETO.encode("utf-8"), cuerpo, hashlib.sha256).hexdigest()
    req = urllib.request.Request(WORKER + "/interno/verif", data=cuerpo, method="POST",
                                 headers={"Content-Type": "application/json", "X-Firma": firma, **UA})
    with urllib.request.urlopen(req, timeout=60) as r:
        log("Verificación:", len(puntos), "aeropuertos ·", r.read()[:120].decode("utf-8", "replace"))
