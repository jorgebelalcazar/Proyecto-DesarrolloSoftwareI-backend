from collections import defaultdict
from datetime import date, time
from typing import Any

from django.db import transaction

from agenda.models import Presentacion, Sala, Sesion
from conferencias.models import Conferencia


class ConflictoAgendaError(Exception):
    """Se lanza cuando la propuesta viola una restricción dura de sala, franja o ponente."""


def validar_cero_choques(propuesta: list[dict[str, Any]]) -> None:
    """
    HU-36.1b: Verificador formal de restricciones duras.
    Comprueba:
    1. Ningún artículo programado dos veces.
    2. Ninguna sala con dos ponencias en la misma fecha y franja horaria.
    3. Ningún ponente (autor responsable o coautor) asignado en salas paralelas a la misma hora.
    """
    articulos_vistos = set()
    slots_sala = set()        # (fecha, sala_id, hora_inicio)
    slots_ponente = set()     # (fecha, ponente_key, hora_inicio)

    for item in propuesta:
        art_id = item["articulo_id"]
        fecha = item["fecha"]
        sala_id = item["sala_id"]
        h_ini = item["hora_inicio"]
        h_fin = item["hora_fin"]

        if h_ini >= h_fin:
            raise ConflictoAgendaError(f"Franja inválida ({h_ini} - {h_fin}) para artículo #{art_id}.")

        if art_id in articulos_vistos:
            raise ConflictoAgendaError(f"El artículo #{art_id} está duplicado en la propuesta.")
        articulos_vistos.add(art_id)

        clave_sala = (fecha, sala_id, h_ini)
        if clave_sala in slots_sala:
            raise ConflictoAgendaError(
                f"Choque de sala: Sala #{sala_id} tiene más de una ponencia el {fecha} a las {h_ini}."
            )
        slots_sala.add(clave_sala)

        for pkey in item.get("ponentes_keys", []):
            clave_ponente = (fecha, pkey, h_ini)
            if clave_ponente in slots_ponente:
                raise ConflictoAgendaError(
                    f"Choque de ponente ({pkey}): asignado en paralelo el {fecha} a las {h_ini}."
                )
            slots_ponente.add(clave_ponente)


@transaction.atomic
def persistir_borrador_agenda(
    conferencia: Conferencia,
    propuesta: list[dict[str, Any]],
) -> dict[str, Any]:
    """
    HU-36.1c: Persiste la propuesta validada en SESION y PRESENTACION en estado BORRADOR.
    Si existe un borrador previo no publicado de la misma conferencia, lo reemplaza limpiamente.
    """
    validar_cero_choques(propuesta)

    # Limpiar borradores anteriores de la conferencia para permitir regenerar propuesta
    Presentacion.objects.filter(
        sesion__conferencia=conferencia,
        estado=Presentacion.Estado.BORRADOR,
    ).delete()
    Sesion.objects.filter(
        conferencia=conferencia,
        estado=Sesion.Estado.BORRADOR,
    ).delete()

    if not propuesta:
        return {"sesiones_creadas": 0, "presentaciones_creadas": 0, "sesiones": []}

    # Agrupar ponencias por (fecha, sala_id, linea_tematica_id) para crear sesiones temáticas coherentes
    grupos: dict[tuple[str, int, int], list[dict[str, Any]]] = defaultdict(list)
    for item in propuesta:
        clave = (item["fecha"], item["sala_id"], item["linea_tematica_id"])
        grupos[clave].append(item)

    salas_map = {s.id: s for s in Sala.objects.filter(conferencia=conferencia)}
    sesiones_resumen = []
    total_presentaciones = 0

    for (fecha_iso, sala_id, linea_id), items in sorted(grupos.items()):
        items.sort(key=lambda x: x["hora_inicio"])
        fecha_obj = date.fromisoformat(fecha_iso)
        h_inicio_sesion = time.fromisoformat(items[0]["hora_inicio"])
        h_fin_sesion = time.fromisoformat(items[-1]["hora_fin"])
        linea_nombre = items[0]["linea_tematica"]

        sesion = Sesion.objects.create(
            conferencia=conferencia,
            sala=salas_map[sala_id],
            linea_tematica_id=linea_id,
            titulo=f"Sesión: {linea_nombre}",
            fecha=fecha_obj,
            hora_inicio=h_inicio_sesion,
            hora_fin=h_fin_sesion,
            estado=Sesion.Estado.BORRADOR,
        )

        presentaciones_objs = []
        for idx, item in enumerate(items, start=1):
            presentaciones_objs.append(
                Presentacion(
                    sesion=sesion,
                    articulo_id=item["articulo_id"],
                    sala=salas_map[sala_id],
                    fecha=fecha_obj,
                    hora_inicio=time.fromisoformat(item["hora_inicio"]),
                    hora_fin=time.fromisoformat(item["hora_fin"]),
                    orden=idx,
                    estado=Presentacion.Estado.BORRADOR,
                )
            )

        Presentacion.objects.bulk_create(presentaciones_objs)
        total_presentaciones += len(presentaciones_objs)

        sesiones_resumen.append({
            "sesion_id": sesion.id,
            "titulo": sesion.titulo,
            "fecha": fecha_iso,
            "sala_id": sala_id,
            "sala_nombre": salas_map[sala_id].nombre,
            "linea_tematica_id": linea_id,
            "linea_tematica": linea_nombre,
            "hora_inicio": items[0]["hora_inicio"],
            "hora_fin": items[-1]["hora_fin"],
            "estado": sesion.estado,
            "presentaciones": items,
        })

    return {
        "sesiones_creadas": len(sesiones_resumen),
        "presentaciones_creadas": total_presentaciones,
        "sesiones": sesiones_resumen,
    }