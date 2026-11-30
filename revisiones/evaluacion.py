"""
Registro de la evaluación del jurado (HU-28).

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
     decisión, comentarios y fecha de entrega, y se llama al punto de
     conexión con la HU-29 (verificar_consolidacion_veredicto).
"""

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import NotFound

from articulos.models import Articulo

from .excepciones import EvaluacionInvalida, EvaluacionNoDisponible
from .models import Calificacion, Revision
from .reglas import JURADOS_POR_ARTICULO


def verificar_consolidacion_veredicto(articulo, usuario):
    """
    Punto de conexión con el veredicto automático (HU-28.1c -> HU-29).

    Se llama dentro de la transacción de la evaluación, con la fila del
    artículo bloqueada: el conteo de revisiones completadas es exacto aunque
    varios jurados entreguen a la vez.

    La HU-29 agrega aquí el cálculo del veredicto por mayoría (2 de 3) y el
    cambio de estado del artículo cuando "listo_para_veredicto" es True.
    """
    # La fila del artículo es el cerrojo común de las entregas simultáneas.
    # Se vuelve a consultar dentro de la transacción para usar el estado más reciente.
    with transaction.atomic():
        articulo = Articulo.objects.select_for_update().get(pk=articulo.pk)
        revisiones = list(
            Revision.objects.filter(
                articulo=articulo, estado=Revision.Estado.COMPLETADA
            ).select_related("revisor").order_by("id")
        )
        # La restricción única del modelo ya impide duplicar jurados. Esta
        # validación también protege el cálculo si los datos se importaron.
        revisores = {revision.revisor_id for revision in revisiones}
        cantidad = len(revisiones)
        listo = cantidad == JURADOS_POR_ARTICULO and len(revisores) == JURADOS_POR_ARTICULO
        resultado = {
            "listo_para_veredicto": listo,
            "evaluaciones_completadas": cantidad,
            "evaluaciones_requeridas": JURADOS_POR_ARTICULO,
            "veredicto": None,
            "estado_articulo": articulo.estado,
        }

        if not listo:
            return resultado

        aceptaciones = sum(
            revision.decision == Revision.Decision.ACEPTADO for revision in revisiones
        )
        estado_nuevo = (
            Articulo.Estado.APROBADO
            if aceptaciones >= 2
            else Articulo.Estado.RECHAZADO
        )
        resultado["veredicto"] = estado_nuevo

        if articulo.estado == Articulo.Estado.EN_REVISION:
            articulo.cambiar_estado(
                estado_nuevo,
                usuario,
                observacion=f"Veredicto automático por mayoría (2 de 3): {estado_nuevo}.",
            )

        resultado["estado_articulo"] = articulo.estado
        return resultado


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

        # Paso 6: punto de conexión con el veredicto (HU-29).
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
