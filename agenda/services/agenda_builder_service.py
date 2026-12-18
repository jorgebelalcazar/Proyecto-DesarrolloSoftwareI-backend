"""
Verificador de choques y guardado del borrador de la agenda (HU-36.1b y HU-36.1c).

  - validar_cero_choques: revisa cualquier propuesta (de la IA o del
    algoritmo) antes de guardarla. Es la garantía de "0 choques".
  - persistir_borrador_agenda: reemplaza el borrador anterior por el nuevo en
    SESION y PRESENTACION, en una sola transacción.

Una "asignación" es un dict con: articulo_id, linea_tematica_id, sala_id,
fecha (date), hora_inicio y hora_fin (time).
"""

from django.db import transaction

from conferencias.models import Conferencia
from core.models import LineaTematica

from ..excepciones import AgendaNoGenerable
from ..models import Presentacion, Sesion


class ConflictoAgendaError(Exception):
    """La propuesta rompe una regla dura: hueco inexistente, artículo repetido o choque."""


def validar_cero_choques(asignaciones, ponentes, huecos_validos):
    """
    Verificador de restricciones duras (HU-36.1b). Lanza ConflictoAgendaError si:
      1. un artículo está en un hueco que no existe (día, franja o sala de otra edición);
      2. un artículo aparece dos veces;
      3. una sala tiene dos artículos en la misma fecha y franja;
      4. un ponente (autor responsable o coautor) está en dos salas a la vez.

    ponentes: {articulo_id: correos de sus ponentes}.
    huecos_validos: {(fecha, hora_inicio, hora_fin, sala_id)} de la edición.
    """
    articulos_vistos = set()
    salas_ocupadas = set()      # (fecha, hora_inicio, sala_id)
    ponentes_ocupados = {}      # (fecha, hora_inicio, correo) -> articulo_id

    for item in asignaciones:
        articulo_id = item["articulo_id"]
        fecha, inicio = item["fecha"], item["hora_inicio"]

        if (fecha, inicio, item["hora_fin"], item["sala_id"]) not in huecos_validos:
            raise ConflictoAgendaError(f"El artículo #{articulo_id} quedó en un día, franja o sala que no existe.")

        if articulo_id in articulos_vistos:
            raise ConflictoAgendaError(f"El artículo #{articulo_id} está programado dos veces.")
        articulos_vistos.add(articulo_id)

        if (fecha, inicio, item["sala_id"]) in salas_ocupadas:
            raise ConflictoAgendaError(
                f"Choque de sala: la sala #{item['sala_id']} tiene dos ponencias el {fecha} a las {inicio:%H:%M}."
            )
        salas_ocupadas.add((fecha, inicio, item["sala_id"]))

        for correo in ponentes[articulo_id]:
            otro = ponentes_ocupados.get((fecha, inicio, correo))
            if otro is not None:
                raise ConflictoAgendaError(
                    f"Choque de ponente: los artículos #{otro} y #{articulo_id} comparten "
                    f"un ponente el {fecha} a las {inicio:%H:%M}."
                )
            ponentes_ocupados[(fecha, inicio, correo)] = articulo_id


def agrupar_en_sesiones(asignaciones):
    """
    Agrupa las asignaciones en sesiones: franjas SEGUIDAS de una misma línea
    temática, en la misma sala y el mismo día.

    Si entre dos ponencias hay un hueco (otra línea o el almuerzo), son dos
    sesiones distintas: así una sesión nunca se cruza con otra en su sala.
    """
    sesiones = []
    for item in sorted(asignaciones, key=lambda a: (a["fecha"], a["sala_id"], a["hora_inicio"])):
        actual = sesiones[-1] if sesiones else None
        continua = (
            actual is not None
            and actual[-1]["fecha"] == item["fecha"]
            and actual[-1]["sala_id"] == item["sala_id"]
            and actual[-1]["linea_tematica_id"] == item["linea_tematica_id"]
            and actual[-1]["hora_fin"] == item["hora_inicio"]
        )
        if continua:
            actual.append(item)
        else:
            sesiones.append([item])
    return sesiones


def persistir_borrador_agenda(conferencia, asignaciones):
    """
    Guarda la propuesta como BORRADOR en SESION y PRESENTACION (HU-36.1c).

    En una sola transacción:
      1. Bloquea la fila de la conferencia (select_for_update): si dos miembros
         del comité generan a la vez, el segundo espera al primero.
      2. Revisa de nuevo, ya con el bloqueo, que la agenda no esté publicada.
      3. Borra el borrador anterior de la edición y guarda el nuevo.
    Si algo falla, no queda ni el borrador viejo a medias ni el nuevo.

    Devuelve las sesiones creadas.
    """
    with transaction.atomic():
        conferencia = Conferencia.objects.select_for_update().get(pk=conferencia.pk)
        if conferencia.agenda_publicada:
            raise AgendaNoGenerable(
                "La agenda ya está publicada: no se puede generar una nueva propuesta."
            )

        # Las presentaciones se borran con su sesión (on_delete=CASCADE).
        Sesion.objects.filter(conferencia=conferencia, estado=Sesion.Estado.BORRADOR).delete()

        nombres_lineas = dict(LineaTematica.objects.values_list("id", "nombre"))
        creadas = []
        for grupo in agrupar_en_sesiones(asignaciones):
            primera = grupo[0]
            sesion = Sesion.objects.create(
                conferencia=conferencia,
                sala_id=primera["sala_id"],
                linea_tematica_id=primera["linea_tematica_id"],
                titulo=f"Sesión: {nombres_lineas[primera['linea_tematica_id']]}",
                fecha=primera["fecha"],
                hora_inicio=primera["hora_inicio"],
                hora_fin=grupo[-1]["hora_fin"],
            )

            Presentacion.objects.bulk_create([
                Presentacion(
                    sesion=sesion,
                    articulo_id=item["articulo_id"],
                    sala_id=item["sala_id"],
                    fecha=item["fecha"],
                    hora_inicio=item["hora_inicio"],
                    hora_fin=item["hora_fin"],
                    orden=orden,
                )
                for orden, item in enumerate(grupo, start=1)
            ])
            creadas.append(sesion)
    return creadas