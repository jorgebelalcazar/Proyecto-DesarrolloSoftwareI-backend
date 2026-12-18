"""
Publicación oficial de la agenda (HU-38).

  - resumen_publicacion: lo que el comité ve antes de publicar (cuántas
    sesiones y ponencias hay, qué artículos con aval quedaron sin horario y
    si quedó en la agenda algún artículo que ya no tiene aval).
  - publicar_agenda: marca la conferencia con agenda_publicada = True y pasa
    sus sesiones y ponencias de BORRADOR a PUBLICADA, en una sola transacción.

Después de publicar:
  - la agenda se puede consultar en general (HU-39 y HU-40);
  - no se genera otra propuesta (HU-36) ni se cambia la jornada (HU-35);
  - el comité todavía puede resolver imprevistos con la edición manual (HU-37).
"""

from django.db import transaction

from conferencias.models import Conferencia

from ..excepciones import AgendaNoPublicable
from ..models import Presentacion, Sesion
from .ia_agenda_service import ESTADOS_CON_AVAL, articulos_con_aval


def resumen_publicacion(conferencia):
    """
    Revisión de cobertura de la agenda de la edición (HU-38, criterio 1).

    Devuelve:
      {"conferencia_id", "agenda_publicada", "sesiones", "presentaciones",
       "articulos_con_aval", "sin_horario": [{articulo_id, titulo}],
       "sin_aval_en_agenda": [{articulo_id, titulo, estado}], "puede_publicar"}
    """
    presentaciones = Presentacion.objects.filter(sesion__conferencia=conferencia)
    sesiones = Sesion.objects.filter(conferencia=conferencia, presentaciones__isnull=False).distinct()

    sin_horario = (
        articulos_con_aval(conferencia)
        .filter(presentacion__isnull=True)
        .values("id", "titulo")
    )
    sin_aval = (
        presentaciones.exclude(articulo__estado__in=ESTADOS_CON_AVAL)
        .order_by("articulo_id")
        .values("articulo_id", "articulo__titulo", "articulo__estado")
    )

    total_presentaciones = presentaciones.count()
    sin_aval_en_agenda = [
        {"articulo_id": fila["articulo_id"], "titulo": fila["articulo__titulo"], "estado": fila["articulo__estado"]}
        for fila in sin_aval
    ]
    return {
        "conferencia_id": conferencia.id,
        "agenda_publicada": conferencia.agenda_publicada,
        "sesiones": sesiones.count(),
        "presentaciones": total_presentaciones,
        "articulos_con_aval": articulos_con_aval(conferencia).count(),
        "sin_horario": [{"articulo_id": fila["id"], "titulo": fila["titulo"]} for fila in sin_horario],
        "sin_aval_en_agenda": sin_aval_en_agenda,
        "puede_publicar": (
            not conferencia.agenda_publicada and total_presentaciones > 0 and not sin_aval_en_agenda
        ),
    }


def publicar_agenda(conferencia, confirmar_sin_horario=False):
    """
    Publica la agenda de la edición (HU-38, criterio 2).

    Pasos, en una sola transacción y con la fila de la conferencia bloqueada
    (dos miembros del comité no publican ni editan a la vez):
      1. La agenda no puede estar ya publicada.
      2. Debe haber al menos una ponencia programada.
      3. No puede quedar en la agenda un artículo que perdió el aval (por
         ejemplo, pasó a NO_SELECCIONADO o fue deshabilitado después de generarla).
      4. Si hay artículos con aval sin horario, el comité debe confirmarlo
         (confirmar_sin_horario=True): es un aviso, no un bloqueo.
      5. agenda_publicada = True y sesiones y ponencias pasan a PUBLICADA.

    Devuelve el resumen de la agenda ya publicada.
    """
    with transaction.atomic():
        conferencia = Conferencia.objects.select_for_update().get(pk=conferencia.pk)
        resumen = resumen_publicacion(conferencia)

        if conferencia.agenda_publicada:
            raise AgendaNoPublicable("La agenda de esta edición ya está publicada.")

        if resumen["presentaciones"] == 0:
            raise AgendaNoPublicable(
                "No hay sesiones programadas: genere la agenda (HU-36) antes de publicarla."
            )

        if resumen["sin_aval_en_agenda"]:
            raise AgendaNoPublicable(
                "Hay artículos en la agenda que ya no tienen aval: genere de nuevo la propuesta.",
                sin_aval_en_agenda=resumen["sin_aval_en_agenda"],
            )

        if resumen["sin_horario"] and not confirmar_sin_horario:
            raise AgendaNoPublicable(
                f"{len(resumen['sin_horario'])} artículo(s) con aval quedaron sin horario. "
                "Para publicar de todos modos, envíe confirmar_sin_horario: true.",
                sin_horario=resumen["sin_horario"],
            )

        conferencia.agenda_publicada = True
        conferencia.save(update_fields=["agenda_publicada"])
        Sesion.objects.filter(conferencia=conferencia).update(estado=Sesion.Estado.PUBLICADA)
        Presentacion.objects.filter(sesion__conferencia=conferencia).update(
            estado=Presentacion.Estado.PUBLICADA
        )

    return resumen_publicacion(conferencia)