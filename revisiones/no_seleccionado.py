"""
Cierre automático de artículos como NO_SELECCIONADO (HU-34.1a y HU-34.1b).

Un artículo pasa a NO_SELECCIONADO cuando ocurre cualquiera de estas causas
en sus fases de corrección o avales:
1. Vence el plazo de corrección (limite_correccion) sin que el autor haya
   subido una versión CORRECCION mientras el artículo sigue APROBADO.
2. Vence el plazo de versión final (limite_version_final) sin que el autor haya
   subido una versión FINAL mientras el artículo sigue CON_AVAL_PRESENTACION.
3. Dos o más jurados registraron su aval como DENEGADO en la fase de
   PRESENTACION (estando APROBADO) o PUBLICACION (estando CON_AVAL_PRESENTACION).

Cada transición corre dentro de una transacción con bloqueo de fila
(select_for_update) y deja su motivo registrado en la tabla historial_estado.
"""

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import NotFound

from articulos.models import Articulo, VersionArticulo

from .evaluacion import MAYORIA_PARA_APROBAR
from .excepciones import EvaluacionNoSeleccionadoNoDisponible
from .models import Aval
from .reglas import JURADOS_POR_ARTICULO


def evaluar_motivo_no_seleccionado(articulo, ahora=None):
    """
    Evalúa si el artículo cumple alguna causal de HU-34 (HU-34.1a).

    Devuelve el texto del motivo si debe pasar a NO_SELECCIONADO, o None si
    todavía está dentro de plazo y no acumula 2 votos en contra.
    """
    ahora = ahora or timezone.now()
    conferencia = articulo.conferencia

    if articulo.estado == Articulo.Estado.APROBADO:
        denegados = Aval.objects.filter(
            revision__articulo=articulo,
            tipo=Aval.Tipo.PRESENTACION,
            decision=Aval.Decision.DENEGADO,
        ).count()
        if denegados >= MAYORIA_PARA_APROBAR:
            return (
                f"No seleccionado: {denegados} de {JURADOS_POR_ARTICULO} "
                f"jurados negaron el aval de presentación (HU-34)."
            )

        tiene_correccion = articulo.versiones.filter(
            tipo=VersionArticulo.Tipo.CORRECCION
        ).exists()
        if ahora > conferencia.limite_correccion and not tiene_correccion:
            return (
                "No seleccionado: venció el plazo de corrección sin entrega de "
                "versión corregida (HU-34)."
            )

    elif articulo.estado == Articulo.Estado.CON_AVAL_PRESENTACION:
        denegados = Aval.objects.filter(
            revision__articulo=articulo,
            tipo=Aval.Tipo.PUBLICACION,
            decision=Aval.Decision.DENEGADO,
        ).count()
        if denegados >= MAYORIA_PARA_APROBAR:
            return (
                f"No seleccionado: {denegados} de {JURADOS_POR_ARTICULO} "
                f"jurados negaron el aval de publicación (HU-34)."
            )

        tiene_final = articulo.versiones.filter(
            tipo=VersionArticulo.Tipo.FINAL
        ).exists()
        if ahora > conferencia.limite_version_final and not tiene_final:
            return (
                "No seleccionado: venció el plazo de versión final sin entrega de "
                "versión final (HU-34)."
            )

    return None


def procesar_articulo_no_seleccionado(articulo_id, usuario, ahora=None):
    """
    Evalúa y transiciona un artículo a NO_SELECCIONADO de forma atómica (HU-34.1b).

    Bloquea únicamente la fila del artículo con select_for_update(of=("self",))
    para evitar transiciones duplicadas si dos peticiones evalúan el mismo
    artículo simultáneamente.
    """
    ahora = ahora or timezone.now()
    with transaction.atomic():
        articulo = (
            Articulo.objects.select_for_update(of=("self",))
            .select_related("conferencia")
            .get(pk=articulo_id)
        )
        motivo = evaluar_motivo_no_seleccionado(articulo, ahora=ahora)
        if motivo is None:
            return None

        articulo.cambiar_estado(
            Articulo.Estado.NO_SELECCIONADO,
            usuario,
            observacion=motivo,
        )

    return {
        "id": articulo.id,
        "titulo": articulo.titulo,
        "estado": articulo.estado,
        "estado_nombre": articulo.get_estado_display(),
        "motivo": motivo,
    }


def evaluar_no_seleccionados(conferencia, usuario, articulo_id=None, ahora=None):
    """
    Evalúa los artículos candidatos de la edición vigente (o un artículo puntual)
    y cambia a NO_SELECCIONADO aquellos que cumplan las causales de la HU-34.
    """
    ahora = ahora or timezone.now()

    if articulo_id is not None:
        articulo = Articulo.objects.select_related("conferencia").filter(pk=articulo_id).first()
        if articulo is None:
            raise NotFound("No existe un artículo con ese id.")
        conferencia_objetivo = articulo.conferencia
        ids_candidatos = [articulo.id]
    else:
        if conferencia is None:
            raise EvaluacionNoSeleccionadoNoDisponible(
                "No hay una edición vigente de la conferencia."
            )
        conferencia_objetivo = conferencia
        ids_candidatos = list(
            Articulo.objects.filter(
                conferencia=conferencia_objetivo,
                estado__in=[
                    Articulo.Estado.APROBADO,
                    Articulo.Estado.CON_AVAL_PRESENTACION,
                ],
            )
            .order_by("id")
            .values_list("id", flat=True)
        )

    actualizados = []
    for candidato_id in ids_candidatos:
        resultado = procesar_articulo_no_seleccionado(
            candidato_id, usuario=usuario, ahora=ahora
        )
        if resultado is not None:
            actualizados.append(resultado)

    return {
        "conferencia": {
            "id": conferencia_objetivo.id,
            "nombre": conferencia_objetivo.nombre,
        },
        "resumen": {
            "articulos_evaluados": len(ids_candidatos),
            "articulos_no_seleccionados": len(actualizados),
        },
        "no_seleccionados": actualizados,
    }