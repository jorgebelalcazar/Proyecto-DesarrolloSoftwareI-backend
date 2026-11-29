"""
Registro de evaluación del jurado (HU-28.1, HU-28.2 y HU-28.3).

Flujo transaccional al evaluar una revisión asignada:
1. Verifica que la revisión exista (404), que pertenezca al jurado
   autenticado (403), que siga PENDIENTE y que el plazo de revisión de la
   conferencia no haya vencido (400) (HU-28.1).
2. Valida que lleguen todos los criterios de la rúbrica de esa edición con
   puntajes enteros entre 0 y el puntaje_maximo de cada criterio, y guarda
   las filas en "calificacion" de forma atómica (HU-28.2).
3. Marca la revisión como COMPLETADA con su decisión, comentarios y
   fecha_entrega actual, e invoca el Hook de consolidación de veredicto
   para la HU-29 (HU-28.3).
"""

from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied

from articulos.models import Articulo
from conferencias.models import CriterioEvaluacion

from .excepciones import EvaluacionInvalida, EvaluacionNoDisponible
from .models import Calificacion, Revision
from .reglas import JURADOS_POR_ARTICULO


def verificar_consolidacion_veredicto(articulo, usuario):
    """
    Hook de verificación de consolidación de veredicto (HU-28.3 -> HU-29).

    Se invoca cada vez que un jurado completa su evaluación. Comprueba cuántas
    de las 3 revisiones requeridas ya están COMPLETADAS para que la lógica de
    la HU-29 consolide el veredicto automático cuando se completen las 3.
    """
    completadas = articulo.revisiones.filter(estado=Revision.Estado.COMPLETADA).count()
    listo = completadas >= JURADOS_POR_ARTICULO

   
    return {
        "listo_para_veredicto": listo,
        "evaluaciones_completadas": completadas,
        "evaluaciones_requeridas": JURADOS_POR_ARTICULO,
    }


def registrar_evaluacion(revision_id, usuario, datos):
    """
    Registra atómicamente las calificaciones de la rúbrica y cierra la revisión.

    "datos" ya pasó por RegistrarEvaluacionSerializer y contiene:
    - "calificaciones": lista de {"criterio": <id>, "puntaje": <int>}
    - "comentarios": texto no vacío
    - "decision": "ACEPTADO" o "RECHAZADO"
    """
    # Paso 1 (HU-28.1): 404 si la revisión no existe.
    get_object_or_404(Revision, pk=revision_id)

    with transaction.atomic():
        
        revision = (
            Revision.objects.select_for_update(of=("self",))
            .select_related("articulo", "articulo__conferencia", "revisor")
            .get(pk=revision_id)
        )

        
        if revision.revisor_id != usuario.id:
            raise PermissionDenied(
                "Solo el jurado asignado a esta revisión puede registrar su evaluación."
            )

        
        if revision.estado == Revision.Estado.COMPLETADA:
            raise EvaluacionNoDisponible(
                "Esta revisión ya fue completada y no admite modificaciones."
            )

        articulo = revision.articulo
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

        
        criterios = list(
            CriterioEvaluacion.objects.filter(conferencia=conferencia).order_by("id")
        )
        if not criterios:
            raise EvaluacionInvalida(
                "La conferencia no tiene criterios de evaluación configurados en su rúbrica."
            )

        esperados = {c.id: c for c in criterios}
        recibidos = {item["criterio"]: item["puntaje"] for item in datos["calificaciones"]}

        no_pertenecen = sorted(recibidos.keys() - esperados.keys())
        if no_pertenecen:
            raise EvaluacionInvalida(
                f"Los criterios {no_pertenecen} no pertenecen a la rúbrica de esta conferencia."
            )

        faltantes = sorted(esperados.keys() - recibidos.keys())
        if faltantes:
            raise EvaluacionInvalida(
                f"Faltan criterios obligatorios de la rúbrica por calificar: {faltantes}."
            )

        for criterio_id, puntaje in recibidos.items():
            criterio = esperados[criterio_id]
            if puntaje < 0 or puntaje > criterio.puntaje_maximo:
                raise EvaluacionInvalida(
                    f"El puntaje para «{criterio.nombre}» debe estar entre 0 y "
                    f"{criterio.puntaje_maximo}."
                )

        
        calificaciones_creadas = Calificacion.objects.bulk_create(
            Calificacion(
                revision=revision,
                criterio=esperados[item["criterio"]],
                puntaje=item["puntaje"],
            )
            for item in datos["calificaciones"]
        )

        
        ahora = timezone.now()
        revision.estado = Revision.Estado.COMPLETADA
        revision.decision = datos["decision"]
        revision.comentarios = datos["comentarios"].strip()
        revision.fecha_entrega = ahora
        revision.save(
            update_fields=["estado", "decision", "comentarios", "fecha_entrega"]
        )

        
        estado_veredicto = verificar_consolidacion_veredicto(articulo, usuario)

    puntaje_total = sum(c.puntaje for c in calificaciones_creadas)
    puntaje_maximo_total = sum(c.puntaje_maximo for c in criterios)

    return {
        "id": revision.id,
        "articulo": {
            "id": articulo.id,
            "titulo": articulo.titulo,
        },
        "estado": revision.estado,
        "decision": revision.decision,
        "comentarios": revision.comentarios,
        "fecha_entrega": revision.fecha_entrega,
        "puntaje_total": puntaje_total,
        "puntaje_maximo_total": puntaje_maximo_total,
        "calificaciones": [
            {
                "criterio_id": c.criterio.id,
                "nombre": c.criterio.nombre,
                "puntaje": c.puntaje,
                "puntaje_maximo": c.criterio.puntaje_maximo,
            }
            for c in calificaciones_creadas
        ],
        "veredicto": estado_veredicto,
    }