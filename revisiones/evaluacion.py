"""
Registro de la evaluación del jurado (HU-28) y veredicto automático (HU-29).

Cuando el jurado envía su evaluación, en una sola transacción:
  1. Se busca la revisión SOLO entre las del jurado del token: la de otro
     jurado responde 404, igual que en la bandeja (HU-27).
  2. Se bloquea la fila del ARTÍCULO (select_for_update). Así, si dos
     jurados del mismo artículo entregan al mismo tiempo, el segundo espera
     a que el primero termine y, al contar, ve su evaluación. Sin este
     bloqueo, ninguno de los dos vería las 3 completas y el veredicto de la
     HU-29 nunca se dispararía.
  3. Se revisa que la revisión siga PENDIENTE, que el artículo esté
     EN_REVISION y que no haya vencido el plazo de revisión (400).
  4. Se valida la rúbrica: todos los criterios de la conferencia, ninguno
     ajeno y cada puntaje entre 0 y su máximo (400). Si algo falla, no se
     guarda nada.
  5. Se guardan las calificaciones, la revisión pasa a COMPLETADA con su
     decisión, comentarios y fecha de entrega.
  6. Con la tercera evaluación, se decide el veredicto por mayoría (HU-29):
     el artículo pasa a APROBADO o RECHAZADO y queda la fila en el historial.
     Si algo falla, se revierte TODO, también la evaluación.
"""

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import NotFound

from articulos.models import Articulo

from .excepciones import EvaluacionInvalida, EvaluacionNoDisponible
from .models import Calificacion, Revision
from .reglas import JURADOS_POR_ARTICULO

# Mayoría simple de la terna: 2 de 3.
MAYORIA_PARA_APROBAR = JURADOS_POR_ARTICULO // 2 + 1


# ===========================================================================
# HU-29: VEREDICTO AUTOMÁTICO
# ===========================================================================
def decidir_por_mayoria(decisiones):
    """
    Veredicto a partir de las decisiones de los jurados (HU-29.1a).

    Regla: con 2 o más ACEPTADO, el artículo queda APROBADO; si no, RECHAZADO.
      3-0 y 2-1 -> APROBADO      1-2 y 0-3 -> RECHAZADO

    Traduce el voto del jurado (Revision: ACEPTADO / RECHAZADO) al estado del
    artículo (Articulo: APROBADO / RECHAZADO). Es una función pura: no toca
    la base de datos, así que cada escenario se prueba directamente.

    Devuelve (estado_del_articulo, cantidad_de_aceptaciones).
    """
    aceptaciones = sum(1 for decision in decisiones if decision == Revision.Decision.ACEPTADO)
    if aceptaciones >= MAYORIA_PARA_APROBAR:
        return Articulo.Estado.APROBADO, aceptaciones
    return Articulo.Estado.RECHAZADO, aceptaciones


def verificar_consolidacion_veredicto(articulo, usuario):
    """
    Cuenta las evaluaciones y, con las 3 completas, aplica el veredicto (HU-29).

    Se llama desde registrar_evaluacion() con la fila del artículo YA
    bloqueada, así que el conteo es exacto aunque varios jurados entreguen a
    la vez. Igual vuelve a bloquearla: si se llama desde otro lugar (una
    prueba, la consola), también es seguro.

    El cambio de estado se aplica UNA sola vez y SOLO desde EN_REVISION: si
    el artículo ya tiene veredicto, devuelve el resultado sin otra fila en el
    historial. "usuario" es el jurado que entregó la última evaluación: queda
    como responsable del cambio en el historial (no se muestra al autor).

    Devuelve:
      {"listo_para_veredicto": bool, "evaluaciones_completadas": n,
       "evaluaciones_requeridas": 3, "aceptaciones": n | None,
       "veredicto": "APROBADO" | "RECHAZADO" | None, "estado_articulo": "..."}
    """
    with transaction.atomic():
        # Paso 1: el estado más reciente del artículo, bloqueado.
        articulo = Articulo.objects.select_for_update().get(pk=articulo.pk)

        # Paso 2: las decisiones de las revisiones completadas. La restricción
        # uk_revision_articulo_revisor garantiza que son de jurados distintos.
        decisiones = list(
            articulo.revisiones.filter(estado=Revision.Estado.COMPLETADA)
            .values_list("decision", flat=True)
        )
        resultado = {
            "listo_para_veredicto": len(decisiones) >= JURADOS_POR_ARTICULO,
            "evaluaciones_completadas": len(decisiones),
            "evaluaciones_requeridas": JURADOS_POR_ARTICULO,
            "aceptaciones": None,
            "veredicto": None,
            "estado_articulo": articulo.estado,
        }
        if not resultado["listo_para_veredicto"]:
            return resultado

        # Paso 3: la mayoría decide.
        veredicto, aceptaciones = decidir_por_mayoria(decisiones)
        resultado.update(aceptaciones=aceptaciones, veredicto=veredicto)

        # Paso 4: aplicarlo una sola vez, con su fila en el historial.
        if articulo.estado == Articulo.Estado.EN_REVISION:
            articulo.cambiar_estado(
                veredicto,
                usuario,
                observacion=(
                    f"Veredicto automático por mayoría: {aceptaciones} de "
                    f"{len(decisiones)} jurados aceptaron el artículo."
                ),
            )
        resultado["estado_articulo"] = articulo.estado
    return resultado
# ===========================================================================
# HU-28: REGISTRO DE LA EVALUACIÓN
# ===========================================================================
def validar_rubrica(criterios, calificaciones):
    """
    Revisa que las calificaciones cubran exactamente la rúbrica (HU-28.1b, 400 si no).

    "criterios" son los de la conferencia; "calificaciones" llegan del
    serializador como [{"criterio": id, "puntaje": n}, ...], sin repetidos.
    Devuelve {id_criterio: puntaje} para guardar.
    """
    if not criterios:
        raise EvaluacionInvalida(
            "La conferencia no tiene criterios de evaluación configurados en su rúbrica."
        )

    esperados = {c.id: c for c in criterios}
    recibidos = {item["criterio"]: item["puntaje"] for item in calificaciones}

    ajenos = sorted(recibidos.keys() - esperados.keys())
    if ajenos:
        raise EvaluacionInvalida(
            f"Los criterios {ajenos} no pertenecen a la rúbrica de esta conferencia."
        )

    faltantes = sorted(esperados.keys() - recibidos.keys())
    if faltantes:
        nombres = ", ".join(esperados[c].nombre for c in faltantes)
        raise EvaluacionInvalida(f"Faltan criterios de la rúbrica por calificar: {nombres}.")

    for criterio_id, puntaje in recibidos.items():
        criterio = esperados[criterio_id]
        if puntaje > criterio.puntaje_maximo:
            raise EvaluacionInvalida(
                f"El puntaje de «{criterio.nombre}» debe estar entre 0 y {criterio.puntaje_maximo}."
            )
    return recibidos


def registrar_evaluacion(revision_id, usuario, datos):
    """
    Registra la evaluación del jurado y cierra su revisión (HU-28).

    "datos" ya pasó por RegistrarEvaluacionSerializer:
      - "calificaciones": [{"criterio": <id>, "puntaje": <int >= 0>}, ...]
      - "comentarios":    texto no vacío
      - "decision":       "ACEPTADO" o "RECHAZADO"
    """
    # Paso 1: la revisión debe ser del jurado del token (404 si no).
    articulo_id = (
        Revision.objects.filter(pk=revision_id, revisor=usuario)
        .values_list("articulo_id", flat=True)
        .first()
    )
    if articulo_id is None:
        raise NotFound("No tiene una revisión asignada con ese id.")

    with transaction.atomic():
        # Paso 2: bloquear el artículo; luego, la revisión.
        articulo = (
            Articulo.objects.select_for_update(of=("self",))
            .select_related("conferencia")
            .get(pk=articulo_id)
        )
        revision = Revision.objects.select_for_update().get(pk=revision_id)

        # Paso 3: estado de la revisión, del artículo y plazo (400).
        if revision.completada:
            raise EvaluacionNoDisponible("Esta revisión ya fue completada y no admite cambios.")
        if articulo.estado != Articulo.Estado.EN_REVISION:
            raise EvaluacionNoDisponible(
                f"El artículo está {articulo.get_estado_display().upper()} y no admite evaluaciones."
            )
        conferencia = articulo.conferencia
        if timezone.now() > conferencia.limite_revision:
            limite = timezone.localtime(conferencia.limite_revision)
            raise EvaluacionNoDisponible(
                f"El plazo de revisión de {conferencia.nombre} venció el "
                f"{limite:%d/%m/%Y} a las {limite:%H:%M}."
            )

        # Paso 4: la rúbrica completa, en su orden (400 si no cumple).
        criterios = list(conferencia.criterios.order_by("id"))
        puntajes = validar_rubrica(criterios, datos["calificaciones"])

        # Paso 5: guardar las calificaciones y cerrar la revisión.
        Calificacion.objects.bulk_create(
            Calificacion(revision=revision, criterio=c, puntaje=puntajes[c.id]) for c in criterios
        )
        revision.estado = Revision.Estado.COMPLETADA
        revision.decision = datos["decision"]
        revision.comentarios = datos["comentarios"]
        revision.fecha_entrega = timezone.now()
        revision.save(update_fields=["estado", "decision", "comentarios", "fecha_entrega"])

        # Paso 6: con la tercera evaluación, el veredicto por mayoría (HU-29).
        veredicto = verificar_consolidacion_veredicto(articulo, usuario)

    return {
        "id": revision.id,
        "articulo": {"id": articulo.id, "titulo": articulo.titulo},
        "estado": revision.estado,
        "decision": revision.decision,
        "comentarios": revision.comentarios,
        "fecha_entrega": timezone.localtime(revision.fecha_entrega),
        "puntaje_total": sum(puntajes.values()),
        "puntaje_maximo_total": sum(c.puntaje_maximo for c in criterios),
        "calificaciones": [
            {
                "criterio_id": c.id,
                "nombre": c.nombre,
                "puntaje": puntajes[c.id],
                "puntaje_maximo": c.puntaje_maximo,
            }
            for c in criterios
        ],
        "veredicto": veredicto,
    }