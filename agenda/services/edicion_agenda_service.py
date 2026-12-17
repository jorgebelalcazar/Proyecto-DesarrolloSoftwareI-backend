"""
Edición manual de sesiones y presentaciones con detección transaccional de choques (HU-37).

Cada modificación corre dentro de transaction.atomic() bloqueando la fila de
la conferencia (select_for_update), para que dos miembros del Comité que
editen la agenda al mismo tiempo no puedan crear traslapes de sala ni dejar
al mismo autor o coautor en salas paralelas.

Reutiliza:
- dias_de_la_agenda y franjas_de_la_jornada (conferencias/jornada.py) para
  validar días hábiles (lunes a viernes) y franjas sin invadir el almuerzo.
- correos_en_conflicto (revisiones/reglas.py) para detectar choques por el
  autor responsable o cualquiera de sus coautores sin importar mayúsculas.
"""

from datetime import date, datetime, timedelta

from django.db import IntegrityError, transaction

from agenda.excepciones import ConflictoAgenda
from agenda.models import Presentacion, Sesion
from conferencias.jornada import dias_de_la_agenda, franjas_de_la_jornada
from conferencias.models import Conferencia
from revisiones.reglas import correos_en_conflicto


def _a_datetime(hora):
    """Convierte un time en datetime sobre una fecha fija para restar o sumar duraciones."""
    return datetime.combine(date.min, hora)


def _sumar_delta(hora, delta):
    """Suma un timedelta a una hora sin permitir cruzar de día (23:59 -> 00:00)."""
    resultado = _a_datetime(hora) + delta
    if resultado.date() != date.min:
        raise ConflictoAgenda("El horario resultante se sale del rango del día (00:00 a 23:59).")
    return resultado.time()


def validar_sala_de_conferencia(sala, conferencia):
    """La sala asignada debe pertenecer a la misma edición de la conferencia."""
    if sala.conferencia_id != conferencia.id:
        raise ConflictoAgenda("La sala seleccionada no pertenece a esta edición de la conferencia.")


def validar_dia_agenda(conferencia, fecha):
    """La fecha debe ser un día hábil (lunes a viernes) dentro de la edición."""
    if fecha not in dias_de_la_agenda(conferencia):
        raise ConflictoAgenda(
            "La fecha debe ser un día hábil (lunes a viernes) entre el "
            f"{conferencia.fecha_inicio_evento:%d/%m/%Y} y el "
            f"{conferencia.fecha_fin_evento:%d/%m/%Y}."
        )


def validar_franja_presentacion(conferencia, hora_inicio, hora_fin):
    """El horario de una presentación debe coincidir con una franja válida de la jornada."""
    if hora_inicio >= hora_fin:
        raise ConflictoAgenda("La hora de inicio debe ser anterior a la hora de fin.")

    if (hora_inicio, hora_fin) not in franjas_de_la_jornada(conferencia):
        raise ConflictoAgenda(
            "El horario no corresponde a una franja válida de la jornada "
            f"(duración de {conferencia.duracion_presentacion_min} minutos, sin invadir el almuerzo)."
        )


def validar_bloque_sesion(conferencia, hora_inicio, hora_fin):
    """El bloque de una sesión debe caer completo en la mañana o en la tarde."""
    if hora_inicio >= hora_fin:
        raise ConflictoAgenda("La hora de inicio debe ser anterior a la hora de fin.")

    en_manana = (
        conferencia.hora_inicio_jornada <= hora_inicio
        and hora_fin <= conferencia.inicio_almuerzo
    )
    en_tarde = (
        conferencia.fin_almuerzo <= hora_inicio
        and hora_fin <= conferencia.hora_fin_jornada
    )
    if not (en_manana or en_tarde):
        raise ConflictoAgenda(
            "El horario de la sesión debe estar dentro de la jornada de mañana o tarde, "
            "sin invadir el almuerzo."
        )


def validar_sin_choque_presentacion(
    conferencia, articulo, sala, fecha, hora_inicio, hora_fin, excluir_ids=()
):
    """
    Rechaza con 400 si otra presentación se traslapa en sala o en ponente/coautores.

    Dos intervalos [inicio_a, fin_a) y [inicio_b, fin_b) se traslapan cuando
    inicio_a < fin_b y fin_a > inicio_b.
    """
    correos_articulo = correos_en_conflicto(articulo)

    traslapadas = (
        Presentacion.objects.filter(
            sesion__conferencia=conferencia,
            fecha=fecha,
            hora_inicio__lt=hora_fin,
            hora_fin__gt=hora_inicio,
        )
        .exclude(pk__in=excluir_ids)
        .select_related("sala", "articulo__autor_responsable")
        .prefetch_related("articulo__coautores")
    )

    for otra in traslapadas:

        if otra.sala_id == sala.id:
            raise ConflictoAgenda(
                f"Choque de sala: {sala.nombre} ya tiene el artículo #{otra.articulo_id} "
                f"el {fecha:%d/%m/%Y} de {otra.hora_inicio:%H:%M} a {otra.hora_fin:%H:%M}."
            )

 
        correos_comunes = sorted(correos_articulo & correos_en_conflicto(otra.articulo))
        if correos_comunes:
            raise ConflictoAgenda(
                f"Choque de ponente: {', '.join(correos_comunes)} ya tiene una presentación "
                f"simultánea en {otra.sala.nombre} el {fecha:%d/%m/%Y} "
                f"de {otra.hora_inicio:%H:%M} a {otra.hora_fin:%H:%M}."
            )


def validar_sin_choque_sesion(conferencia, sala, fecha, hora_inicio, hora_fin, excluir_sesion_id=None):
    """Rechaza con 400 si otra sesión ocupa la misma sala en un horario traslapado."""
    qs = Sesion.objects.filter(
        conferencia=conferencia,
        sala=sala,
        fecha=fecha,
        hora_inicio__lt=hora_fin,
        hora_fin__gt=hora_inicio,
    )
    if excluir_sesion_id is not None:
        qs = qs.exclude(pk=excluir_sesion_id)

    otra = qs.first()
    if otra is not None:
        raise ConflictoAgenda(
            f"Choque de sesión: {sala.nombre} ya tiene otra sesión programada el "
            f"{fecha:%d/%m/%Y} de {otra.hora_inicio:%H:%M} a {otra.hora_fin:%H:%M}."
        )


def actualizar_presentacion(presentacion_id, datos):
    """
    Reasigna sala, fecha, horario, sesión u orden de una presentación (HU-37.1a y HU-37.1b).

    Si se envía hora_inicio sin hora_fin, calcula hora_fin sumando la duración
    configurada en la conferencia. Conserva el estado actual (BORRADOR o PUBLICADA).
    """
    with transaction.atomic():

        base = Presentacion.objects.select_related("sesion__conferencia").get(pk=presentacion_id)
        conferencia = Conferencia.objects.select_for_update().get(pk=base.sesion.conferencia_id)
        presentacion = (
            Presentacion.objects.select_related("sesion", "sala", "articulo__autor_responsable")
            .prefetch_related("articulo__coautores")
            .get(pk=presentacion_id)
        )

        nueva_sesion = datos.get("sesion", presentacion.sesion)
        if nueva_sesion.conferencia_id != conferencia.id:
            raise ConflictoAgenda(
                "La sesión seleccionada no pertenece a esta edición de la conferencia."
            )

        nueva_sala = datos.get("sala", presentacion.sala)
        nueva_fecha = datos.get("fecha", presentacion.fecha)
        nueva_hora_inicio = datos.get("hora_inicio", presentacion.hora_inicio)
        nuevo_orden = datos.get("orden", presentacion.orden)

        if "hora_fin" in datos:
            nueva_hora_fin = datos["hora_fin"]
        elif "hora_inicio" in datos:
            nueva_hora_fin = _sumar_delta(
                nueva_hora_inicio, timedelta(minutes=conferencia.duracion_presentacion_min)
            )
        else:
            nueva_hora_fin = presentacion.hora_fin

        validar_sala_de_conferencia(nueva_sala, conferencia)
        validar_dia_agenda(conferencia, nueva_fecha)
        validar_franja_presentacion(conferencia, nueva_hora_inicio, nueva_hora_fin)
        validar_sin_choque_presentacion(
            conferencia=conferencia,
            articulo=presentacion.articulo,
            sala=nueva_sala,
            fecha=nueva_fecha,
            hora_inicio=nueva_hora_inicio,
            hora_fin=nueva_hora_fin,
            excluir_ids=[presentacion.id],
        )

        presentacion.sesion = nueva_sesion
        presentacion.sala = nueva_sala
        presentacion.fecha = nueva_fecha
        presentacion.hora_inicio = nueva_hora_inicio
        presentacion.hora_fin = nueva_hora_fin
        presentacion.orden = nuevo_orden
        try:
            presentacion.save(
                update_fields=["sesion", "sala", "fecha", "hora_inicio", "hora_fin", "orden"]
            )
        except IntegrityError:
            raise ConflictoAgenda("Choque de sala: ese espacio ya está ocupado en ese horario.")

        return presentacion


def actualizar_sesion(sesion_id, datos):
    """
    Reasigna sala, fecha, horario o metadatos de una sesión y mueve sus presentaciones (HU-37).

    Si cambia hora_inicio, todas las presentaciones de la sesión se desplazan
    el mismo delta en minutos y se valida que sigan cabiendo en el bloque,
    que caigan en franjas válidas y que no choquen con ninguna otra presentación.
    Si falla una sola validación, la transacción revierte todo.
    """
    with transaction.atomic():

        base = Sesion.objects.select_related("conferencia").get(pk=sesion_id)
        conferencia = Conferencia.objects.select_for_update().get(pk=base.conferencia_id)
        sesion = Sesion.objects.select_related("sala", "linea_tematica").get(pk=sesion_id)


        nueva_sala = datos.get("sala", sesion.sala)
        nueva_fecha = datos.get("fecha", sesion.fecha)
        nueva_hora_inicio = datos.get("hora_inicio", sesion.hora_inicio)
        nuevo_titulo = datos.get("titulo", sesion.titulo)
        nueva_linea = datos.get("linea_tematica", sesion.linea_tematica)

        duracion_sesion = _a_datetime(sesion.hora_fin) - _a_datetime(sesion.hora_inicio)
        if "hora_fin" in datos:
            nueva_hora_fin = datos["hora_fin"]
        elif "hora_inicio" in datos:
            nueva_hora_fin = _sumar_delta(nueva_hora_inicio, duracion_sesion)
        else:
            nueva_hora_fin = sesion.hora_fin

        delta = _a_datetime(nueva_hora_inicio) - _a_datetime(sesion.hora_inicio)


        validar_sala_de_conferencia(nueva_sala, conferencia)
        validar_dia_agenda(conferencia, nueva_fecha)
        validar_bloque_sesion(conferencia, nueva_hora_inicio, nueva_hora_fin)
        validar_sin_choque_sesion(
            conferencia=conferencia,
            sala=nueva_sala,
            fecha=nueva_fecha,
            hora_inicio=nueva_hora_inicio,
            hora_fin=nueva_hora_fin,
            excluir_sesion_id=sesion.id,
        )

        presentaciones = list(
            sesion.presentaciones.select_related("articulo__autor_responsable", "sala")
            .prefetch_related("articulo__coautores")
        )
        ids_sesion = [p.id for p in presentaciones]

        plan = []
        for presentacion in presentaciones:
            p_inicio = _sumar_delta(presentacion.hora_inicio, delta)
            p_fin = _sumar_delta(presentacion.hora_fin, delta)
            if p_inicio < nueva_hora_inicio or p_fin > nueva_hora_fin:
                raise ConflictoAgenda(
                    "Las presentaciones de la sesión no caben en el nuevo horario indicado."
                )
            validar_franja_presentacion(conferencia, p_inicio, p_fin)
            validar_sin_choque_presentacion(
                conferencia=conferencia,
                articulo=presentacion.articulo,
                sala=nueva_sala,
                fecha=nueva_fecha,
                hora_inicio=p_inicio,
                hora_fin=p_fin,
                excluir_ids=ids_sesion,
            )
            plan.append((presentacion, p_inicio, p_fin))

       
        plan.sort(key=lambda item: item[0].hora_inicio, reverse=(delta > timedelta(0)))

        try:
            sesion.sala = nueva_sala
            sesion.fecha = nueva_fecha
            sesion.hora_inicio = nueva_hora_inicio
            sesion.hora_fin = nueva_hora_fin
            sesion.titulo = nuevo_titulo
            sesion.linea_tematica = nueva_linea
            sesion.save(
                update_fields=[
                    "sala", "fecha", "hora_inicio", "hora_fin", "titulo", "linea_tematica",
                ]
            )
            for presentacion, p_inicio, p_fin in plan:
                presentacion.sala = nueva_sala
                presentacion.fecha = nueva_fecha
                presentacion.hora_inicio = p_inicio
                presentacion.hora_fin = p_fin
                presentacion.save(update_fields=["sala", "fecha", "hora_inicio", "hora_fin"])
        except IntegrityError:
            raise ConflictoAgenda("Choque de sala: ese espacio ya está ocupado en ese horario.")

        return sesion