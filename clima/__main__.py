"""
Uso:  python -m clima MODELO [CORRIDA]
  MODELO : IFS, AIFS, IFS-OLAS, GFS, GFS-OLAS, GEFS, ICON, GEM, ARPEGE, WRF, GEM-OLAS, ICON-OLAS, MF-OLAS  (o "todos")
  CORRIDA: AAAAMMDDHH (opcional). Sin corrida toma la última publicada y, si ya llegó al worker, no hace nada.
Variables de entorno: CLIMA_WORKER_URL y CLIMA_SECRETO (secretos del repositorio). CLIMA_SIN_ENVIO=1 guarda el paquete
en disco en vez de mandarlo.
"""
import sys

from . import arpege, comun as C, ecmwf, gem, icon, mfwam, noaa, olas_extra, wrf

MODELOS = {
    "IFS": lambda c: ecmwf.correr("IFS", c), "AIFS": lambda c: ecmwf.correr("AIFS", c), "IFS-OLAS": lambda c: ecmwf.correr("IFS-OLAS", c),
    "GFS": lambda c: noaa.correr_gfs("GFS", c), "GFS-OLAS": lambda c: noaa.correr_gfs("GFS-OLAS", c), "GEFS": lambda c: noaa.correr_gefs("GEFS", c),
    "ICON": lambda c: icon.correr("ICON", c), "GEM": lambda c: gem.correr("GEM", c),
    "ARPEGE": lambda c: arpege.correr("ARPEGE", c), "WRF": lambda c: wrf.correr("WRF", c),
    # olas (23/12): Canadá (GDWPS), Alemania (GWAM) y Météo-France (MFWAM, solo con cuenta de Copernicus Marine)
    "GEM-OLAS": lambda c: olas_extra.correr_gdwps("GEM-OLAS", c), "ICON-OLAS": lambda c: olas_extra.correr_gwam("ICON-OLAS", c),
    "MF-OLAS": lambda c: mfwam.correr("MF-OLAS", c),
}


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(2)
    pedido = sys.argv[1].strip().upper()
    corrida = sys.argv[2].strip() if len(sys.argv) > 2 and sys.argv[2].strip() else None
    lista = list(MODELOS) if pedido == "TODOS" else [pedido]
    malos = []
    for m in lista:
        if m not in MODELOS:
            C.log("Modelo desconocido:", m)
            sys.exit(2)
        try:
            if not MODELOS[m](corrida):
                malos.append(m)
        except Exception as e:
            import traceback
            traceback.print_exc()
            malos.append(m)
    if malos:
        C.log("Con problemas:", malos)
        sys.exit(1)
    C.log("Listo.")


main()
