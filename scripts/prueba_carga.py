"""
Prueba de carga ligera de la API en la nube (HU-44.1b).

Verifica los dos criterios de la HU-44 sobre Render + Supabase:
  - Disponibilidad >= 99 %: peticiones respondidas sin error del servidor
    (código < 500) y sin fallas de conexión ni de tiempo de espera.
  - Tiempo de respuesta <= 1.5 s: se evalúa el percentil 95 (el 95 % de las
    peticiones debe tardar como máximo eso).

Antes de medir hace una petición de "calentamiento" que no cuenta: en el plan
gratis, Render apaga el servidor tras 15 minutos sin uso y la primera
petición tarda cerca de un minuto en encenderlo.

Uso (desde la raíz del back, con el venv activo):

    python -m scripts.prueba_carga
    python -m scripts.prueba_carga --peticiones 300 --concurrencia 15

Con sesión, para medir también los endpoints protegidos y el dashboard:
copia el "access_token" del navegador (F12 > Application > Local Storage,
en la página de Nexo) y guárdalo SOLO en la terminal, nunca en un archivo:

    PowerShell:  $env:NEXO_TOKEN="eyJ..."
    Bash:        export NEXO_TOKEN="eyJ..."
    python -m scripts.prueba_carga --rol ADMIN

El token dura 30 minutos. El reporte en Markdown NO incluye el token.
Devuelve código de salida 0 si cumple los dos criterios y 1 si no.
"""

import argparse
import os
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from itertools import cycle, islice

import requests
from requests.adapters import HTTPAdapter

URL_POR_DEFECTO = "https://nexo-api-sq3j.onrender.com"
LIMITE_SEGUNDOS = 1.5
DISPONIBILIDAD_MINIMA = 99.0
TIEMPO_CALENTAMIENTO = 90  # segundos: cubre el arranque en frío de Render
TIEMPO_PETICION = 30

# Endpoints públicos: se miden siempre.
ENDPOINTS_PUBLICOS = ["/api/salud/"]

# Endpoints que requieren sesión (con NEXO_TOKEN). Son lecturas: no cambian datos.
ENDPOINTS_CON_SESION = [
    "/api/conferencias/vigente/",
    "/api/lineas-tematicas/",
    "/api/conferencias/",
]

DASHBOARD_POR_ROL = {
    "ADMIN": "/api/dashboard/admin/",
    "COMITE": "/api/dashboard/comite/",
    "AUTOR": "/api/dashboard/autor/",
}


@dataclass
class Resultado:
    """Una petición medida."""

    endpoint: str
    segundos: float
    codigo: int | None  # None: no hubo respuesta (conexión o tiempo de espera)
    error: str = ""

    @property
    def disponible(self):
        """El servidor respondió y no fue un error suyo (5xx)."""
        return self.codigo is not None and self.codigo < 500


def endpoints_a_medir(token, rol):
    """Lista de endpoints: los públicos y, con token, los protegidos y el dashboard del rol."""
    rutas = list(ENDPOINTS_PUBLICOS)
    if token:
        rutas += ENDPOINTS_CON_SESION
        if rol in DASHBOARD_POR_ROL:
            rutas.append(DASHBOARD_POR_ROL[rol])
    return rutas


def encabezados(token, rol):
    """Encabezados de cada petición. Sin token, solo se aceptan respuestas JSON."""
    datos = {"Accept": "application/json"}
    if token:
        datos["Authorization"] = f"Bearer {token}"
        datos["X-Rol-Activo"] = rol
    return datos


def medir(sesion, url_base, endpoint, cabeceras, tiempo_maximo=TIEMPO_PETICION):
    """Hace una petición GET y devuelve su Resultado (nunca lanza excepciones)."""
    inicio = time.perf_counter()
    try:
        respuesta = sesion.get(url_base + endpoint, headers=cabeceras, timeout=tiempo_maximo)
        return Resultado(endpoint, time.perf_counter() - inicio, respuesta.status_code)
    except requests.RequestException as error:
        return Resultado(endpoint, time.perf_counter() - inicio, None, type(error).__name__)


def percentil(valores, porcentaje):
    """Percentil por interpolación lineal (igual que statistics con method="inclusive")."""
    if not valores:
        return 0.0
    if len(valores) == 1:
        return valores[0]
    return statistics.quantiles(valores, n=100, method="inclusive")[porcentaje - 1]


def resumir(resultados, limite=LIMITE_SEGUNDOS, minimo=DISPONIBILIDAD_MINIMA):
    """
    Estadísticas globales y por endpoint, y el veredicto de los dos criterios.

    Los tiempos se calculan solo con las peticiones respondidas: una falla
    de conexión ya cuenta en contra de la disponibilidad.
    """

    def estadisticas(grupo):
        tiempos = sorted(r.segundos for r in grupo if r.codigo is not None)
        disponibles = sum(1 for r in grupo if r.disponible)
        return {
            "peticiones": len(grupo),
            "disponibles": disponibles,
            "disponibilidad": round(100 * disponibles / len(grupo), 2) if grupo else 0.0,
            "promedio": round(statistics.mean(tiempos), 3) if tiempos else 0.0,
            "p50": round(percentil(tiempos, 50), 3),
            "p95": round(percentil(tiempos, 95), 3),
            "maximo": round(max(tiempos), 3) if tiempos else 0.0,
            "codigos": {
                str(codigo): sum(1 for r in grupo if r.codigo == codigo)
                for codigo in sorted({r.codigo for r in grupo if r.codigo is not None})
            },
            "fallas": sum(1 for r in grupo if r.codigo is None),
        }

    globales = estadisticas(resultados)
    por_endpoint = {
        endpoint: estadisticas([r for r in resultados if r.endpoint == endpoint])
        for endpoint in dict.fromkeys(r.endpoint for r in resultados)
    }
    cumple_disponibilidad = globales["disponibilidad"] >= minimo
    cumple_tiempo = globales["peticiones"] > 0 and globales["p95"] <= limite
    return {
        "global": globales,
        "por_endpoint": por_endpoint,
        "cumple_disponibilidad": cumple_disponibilidad,
        "cumple_tiempo": cumple_tiempo,
        "aprobado": cumple_disponibilidad and cumple_tiempo,
    }


def reporte_markdown(resumen, url_base, peticiones, concurrencia, calentamiento, limite, minimo):
    """Reporte para la evidencia de la HU-44 (no incluye el token)."""
    g = resumen["global"]
    marca = lambda ok: "✅ Cumple" if ok else "❌ No cumple"  # noqa: E731
    lineas = [
        "# Prueba de carga · HU-44.1b",
        "",
        f"- **Fecha:** {datetime.now().strftime('%Y-%m-%d %H:%M')} (hora del equipo)",
        f"- **Servidor:** {url_base}",
        f"- **Peticiones:** {peticiones} · **concurrencia:** {concurrencia} usuarios simultáneos",
        f"- **Calentamiento (no cuenta):** {calentamiento:.2f} s",
        "",
        "## Resultado",
        "",
        "| Criterio | Meta | Medido | Estado |",
        "|---|---|---|---|",
        f"| Disponibilidad | ≥ {minimo} % | {g['disponibilidad']} % "
        f"| {marca(resumen['cumple_disponibilidad'])} |",
        f"| Tiempo de respuesta (p95) | ≤ {limite} s | {g['p95']} s | {marca(resumen['cumple_tiempo'])} |",
        "",
        f"**Veredicto: {'APROBADO' if resumen['aprobado'] else 'NO APROBADO'}**",
        "",
        "## Detalle por endpoint",
        "",
        "| Endpoint | Peticiones | Disponibilidad | Promedio | p50 | p95 | Máximo | Códigos |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for endpoint, e in resumen["por_endpoint"].items():
        codigos = ", ".join(f"{c}: {n}" for c, n in e["codigos"].items()) or "—"
        if e["fallas"]:
            codigos += f", sin respuesta: {e['fallas']}"
        lineas.append(
            f"| `{endpoint}` | {e['peticiones']} | {e['disponibilidad']} % | {e['promedio']} s "
            f"| {e['p50']} s | {e['p95']} s | {e['maximo']} s | {codigos} |"
        )
    return "\n".join(lineas) + "\n"


def ejecutar(url_base, peticiones, concurrencia, token=None, rol="ADMIN",
             limite=LIMITE_SEGUNDOS, minimo=DISPONIBILIDAD_MINIMA, sesion=None):
    """Calienta el servidor, reparte las peticiones entre los endpoints y resume."""
    if sesion is None:
        # Tantas conexiones como peticiones simultáneas: si no, las de más
        # esperarían turno y el tiempo medido no sería el del servidor.
        sesion = requests.Session()
        adaptador = HTTPAdapter(pool_connections=concurrencia, pool_maxsize=concurrencia)
        sesion.mount("http://", adaptador)
        sesion.mount("https://", adaptador)
    url_base = url_base.rstrip("/")
    cabeceras = encabezados(token, rol)

    # Calentamiento: despierta a Render. No entra en las estadísticas.
    calentamiento = medir(sesion, url_base, "/api/salud/", cabeceras, TIEMPO_CALENTAMIENTO)

    rutas = endpoints_a_medir(token, rol)
    plan = list(islice(cycle(rutas), peticiones))
    with ThreadPoolExecutor(max_workers=concurrencia) as hilos:
        resultados = list(hilos.map(lambda ruta: medir(sesion, url_base, ruta, cabeceras), plan))

    resumen = resumir(resultados, limite, minimo)
    reporte = reporte_markdown(
        resumen, url_base, peticiones, concurrencia, calentamiento.segundos, limite, minimo
    )
    return resumen, reporte


def main(argumentos=None):
    parser = argparse.ArgumentParser(description="Prueba de carga ligera de Nexo (HU-44.1b).")
    parser.add_argument("--url", default=URL_POR_DEFECTO, help="URL base de la API.")
    parser.add_argument("--peticiones", type=int, default=200, help="Total de peticiones (200).")
    parser.add_argument("--concurrencia", type=int, default=10, help="Peticiones simultáneas (10).")
    parser.add_argument("--rol", default="ADMIN", choices=sorted(DASHBOARD_POR_ROL),
                        help="Rol activo con el que se mide (requiere NEXO_TOKEN).")
    parser.add_argument("--salida", default=None,
                        help="Archivo del reporte (por defecto reporte_carga_<fecha>.md).")
    opciones = parser.parse_args(argumentos)

    token = os.environ.get("NEXO_TOKEN") or None
    print(f"Midiendo {opciones.url} · {opciones.peticiones} peticiones · "
          f"{opciones.concurrencia} simultáneas · {'con' if token else 'sin'} sesión...")

    resumen, reporte = ejecutar(
        opciones.url, opciones.peticiones, opciones.concurrencia, token, opciones.rol
    )
    salida = opciones.salida or f"reporte_carga_{datetime.now().strftime('%Y%m%d_%H%M')}.md"
    with open(salida, "w", encoding="utf-8") as archivo:
        archivo.write(reporte)

    print(reporte)
    print(f"Reporte guardado en: {salida}")
    return 0 if resumen["aprobado"] else 1


if __name__ == "__main__":
    sys.exit(main())
