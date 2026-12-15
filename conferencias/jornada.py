"""
Jornada diaria de la agenda del evento (HU-35).

Cada día del evento (de lunes a viernes) tiene la misma jornada:

    hora_inicio_jornada ── mañana ── inicio_almuerzo   (almuerzo)   fin_almuerzo ── tarde ── hora_fin_jornada

La mañana y la tarde se parten en franjas de "duracion_presentacion_min"
minutos: en cada franja va una presentación por sala. Las franjas no se
guardan en la base de datos: se calculan con estas funciones, así cambiar la
jornada nunca deja franjas viejas guardadas.

Ejemplo: jornada de 08:00 a 12:00 y de 14:00 a 18:00, con presentaciones de
60 minutos -> 08:00-09:00, 09:00-10:00, ..., 16:00-17:00, 17:00-18:00.

Las usan la configuración de la conferencia (HU-35) y la agenda
(HU-36 a HU-39), para que todas partan las horas de la misma forma.
"""

from datetime import date, datetime, timedelta

# Límites de la duración de una presentación, en minutos.
DURACION_MINIMA_MIN = 5
DURACION_MAXIMA_MIN = 240


def franjas_del_bloque(desde, hasta, duracion_min):
    """
    Parte un bloque del día (la mañana o la tarde) en franjas de la duración dada.

    Devuelve una lista de tuplas (inicio, fin) con objetos time. Los minutos
    que sobran al final del bloque no forman una franja: una presentación
    nunca invade el almuerzo ni pasa de la hora de fin de la jornada.
    """
    franjas = []
    paso = timedelta(minutes=duracion_min)
    inicio = datetime.combine(date.min, desde)
    limite = datetime.combine(date.min, hasta)
    while inicio + paso <= limite:
        franjas.append((inicio.time(), (inicio + paso).time()))
        inicio += paso
    return franjas


def franjas_de_la_jornada(conferencia):
    """Todas las franjas de un día del evento: primero las de la mañana y luego las de la tarde."""
    duracion = conferencia.duracion_presentacion_min
    return (
        franjas_del_bloque(conferencia.hora_inicio_jornada, conferencia.inicio_almuerzo, duracion)
        + franjas_del_bloque(conferencia.fin_almuerzo, conferencia.hora_fin_jornada, duracion)
    )


def dias_de_la_agenda(conferencia):
    """
    Días del evento en que hay agenda: de lunes a viernes, entre la fecha de
    inicio y la de fin. Los sábados y domingos se saltan.
    """
    dias = []
    dia = conferencia.fecha_inicio_evento
    while dia <= conferencia.fecha_fin_evento:
        if dia.weekday() < 5:  # 0 = lunes ... 4 = viernes
            dias.append(dia)
        dia += timedelta(days=1)
    return dias