"""
Propuesta automática de la agenda (HU-36.1a y HU-36.1b).

Flujo de generar_propuesta_agenda(conferencia):
  1. Reúne el catálogo: salas de la edición (HU-35), días de lunes a viernes y
     franjas de la jornada (conferencias/jornada.py).
  2. Toma solo los artículos con aval de la edición (CON_AVAL_PRESENTACION o
     CON_AVAL_PUBLICACION). Los demás estados nunca entran (CP-33a).
  3. Si hay clave, pide la propuesta a la IA (Gemini) desde el servidor. Si
     no hay clave, o la IA falla, tarda o devuelve algo que no cumple las
     reglas, se usa el algoritmo determinístico, que siempre las cumple.
  4. El verificador (validar_cero_choques) revisa la propuesta final, venga de
     donde venga: 0 choques de sala, franja y ponente (CP-33b).

Privacidad: a la IA solo viajan números y códigos: el id del artículo, el id
de su línea temática y códigos anónimos de sus ponentes (P1, P2...). Nunca
viajan títulos, nombres ni correos (Ley 1581 de 2012, habeas data).

Seguridad: la clave de la IA solo está en el .env del servidor (nunca en el
front-end) y viaja en el encabezado x-goog-api-key, no en la URL, para que no
quede escrita en registros de proxies ni de errores.
"""

import json
import logging
import urllib.request
from collections import defaultdict
from datetime import date, time

from django.conf import settings

from articulos.models import Articulo
from conferencias.jornada import dias_de_la_agenda, franjas_de_la_jornada

from ..excepciones import AgendaNoGenerable
from .agenda_builder_service import validar_cero_choques

logger = logging.getLogger(__name__)

# Únicos estados que se programan (HU-36, criterio 2). CON_AVAL_PUBLICACION es
# la fase siguiente: esos artículos ya tuvieron el aval para presentación.
ESTADOS_CON_AVAL = (
    Articulo.Estado.CON_AVAL_PRESENTACION,
    Articulo.Estado.CON_AVAL_PUBLICACION,
)

# Motor que armó la propuesta. Son los valores que muestra el front-end.
MOTOR_IA = "IA_GEMINI"
MOTOR_ALGORITMO = "FALLBACK_DETERMINISTICO"
MOTOR_NINGUNO = "NINGUNO"

URL_GEMINI = "https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent"


# --------------------------------------------------------------------------
# Datos de entrada
# --------------------------------------------------------------------------
def articulos_con_aval(conferencia):
    """Artículos de la edición que se pueden programar, con su autor y coautores."""
    return (
        Articulo.objects.filter(conferencia=conferencia, estado__in=ESTADOS_CON_AVAL)
        .select_related("linea_tematica", "autor_responsable")
        .prefetch_related("coautores")
        .order_by("linea_tematica_id", "id")
    )


def correos_de_ponentes(articulo):
    """
    Correos de quienes presentan el artículo: el autor responsable y sus
    coautores, en minúsculas (la misma regla de revisiones.reglas.correos_en_conflicto).

    Se compara por correo porque un coautor de un artículo puede ser el autor
    responsable de otro: es la misma persona y no puede estar en dos salas a la vez.
    """
    correos = {articulo.autor_responsable.correo.lower()}
    correos.update(coautor.correo.lower() for coautor in articulo.coautores.all())
    return frozenset(correos)


def huecos_de_la_agenda(salas, dias, franjas):
    """
    Todos los huecos (fecha, hora_inicio, hora_fin, sala_id) de la edición,
    ordenados por día, hora y sala: el primero libre es siempre el más temprano.
    """
    return [
        (dia, inicio, fin, sala.id)
        for dia in dias
        for inicio, fin in franjas
        for sala in salas
    ]


def asignacion(articulo, dia, inicio, fin, sala_id):
    """Un artículo ubicado en un hueco de la agenda."""
    return {
        "articulo_id": articulo.id,
        "linea_tematica_id": articulo.linea_tematica_id,
        "sala_id": sala_id,
        "fecha": dia,
        "hora_inicio": inicio,
        "hora_fin": fin,
    }


# --------------------------------------------------------------------------
# Algoritmo determinístico (respaldo)
# --------------------------------------------------------------------------
def propuesta_deterministica(articulos, ponentes, salas, dias, franjas):
    """
    Arma la agenda sin IA. Siempre cumple las reglas duras.

    Idea: cada línea temática es un bloque seguido en una sala.
      1. Las líneas con más artículos van primero.
      2. El primer artículo de una línea toma el hueco libre más temprano
         (día, hora, sala): así las líneas corren en paralelo en salas distintas.
      3. Los siguientes artículos de la línea toman el siguiente hueco libre
         de la MISMA sala: casi siempre la franja que sigue, así la línea
         forma una sesión continua (el almuerzo la parte en dos).
      4. Si la sala ya no tiene huecos libres (o un ponente ya presenta a
         esa hora), se toma el hueco libre más temprano de cualquier sala.
    Un artículo que no cabe en ningún hueco queda sin programar.

    Devuelve (asignaciones, ids de los artículos sin programar).
    """
    por_linea = defaultdict(list)
    for articulo in articulos:
        por_linea[articulo.linea_tematica_id].append(articulo)
    lineas = sorted(por_linea.values(), key=lambda lista: (-len(lista), lista[0].linea_tematica_id))

    huecos = huecos_de_la_agenda(salas, dias, franjas)
    salas_ocupadas = set()      # (fecha, hora_inicio, sala_id)
    ponentes_ocupados = set()   # (fecha, hora_inicio, correo)

    def sirve(dia, inicio, sala_id, correos):
        return (dia, inicio, sala_id) not in salas_ocupadas and not any(
            (dia, inicio, correo) in ponentes_ocupados for correo in correos
        )

    asignaciones, sin_programar = [], []
    for lista in lineas:
        anterior = None
        for articulo in lista:
            correos = ponentes[articulo.id]
            elegido = None

            # Paso 3: el siguiente hueco libre de la misma sala.
            if anterior is not None:
                elegido = next(
                    (
                        hueco for hueco in huecos
                        if hueco[3] == anterior[3]
                        and hueco[:2] > anterior[:2]
                        and sirve(hueco[0], hueco[1], hueco[3], correos)
                    ),
                    None,
                )

            # Pasos 2 y 4: el hueco libre más temprano de cualquier sala.
            if elegido is None:
                elegido = next(
                    (hueco for hueco in huecos if sirve(hueco[0], hueco[1], hueco[3], correos)),
                    None,
                )

            if elegido is None:
                sin_programar.append(articulo.id)
                continue

            dia, inicio, fin, sala_id = elegido
            salas_ocupadas.add((dia, inicio, sala_id))
            ponentes_ocupados.update((dia, inicio, correo) for correo in correos)
            asignaciones.append(asignacion(articulo, dia, inicio, fin, sala_id))
            anterior = elegido

    return asignaciones, sin_programar
# --------------------------------------------------------------------------
# Propuesta con IA (Gemini)
# --------------------------------------------------------------------------
INSTRUCCIONES_IA = """Eres el coordinador académico de una conferencia. Arma la agenda con los datos JSON de abajo.
Reglas obligatorias:
1. Programa CADA artículo exactamente una vez.
2. Usa solo las fechas de "dias", los ids de "salas" y las horas de inicio de "franjas".
3. Una sala tiene un solo artículo por fecha y hora.
4. Dos artículos que compartan un código en "ponentes" no van a la misma fecha y hora.
5. Agrupa los artículos de una misma "linea" en franjas seguidas de una misma sala.
Responde SOLO un arreglo JSON de objetos con las claves: articulo_id, sala_id, fecha (AAAA-MM-DD), hora_inicio (HH:MM).
"""


def datos_anonimos(articulos, ponentes, salas, dias, franjas):
    """Lo único que viaja a la IA: ids, fechas, horas y códigos anónimos de ponentes."""
    codigos = {}
    for articulo in articulos:
        for correo in sorted(ponentes[articulo.id]):
            codigos.setdefault(correo, f"P{len(codigos) + 1}")

    return {
        "dias": [dia.isoformat() for dia in dias],
        "salas": [sala.id for sala in salas],
        "franjas": [inicio.strftime("%H:%M") for inicio, _ in franjas],
        "articulos": [
            {
                "id": articulo.id,
                "linea": articulo.linea_tematica_id,
                "ponentes": sorted(codigos[correo] for correo in ponentes[articulo.id]),
            }
            for articulo in articulos
        ],
    }


def consultar_gemini(datos):
    """
    Envía la petición a Gemini y devuelve el arreglo que respondió.

    Cualquier error (red, tiempo de espera, HTTP o JSON inválido) sale como
    excepción: generar_propuesta_agenda la convierte en el respaldo.
    """
    clave = settings.GEMINI_API_KEY.strip()

    cuerpo = {
        "contents": [{"parts": [{"text": INSTRUCCIONES_IA + json.dumps(datos)}]}],
        "generationConfig": {"temperature": 0.1, "responseMimeType": "application/json"},
    }
    peticion = urllib.request.Request(
        URL_GEMINI.format(modelo=settings.GEMINI_MODEL),
        data=json.dumps(cuerpo).encode("utf-8"),
        headers={"Content-Type": "application/json", "x-goog-api-key": clave},
        method="POST",
    )
    with urllib.request.urlopen(peticion, timeout=settings.IA_AGENDA_TIMEOUT) as respuesta:
        resultado = json.loads(respuesta.read().decode("utf-8"))

    texto = resultado["candidates"][0]["content"]["parts"][0]["text"]
    propuesta = json.loads(texto)
    if not isinstance(propuesta, list):
        raise ValueError("La IA no respondió un arreglo JSON.")
    return propuesta


def propuesta_con_ia(articulos, ponentes, salas, dias, franjas):
    """
    Pide la agenda a la IA y la convierte en asignaciones.

    Exige que la IA programe todos los artículos en huecos que existen; lo
    demás (choques) lo revisa el verificador en generar_propuesta_agenda.
    """
    respuesta = consultar_gemini(datos_anonimos(articulos, ponentes, salas, dias, franjas))

    por_id = {articulo.id: articulo for articulo in articulos}
    fin_de = dict(franjas)  # {hora_inicio: hora_fin}
    asignaciones = []
    for item in respuesta:
        articulo = por_id.get(item.get("articulo_id"))
        inicio = time.fromisoformat(item["hora_inicio"])
        if articulo is None or inicio not in fin_de:
            raise ValueError("La IA devolvió un artículo o una hora que no existen.")
        asignaciones.append(asignacion(
            articulo, date.fromisoformat(item["fecha"]), inicio, fin_de[inicio], item.get("sala_id"),
        ))

    if len(asignaciones) != len(articulos):
        raise ValueError("La IA no programó todos los artículos exactamente una vez.")
    return asignaciones


# --------------------------------------------------------------------------
# Orquestador
# --------------------------------------------------------------------------
def generar_propuesta_agenda(conferencia):
    """
    Arma la propuesta de agenda de la edición (HU-36.1a).

    Lanza AgendaNoGenerable (400) si la agenda ya está publicada, si no hay
    salas o si la jornada no deja días hábiles ni franjas.

    Devuelve:
      {"motor": "IA_GEMINI" | "FALLBACK_DETERMINISTICO" | "NINGUNO",
       "asignaciones": [...], "sin_programar": [ids], "total_avalados": n}
    """
    if conferencia.agenda_publicada:
        raise AgendaNoGenerable(
            "La agenda ya está publicada: no se puede generar una nueva propuesta."
        )

    salas = list(conferencia.salas.order_by("id"))
    if not salas:
        raise AgendaNoGenerable("Configure al menos una sala de la edición antes de generar la agenda.")

    dias = dias_de_la_agenda(conferencia)
    franjas = franjas_de_la_jornada(conferencia)
    if not dias or not franjas:
        raise AgendaNoGenerable("El evento no tiene días de lunes a viernes con franjas disponibles.")

    articulos = list(articulos_con_aval(conferencia))
    if not articulos:
        return {"motor": MOTOR_NINGUNO, "asignaciones": [], "sin_programar": [], "total_avalados": 0}

    ponentes = {articulo.id: correos_de_ponentes(articulo) for articulo in articulos}
    huecos_validos = set(huecos_de_la_agenda(salas, dias, franjas))

    # Sin clave configurada, el algoritmo es el camino normal: no es un error.
    if settings.GEMINI_API_KEY.strip():
        try:
            asignaciones = propuesta_con_ia(articulos, ponentes, salas, dias, franjas)
            validar_cero_choques(asignaciones, ponentes, huecos_validos)
            return {
                "motor": MOTOR_IA,
                "asignaciones": asignaciones,
                "sin_programar": [],
                "total_avalados": len(articulos),
            }
        except Exception as error:
            # Solo el tipo y el mensaje del error: nunca la respuesta completa.
            logger.warning("La IA no armó la agenda; se usa el algoritmo (%s: %s).", type(error).__name__, error)

    asignaciones, sin_programar = propuesta_deterministica(articulos, ponentes, salas, dias, franjas)
    validar_cero_choques(asignaciones, ponentes, huecos_validos)
    return {
        "motor": MOTOR_ALGORITMO,
        "asignaciones": asignaciones,
        "sin_programar": sin_programar,
        "total_avalados": len(articulos),
    }