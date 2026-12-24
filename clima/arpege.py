# ARPEGE global 0,25° de Météo-France (Licence Ouverte 2.0).
# Los archivos vienen en paquetes grandes (más de 1 GB por grupo de horas) y sin índice. Para no bajar todo,
# se recorre el archivo leyendo solo el comienzo de cada mensaje (unos cientos de bytes), se identifica la
# variable y la hora, y después se bajan nada más que los mensajes que hacen falta.
import concurrent.futures as cf
import http.client
import os
import urllib.parse

import numpy as np

from . import comun as C

BASE = os.environ.get("ARPEGE_BASE", "https://meteofrance-pnt.s3.rbx.io.cloud.ovh.net/pnt").rstrip("/")
GRUPOS = ["000H024H", "025H048H", "049H072H"]
HORAS = [0, 6, 12, 18]
PASOS = C.PASOS

# (disciplina, categoría, número) -> variable. Nivel: 103 = altura sobre el suelo (en metros), 101 = nivel del mar.
TABLA = {
    (0, 3, 1): "p", (0, 3, 0): "p_alt",
    (0, 2, 2): "u", (0, 2, 3): "v",
    (0, 2, 22): "raf", (0, 2, 23): "rafu", (0, 2, 24): "rafv",
    (0, 0, 0): "t", (0, 1, 1): "hr", (0, 0, 6): "td",
    (0, 6, 1): "nub",
    # lluvia: total (8) o, si no viene, lluvia (65) + nieve (66 o 29) — en agua equivalente, kg/m² = mm
    (0, 1, 8): "acum", (0, 1, 52): "acum", (0, 1, 65): "acum_lluvia", (0, 1, 66): "acum_nieve", (0, 1, 29): "acum_nieve",
}
ALTURA = {"u": 10, "v": 10, "raf": 10, "rafu": 10, "rafv": 10, "t": 2, "hr": 2, "td": 2}
UNIDAD_H = {0: 1 / 60.0, 1: 1.0, 2: 24.0, 10: 3.0, 11: 6.0, 12: 12.0, 13: 1 / 3600.0}


def url(c, grupo, paquete="SP1"):
    f = c.strftime("%Y-%m-%dT%H") + ":00:00Z"
    return "%s/%s/arpege/025/%s/arpege__025__%s__%s__%s.grib2" % (BASE, f, paquete, paquete, grupo, f)


class Lector:
    """Pedidos por rango sobre una misma conexión (mucho más rápido que abrir una por pedido)."""

    def __init__(self, u):
        p = urllib.parse.urlsplit(u)
        self.tipo = http.client.HTTPSConnection if p.scheme == "https" else http.client.HTTPConnection
        self.host, self.ruta, self.con = p.netloc, p.path, None

    def rango(self, a, b):
        for k in range(4):
            try:
                if self.con is None:
                    self.con = self.tipo(self.host, timeout=60)
                self.con.request("GET", self.ruta, headers={"Range": "bytes=%d-%d" % (a, b), "User-Agent": C.UA["User-Agent"]})
                r = self.con.getresponse()
                d = r.read()
                if r.status in (200, 206):
                    return d if r.status == 206 else d[a:b + 1]
                if r.status in (403, 404, 416):
                    return None
            except Exception:
                try:
                    self.con.close()
                except Exception:
                    pass
                self.con = None
        return None


def cabecera(b):
    """Lee las secciones 0 a 4 de un mensaje GRIB2. Devuelve (largo total, descripción o None)."""
    if len(b) < 16 or b[:4] != b"GRIB" or b[7] != 2:
        return None, None
    disc, total = b[6], int.from_bytes(b[8:16], "big")
    p, s4 = 16, None
    while p + 5 <= len(b):
        ln, num = int.from_bytes(b[p:p + 4], "big"), b[p + 4]
        if ln <= 0 or num > 7:
            break
        if num == 4:
            s4 = b[p:p + ln] if p + ln <= len(b) else None
            break
        if num >= 5:
            break
        p += ln
    if s4 is None or len(s4) < 34:
        return total, None
    plantilla = int.from_bytes(s4[7:9], "big")
    cat, num = s4[9], s4[10]
    u = UNIDAD_H.get(s4[17])
    ft = int.from_bytes(s4[18:22], "big")
    sup, esc, val = s4[22], s4[23], int.from_bytes(s4[24:28], "big")
    if u is None:
        return total, None
    nivel = None
    if val != 0xFFFFFFFF and esc != 255:
        e = esc - 256 if esc > 127 else esc
        nivel = val / (10.0 ** e)
    ini = fin = ft * u
    estad = None
    if plantilla == 8 and len(s4) >= 53:
        ur = UNIDAD_H.get(s4[48])
        if ur is None:
            return total, None
        fin = ini + int.from_bytes(s4[49:53], "big") * ur
        estad = s4[46]   # 1 = acumulado
    return total, {"clave": (disc, cat, num), "sup": sup, "nivel": nivel, "ini": round(ini, 3), "fin": round(fin, 3), "plantilla": plantilla, "estad": estad}


def inventario(u):
    """Recorre el archivo y devuelve [(desde, largo, descripción)]."""
    L, off, out = Lector(u), 0, []
    while True:
        b = L.rango(off, off + 2047)
        if not b:
            break
        total, d = cabecera(b)
        if not total:
            break
        out.append((off, total, d))
        off += total
    return out


def variable(d):
    if d is None:
        return None
    v = TABLA.get(d["clave"])
    if v is None:
        return None
    if v in ALTURA and not (d["sup"] == 103 and d["nivel"] is not None and abs(d["nivel"] - ALTURA[v]) < 0.5):
        return None
    if v in ("p", "p_alt") and d["sup"] != 101:
        return None
    return v


def disponible(c):
    return all(C.pedir(url(c, g), cabeza=True) for g in GRUPOS)


def correr(modelo="ARPEGE", corrida=None):
    cands = [C.corrida_dt(corrida)] if corrida else C.ultimas_corridas(HORAS, n=3, demora_min=4)
    c = next((x for x in cands if disponible(x)), None)
    if c is None:
        C.log("ARPEGE: no hay una corrida completa publicada todavía.")
        return False
    corr = c.strftime("%Y%m%d%H")
    if not corrida and C.ya_esta(modelo, corr):
        C.log(modelo, corr, "ya estaba en el worker; nada que hacer.")
        return True
    C.log("ARPEGE corrida", corr)

    with cf.ThreadPoolExecutor(max_workers=3) as pool:
        inv = dict(zip(GRUPOS, pool.map(lambda g: inventario(url(c, g)), GRUPOS)))
    total = sum(len(x) for x in inv.values())
    C.log("ARPEGE: mensajes en los archivos", total)
    if not total:
        return False

    quiero = set(PASOS)
    pedidos, vistos_otros = [], set()
    for g, filas in inv.items():
        for off, ln, d in filas:
            v = variable(d)
            if v is None:
                if d:
                    vistos_otros.add((d["clave"], d["sup"], d["nivel"], d["plantilla"]))
                continue
            paso = d["fin"]
            if v.startswith("acum"):
                if d["fin"] <= PASOS[-1]:
                    pedidos.append((g, off, ln, v, d["ini"], d["fin"]))
            elif paso in quiero:
                pedidos.append((g, off, ln, v, paso, paso))
    tipos = sorted({p[3] for p in pedidos})
    C.log("ARPEGE: mensajes a bajar", len(pedidos), "· variables", tipos)
    # registro de lo que hay de humedad/precipitación (categoría 1) en los archivos, para poder revisar la lluvia
    prec = {}
    for filas in inv.values():
        for _, _, d in filas:
            if d and d["clave"][0] == 0 and d["clave"][1] == 1:
                k = (d["clave"][2], d["plantilla"], d.get("estad"))
                prec.setdefault(k, []).append((d["ini"], d["fin"]))
    C.log("ARPEGE: precipitación en los archivos (número, plantilla, proceso): " +
          "; ".join("%s x%d ej. %s" % (k, len(v), sorted(v)[1:4]) for k, v in sorted(prec.items())) if prec else "ARPEGE: no vino ningún campo de precipitación")
    if "u" not in tipos or "t" not in tipos:
        C.log("ARPEGE: no se reconocieron las variables. Ejemplos vistos:", sorted(vistos_otros)[:30])
        return False

    def bajar(lote):
        L = Lector(url(c, lote[0][0]))
        res = []
        for g, off, ln, v, a, b in lote:
            m = L.rango(off, off + ln - 1)
            f = C.leer_grib(m) if m and len(m) == ln else None
            res.append((v, a, b, f))
        return res

    lotes = [pedidos[k::12] for k in range(12)]
    lotes = [sorted(x, key=lambda p: p[0]) for x in lotes if x]
    # cada hilo usa una conexión por archivo; se agrupa por archivo para reutilizarla
    porg = []
    for lote in lotes:
        for g in GRUPOS:
            sub = [p for p in lote if p[0] == g]
            if sub:
                porg.append(sub)
    R = {}
    with cf.ThreadPoolExecutor(max_workers=12) as pool:
        for res in pool.map(bajar, porg):
            for v, a, b, f in res:
                if f is not None:
                    R[(v, a, b)] = f
    C.log("ARPEGE: mensajes leídos", len(R), "de", len(pedidos))

    ok = [h for h in PASOS if ("u", h, h) in R and ("t", h, h) in R]
    if len(ok) < len(PASOS) * 0.8:
        C.log("ARPEGE: faltan pasos", sorted(set(PASOS) - set(ok)))
        return False
    ref = R[("u", ok[-1], ok[-1])]
    lats, lons = ref.lats, ref.lons
    vacio = np.full((len(lats), len(lons)), np.nan, "float32")

    def pila(v):
        return np.stack([R[(v, h, h)].v if (v, h, h) in R else vacio for h in ok]).astype("float64")

    datos = {"u": pila("u"), "v": pila("v")}
    t = pila("t")
    t = t - 273.15 if np.nanmean(t) > 150 else t
    datos["t"] = t
    if "td" in tipos:
        td = pila("td")
        datos["td"] = td - 273.15 if np.nanmean(td) > 150 else td
    elif "hr" in tipos:
        hr = np.clip(pila("hr"), 1, 100)
        gam = np.log(hr / 100.0) + 17.62 * t / (243.12 + t)
        datos["td"] = 243.12 * gam / (17.62 - gam)
    for k in ("p", "p_alt"):
        if k in tipos:
            p = pila(k)
            datos["p"] = p / 100.0 if np.nanmean(p) > 5000 else p
            break
    if "raf" in tipos:
        datos["raf"] = pila("raf")
    elif "rafu" in tipos and "rafv" in tipos:
        datos["raf"] = np.hypot(pila("rafu"), pila("rafv"))
    if "nub" in tipos:
        n = pila("nub")
        datos["nub"] = n * 100.0 if np.nanmax(n) <= 1.0001 else n
    pp = lluvia_total(R, tipos, ok, vacio)
    if pp is not None:
        datos["pp"] = pp
        C.log("ARPEGE: lluvia armada · máximo en la región %.1f mm/h" % float(np.nanmax(pp)))
    paq = C.armar_paquete("ARPEGE", corr, [C.ts(c) + h * 3600 for h in ok], lats, lons, datos, {"fuente": "Météo-France"})
    C.log("ARPEGE: paquete de %.1f MB" % (len(paq) / 1e6))
    return C.enviar("ARPEGE", corr, paq)


def acumulados(R, v, pasos, vacio):
    """Lluvia acumulada desde el inicio en cada paso, con lo que venga:
    - tramos desde el inicio (0 a h), lo normal;
    - mensajes sin tramo (de h a h) que ya traen el acumulado;
    - tramos parciales (de a a b) que se van sumando.
    Si los mensajes sin tramo no crecen con las horas, son lo de cada paso y se suman."""
    tramos = {(float(a), float(b)): f.v.astype("float64") for (k, a, b), f in R.items() if k == v}
    if not tramos:
        return None
    A = {0.0: np.zeros_like(vacio, dtype="float64")}
    inst = sorted(b for (a, b) in tramos if a == b and b > 0)
    for (a, b), x in tramos.items():
        if a == 0.0 and b > 0:
            A[b] = x
    if inst and len(inst) >= len(tramos) * 0.5:
        # un acumulado nunca baja: si en una parte de la grilla baja de un paso al siguiente, es lo de cada paso
        bajan = max(float(np.mean(np.nan_to_num(tramos[(inst[i], inst[i])]) < np.nan_to_num(tramos[(inst[i - 1], inst[i - 1])]) - 0.05))
                    for i in range(1, len(inst))) if len(inst) > 1 else 0.0
        if bajan > 0.002:
            C.log("ARPEGE: %s viene por paso y no acumulado; se suma." % v)
            suma = np.zeros_like(vacio, dtype="float64")
            for b in inst:
                suma = suma + np.nan_to_num(tramos[(b, b)])
                A[b] = suma.copy()
        else:
            for b in inst:
                A.setdefault(b, tramos[(b, b)])
    for b in sorted({b for _, b in tramos}):
        if b in A:
            continue
        for (a, bb), x in tramos.items():
            if bb == b and a != b and a in A:
                A[b] = A[a] + x
                break
    acum = [A.get(float(h)) for h in pasos]
    if sum(x is not None for x in acum) < len(pasos) * 0.6:
        C.log("ARPEGE: no se pudo armar %s (tramos vistos: %d, ej. %s)" % (v, len(tramos), sorted(tramos)[:5]))
        return None
    return acum


def lluvia_total(R, tipos, pasos, vacio):
    """Lluvia en mm/h de cada tramo: el total si viene; si no, lluvia + nieve (lo que haya)."""
    if "acum" in tipos:
        acum = acumulados(R, "acum", pasos, vacio)
    else:
        partes = [acumulados(R, k, pasos, vacio) for k in ("acum_lluvia", "acum_nieve") if k in tipos]
        partes = [p_ for p_ in partes if p_ is not None]
        if not partes:
            return None
        acum = []
        for k in range(len(pasos)):
            xs = [p_[k] for p_ in partes if p_[k] is not None]
            acum.append(sum(xs) if len(xs) == len(partes) else None)
    if acum is None:
        return None
    tz = C.tasas(acum, pasos)
    return np.stack([x if x is not None else vacio for x in tz])
