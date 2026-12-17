import json
import logging
import urllib.request
from collections import defaultdict
from datetime import date, time
from typing import Any

from django.conf import settings

from articulos.models import Articulo
from conferencias.jornada import dias_de_la_agenda, franjas_de_la_jornada
from conferencias.models import Conferencia

logger = logging.getLogger(__name__)

# Artículos habilitados para presentarse en el evento
ESTADOS_CON_AVAL = [
    Articulo.Estado.CON_AVAL_PRESENTACION,
    Articulo.Estado.CON_AVAL_PUBLICACION,
]


def _extraer_identificadores_ponentes(articulo: Articulo) -> list[str]:
    """
    Construye llaves únicas de los ponentes de un artículo (autor responsable + coautores)
    para garantizar 0 choques de ponente en salas paralelas.
    """
    claves = set()
    autor = articulo.autor_responsable
    if autor:
        claves.add(f"user:{autor.id}")
        if getattr(autor, "email", None):
            claves.add(f"email:{autor.email.strip().lower()}")

    for coautor in articulo.coautores.all():
        if coautor.correo:
            claves.add(f"email:{coautor.correo.strip().lower()}")

    return sorted(claves)


def _serializar_articulos_avalados(conferencia: Conferencia) -> list[dict[str, Any]]:
    """
    Filtra estrictamente artículos habilitados con aval de la edición vigente.
    Excluye RECHAZADO, POSTULADO, EN_REVISION, APROBADO sin aval, NO_SELECCIONADO y DESHABILITADO.
    """
    qs = (
        Articulo.objects.filter(
            conferencia=conferencia,
            habilitado=True,
            estado__in=ESTADOS_CON_AVAL,
        )
        .select_related("linea_tematica", "autor_responsable")
        .prefetch_related("coautores")
        .order_by("linea_tematica_id", "id")
    )

    items = []
    for art in qs:
        autor = art.autor_responsable
        autor_nombre = (
            getattr(autor, "get_full_name", lambda: "")().strip()
            or getattr(autor, "nombre", "")
            or getattr(autor, "email", f"Autor #{art.autor_responsable_id}")
        )
        items.append({
            "articulo_id": art.id,
            "titulo": art.titulo,
            "linea_tematica_id": art.linea_tematica_id,
            "linea_tematica": art.linea_tematica.nombre,
            "autor_responsable_id": art.autor_responsable_id,
            "autor_nombre": autor_nombre,
            "ponentes_keys": _extraer_identificadores_ponentes(art),
        })
    return items


def _fallback_deterministico(
    articulos: list[dict[str, Any]],
    salas: list[dict[str, Any]],
    dias: list[date],
    franjas: list[tuple[time, time]],
) -> list[dict[str, Any]]:
    """
    Algoritmo determinístico de respaldo:
    - Agrupa los artículos por Línea Temática.
    - Asigna bloques temáticos continuos por sala y día (lunes a viernes).
    - Garantiza 0 choques de (fecha, sala_id, hora_inicio) y 0 choques de ponente en paralelo.
    """
    if not articulos or not salas or not dias or not franjas:
        return []

    por_linea: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for art in articulos:
        por_linea[art["linea_tematica_id"]].append(art)

    # Ordenar líneas temáticas por cantidad de artículos (desc) e ID (asc)
    lineas_ordenadas = sorted(
        por_linea.items(),
        key=lambda par: (-len(par[1]), par[0]),
    )

    cola_articulos = []
    for _, lista in lineas_ordenadas:
        lista.sort(key=lambda x: x["articulo_id"])
        cola_articulos.extend(lista)

    ocupacion_sala = set()      # (fecha_iso, sala_id, hora_inicio_str)
    ocupacion_ponente = set()   # (fecha_iso, ponente_key, hora_inicio_str)
    propuesta = []

    for art in cola_articulos:
        asignado = False
        for dia in dias:
            if asignado:
                break
            fecha_iso = dia.isoformat()

            for h_ini_t, h_fin_t in franjas:
                if asignado:
                    break
                h_ini = h_ini_t.strftime("%H:%M")
                h_fin = h_fin_t.strftime("%H:%M")

                # Regla dura: ningún ponente puede estar en dos salas a la misma hora
                if any((fecha_iso, pkey, h_ini) in ocupacion_ponente for pkey in art["ponentes_keys"]):
                    continue

                for sala in salas:
                    sala_id = sala["id"]
                    if (fecha_iso, sala_id, h_ini) in ocupacion_sala:
                        continue

                    ocupacion_sala.add((fecha_iso, sala_id, h_ini))
                    for pkey in art["ponentes_keys"]:
                        ocupacion_ponente.add((fecha_iso, pkey, h_ini))

                    propuesta.append({
                        "fecha": fecha_iso,
                        "dia_semana": dia.strftime("%A"),
                        "sala_id": sala_id,
                        "sala_nombre": sala["nombre"],
                        "hora_inicio": h_ini,
                        "hora_fin": h_fin,
                        "linea_tematica_id": art["linea_tematica_id"],
                        "linea_tematica": art["linea_tematica"],
                        "articulo_id": art["articulo_id"],
                        "titulo": art["titulo"],
                        "autor_nombre": art["autor_nombre"],
                        "ponentes_keys": art["ponentes_keys"],
                    })
                    asignado = True
                    break

    return propuesta


def _llamar_api_ia(
    articulos: list[dict[str, Any]],
    salas: list[dict[str, Any]],
    dias: list[date],
    franjas: list[tuple[time, time]],
) -> list[dict[str, Any]]:
    """
    Cliente seguro en backend hacia Gemini API.
    Si no hay API key, hay error HTTP/timeout o el JSON no cumple el catálogo exacto,
    lanza excepción para activar automáticamente el fallback determinístico.
    """
    api_key = getattr(settings, "GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY no configurada en settings.")

    model = getattr(settings, "GEMINI_MODEL", "gemini-2.5-flash")
    timeout = getattr(settings, "IA_AGENDA_TIMEOUT", 15)

    dias_iso = [d.isoformat() for d in dias]
    franjas_str = [
        {"hora_inicio": ini.strftime("%H:%M"), "hora_fin": fin.strftime("%H:%M")}
        for ini, fin in franjas
    ]

    prompt = (
        "Eres un coordinador académico. Programa los siguientes artículos con aval en una agenda "
        "agrupando sesiones coherentes por 'linea_tematica' en cada sala y día.\n"
        "REGLAS OBLIGATORIAS:\n"
        "1. Incluye TODOS los articulo_id entregados exactamente una vez.\n"
        "2. Usa únicamente las fechas de FECHAS_DISPONIBLES, sala_id de SALAS y bloques de FRANJAS_DIARIAS.\n"
        "3. Nunca asignes dos artículos a la misma (fecha, sala_id, hora_inicio).\n"
        "4. Nunca asignes artículos que compartan algún valor en 'ponentes_keys' a la misma (fecha, hora_inicio).\n"
        "5. Devuelve ÚNICAMENTE un JSON array con objetos de claves: "
        "fecha, sala_id, hora_inicio, hora_fin, articulo_id.\n\n"
        f"FECHAS_DISPONIBLES: {json.dumps(dias_iso)}\n"
        f"SALAS: {json.dumps(salas, ensure_ascii=False)}\n"
        f"FRANJAS_DIARIAS: {json.dumps(franjas_str)}\n"
        f"ARTICULOS_CON_AVAL: {json.dumps(articulos, ensure_ascii=False)}"
    )

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.15,
            "responseMimeType": "application/json",
        },
    }

    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    with urllib.request.urlopen(req, timeout=timeout) as response:
        raw = json.loads(response.read().decode("utf-8"))

    texto_json = raw["candidates"][0]["content"]["parts"][0]["text"]
    asignaciones = json.loads(texto_json)

    if not isinstance(asignaciones, list):
        raise ValueError("Respuesta de IA inválida: se esperaba una lista.")

    art_map = {a["articulo_id"]: a for a in articulos}
    sala_map = {s["id"]: s for s in salas}
    dias_set = set(dias_iso)
    franjas_set = {(f["hora_inicio"], f["hora_fin"]) for f in franjas_str}

    propuesta = []
    vistos = set()

    for item in asignaciones:
        art_id = item.get("articulo_id")
        sala_id = item.get("sala_id")
        fecha_iso = item.get("fecha")
        h_ini = item.get("hora_inicio")
        h_fin = item.get("hora_fin")

        if (
            art_id not in art_map
            or art_id in vistos
            or sala_id not in sala_map
            or fecha_iso not in dias_set
            or (h_ini, h_fin) not in franjas_set
        ):
            raise ValueError("La IA devolvió valores fuera de catálogo o duplicados.")

        vistos.add(art_id)
        art = art_map[art_id]
        sala = sala_map[sala_id]
        dia_obj = date.fromisoformat(fecha_iso)

        propuesta.append({
            "fecha": fecha_iso,
            "dia_semana": dia_obj.strftime("%A"),
            "sala_id": sala_id,
            "sala_nombre": sala["nombre"],
            "hora_inicio": h_ini,
            "hora_fin": h_fin,
            "linea_tematica_id": art["linea_tematica_id"],
            "linea_tematica": art["linea_tematica"],
            "articulo_id": art_id,
            "titulo": art["titulo"],
            "autor_nombre": art["autor_nombre"],
            "ponentes_keys": art["ponentes_keys"],
        })

    if len(propuesta) != len(articulos):
        raise ValueError("La IA no programó todos los artículos con aval.")

    return propuesta


def generar_propuesta_agenda(conferencia: Conferencia) -> dict[str, Any]:
    """
    Orquestador de HU-36.1a:
    1. Obtiene salas reales de la conferencia (HU-35) y franjas de conferencias/jornada.py.
    2. Filtra estrictamente artículos CON AVAL PARA PRESENTACIÓN.
    3. Ejecuta IA en servidor y cae a algoritmo determinístico ante cualquier fallo.
    """
    salas = list(conferencia.salas.values("id", "nombre", "capacidad"))
    if not salas:
        raise ValueError("No hay salas configuradas para la conferencia vigente (HU-35).")

    dias = dias_de_la_agenda(conferencia)
    franjas = franjas_de_la_jornada(conferencia)
    if not dias or not franjas:
        raise ValueError("La jornada diaria o las fechas de la conferencia no generan franjas válidas.")

    articulos = _serializar_articulos_avalados(conferencia)
    if not articulos:
        return {
            "conferencia_id": conferencia.id,
            "motor_utilizado": "NINGUNO",
            "total_articulos_avalados": 0,
            "total_programados": 0,
            "propuesta": [],
            "mensaje": "No existen artículos en estado CON AVAL PARA PRESENTACIÓN para programar.",
        }

    try:
        propuesta = _llamar_api_ia(articulos, salas, dias, franjas)
        motor = "IA_GEMINI"
    except Exception as exc:
        logger.warning("Activando fallback determinístico en agenda IA: %s", exc)
        propuesta = _fallback_deterministico(articulos, salas, dias, franjas)
        motor = "FALLBACK_DETERMINISTICO"

    return {
        "conferencia_id": conferencia.id,
        "motor_utilizado": motor,
        "total_articulos_avalados": len(articulos),
        "total_programados": len(propuesta),
        "propuesta": propuesta,
    }