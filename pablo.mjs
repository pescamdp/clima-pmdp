// Calificación de Pablo (25/12): arma el pronóstico final de Pablo, igual que lo ve la gente en la app, para cada lugar
// donde se mide (aeropuertos y estaciones del SMN), y lo manda al registro de verificación como si fuera un modelo más
// ("PABLO"). Así se puede comparar el resultado combinado contra cada modelo solo. Pablo no pesa en su propio cálculo.
//
// Usa el motor de la página (se baja del sitio en cada corrida: siempre es la versión publicada) y los mismos datos que la
// app: los modelos (clima-api), el aeropuerto y el SMN cercanos (pizarrón) y la verificación de los modelos.
// Desde el 26/12 se califica sin las correcciones por lo medido: el TAF y el SMN cuentan como fuentes, pero la lectura del
// aeropuerto no se aplica (es con lo que después se compara).
// Secretos (los carga GitHub): CLIMA_WORKER_URL y CLIMA_SECRETO, los mismos del proceso de los modelos.
import { createHmac } from "node:crypto";

const SITIO = process.env.PABLO_SITIO || "https://pescamardelplata.app";
const PIZ = process.env.PABLO_PIZARRON || "https://pizarron-api.eugeboato.workers.dev";
const WORKER = (process.env.CLIMA_WORKER_URL || "").replace(/\/$/, ""), SECRETO = process.env.CLIMA_SECRETO || "";
const PLAZOS = [6, 12, 24, 36, 48, 72];
const H = 3600;
const aviso = (t) => console.log("::warning::" + t);
if (!WORKER || !SECRETO) { console.error("Faltan CLIMA_WORKER_URL o CLIMA_SECRETO"); process.exit(1); }

async function traer(url, ms = 25000, json = true) {
  for (let i = 0; i < 2; i++) {
    try {
      const r = await fetch(url, { headers: { "User-Agent": "PescaMDP-pablo/1.0 (+https://pescamardelplata.app)" }, signal: AbortSignal.timeout(ms) });
      if (r.ok) return json ? await r.json() : await r.text();
      if (r.status < 500) return null;
    } catch (e) { /* se reintenta una vez */ }
    await new Promise((r) => setTimeout(r, 3000));
  }
  return null;
}

/* 1) el motor publicado */
const fuente = await traer(SITIO + "/clima/nuevo/motor.js?v=" + Date.now(), 30000, false);
if (!fuente || !/calcular/.test(fuente)) { aviso("No se pudo bajar el motor del sitio (" + SITIO + "). Se reintenta en la próxima corrida."); process.exit(0); }
const mod = { exports: {} };
new Function("module", "exports", "window", fuente)(mod, mod.exports, undefined);
const M = mod.exports;
if (typeof M.calcular !== "function") { aviso("El motor bajado no trae la función de cálculo."); process.exit(0); }

/* 2) dónde se mide */
const est = ((await traer(WORKER + "/v1/verif/estaciones")) || {}).estaciones || [];
if (!est.length) { aviso("El worker todavía no tiene la lista de lugares de medición."); process.exit(0); }

const ahora = Math.floor(Date.now() / 1000), emision = Math.floor(ahora / H) * H;
const corrida = new Date(emision * 1000).toISOString().slice(0, 13).replace(/[-T]/g, "");
const local = (ts) => new Date((ts - 3 * H) * 1000).toISOString().slice(0, 13);
const r1 = (x, d = 1) => (x == null || !isFinite(x) ? null : Math.round(x * 10 ** d) / 10 ** d);

/* 3) Pablo en cada lugar (de a 3 a la vez, para no cargar los servidores) */
async function pabloEn(e) {
  const la3 = Number(e.lat).toFixed(3), lo3 = Number(e.lng).toFixed(3);
  const [punto, cercano, smn, verifViejo, verifNuevo] = await Promise.all([
    traer(WORKER + "/v1/punto?lat=" + la3 + "&lng=" + lo3, 30000),
    traer(PIZ + "/api/clima/cercano?lat=" + la3 + "&lng=" + lo3),
    traer(PIZ + "/api/clima/smn-pron?lat=" + la3 + "&lng=" + lo3),
    traer(PIZ + "/api/clima/verif?lat=" + la3 + "&lng=" + lo3),
    traer(WORKER + "/v1/verif?lat=" + la3 + "&lng=" + lo3),
  ]);
  if (!punto || !punto.ok) return null;
  const E = { ahora, lugar: { lat: Number(e.lat), lng: Number(e.lng), nombre: e.nombre, mira: null }, punto,
    /* sinMedido (26/12): se califica el pronóstico propio de Pablo (cómo combina y cuánto confía en cada fuente), sin las
       correcciones por lo que mide el aeropuerto, que salen de la realidad y no de la forma de pronosticar */
    sinMedido: true,
    cercano: cercano && cercano.ok ? cercano : null, smn: smn && smn.ok ? smn : null, alertas: { alertas: [] }, mareas: null, rayos: null,
    verif: { lista: [verifNuevo && verifNuevo.ok && verifNuevo.hay ? verifNuevo : null, verifViejo && verifViejo.ok && verifViejo.hay ? verifViejo : null] } };
  let R; try { R = M.calcular(E); } catch (x) { console.log("Error del motor en", e.id, String(x && x.message || x)); return null; }
  const porTs = {}; (R.horas || []).forEach((c) => { porTs[c.ts] = c; });
  const v = [];
  for (const pl of PLAZOS) {
    const c = porTs[emision + pl * H];
    if (!c || !c.n || (c.vel == null && c.temp == null)) continue;
    v.push([local(emision + pl * H), pl, r1(c.vel), r1(c.dir, 0), r1(c.temp), r1(c.mm, 2), r1(c.nubes, 0), r1(c.raf != null ? c.raf : c.rafEsp)]);   // 28/12: con la ráfaga
  }
  return v.length ? { id: e.id, v } : null;
}
const puntos = [];
let i = 0, fallas = 0;
await Promise.all(Array.from({ length: 3 }, async () => {
  while (i < est.length) { const e = est[i++]; const p = await pabloEn(e).catch(() => null); if (p) puntos.push(p); else fallas++; }
}));
console.log("Pablo armado en", puntos.length, "de", est.length, "lugares", fallas ? "(" + fallas + " sin datos)" : "");
if (!puntos.length) { aviso("No se pudo armar el pronóstico de Pablo en ningún lugar."); process.exit(0); }

/* 4) al registro, firmado como los paquetes */
const cuerpo = JSON.stringify({ modelo: "PABLO", corrida, puntos });
const firma = createHmac("sha256", SECRETO).update(cuerpo).digest("hex");
const r = await fetch(WORKER + "/interno/verif", { method: "POST", headers: { "Content-Type": "application/json", "X-Firma": firma }, body: cuerpo, signal: AbortSignal.timeout(60000) });
console.log("Registro:", r.status, (await r.text()).slice(0, 160));
if (r.status === 401) process.exit(1);   // clave mal cargada: lo tiene que arreglar una persona
