"""
Modelos del dominio "Conferencia y configuración".

Este archivo define dos tablas del modelo relacional del Sprint 0:
  - conferencia: cada fila es una edición del evento, con sus fechas, los
    plazos de cada etapa del proceso científico (HU-13) y la jornada diaria
    de la agenda (HU-35).
  - criterio_evaluacion: la rúbrica con la que el comité evalúa los
    artículos de cada edición (HU-22.2).

Orden de las etapas (se valida en el serializador y en la base de datos):

    limite_postulacion < limite_revision < limite_correccion < limite_version_final
                                                                      |
                                       antes del día de fecha_inicio_evento
                                                                      |
                                        fecha_inicio_evento <= fecha_fin_evento

Orden de la jornada de cada día del evento (HU-35):

    hora_inicio_jornada < inicio_almuerzo < fin_almuerzo < hora_fin_jornada

Las franjas horarias de la agenda se calculan con esa jornada y la
duración de cada presentación (ver jornada.py); no se guardan.
"""

from datetime import time

from django.db import models
from django.db.models import F, Q
from django.db.models.functions import Lower
from django.utils import timezone

class ConferenciaQuerySet(models.QuerySet):
    """Consultas de la tabla "conferencia"."""

    def vigente(self):
        """
        Devuelve la edición vigente de la conferencia, o None si no hay.

        La edición vigente es la próxima que todavía no ha terminado: la de
        fecha de inicio más cercana entre las que tienen fecha_fin_evento de
        hoy en adelante. Así, cuando termina una edición, la siguiente pasa a
        ser la vigente sin que nadie tenga que marcarla.

        La usan la postulación (HU-14) y la edición de artículos (HU-20) para
        saber a qué edición pertenece un artículo y si el plazo sigue abierto.
        """
        # localdate() es la fecha de hoy en America/Bogota (TIME_ZONE en settings.py).
        return (
            self.filter(fecha_fin_evento__gte=timezone.localdate())
            .order_by("fecha_inicio_evento", "id")
            .first()
        )


class Conferencia(models.Model):
    """
    Edición de la conferencia (tabla "conferencia"), con sus plazos (HU-13).

    Los plazos son fecha y hora (timestamptz): una postulación cierra, por
    ejemplo, el 15 de marzo a las 23:59 de Colombia. Las fechas del evento son
    solo días (date), porque el horario de cada día lo define la agenda.
    """

    nombre = models.CharField("nombre", max_length=200)

    # --- Días del evento ---------------------------------------------------
    fecha_inicio_evento = models.DateField("fecha de inicio del evento")
    fecha_fin_evento = models.DateField("fecha de fin del evento")

    # --- Plazos de cada etapa ----------------------------------------------
    # Hasta cuándo los autores pueden postular y editar artículos (HU-14 y HU-20).
    limite_postulacion = models.DateTimeField("límite de postulación")

    # Hasta cuándo el comité puede evaluar los artículos.
    limite_revision = models.DateTimeField("límite de revisión")

    # Hasta cuándo los autores pueden subir la versión corregida.
    limite_correccion = models.DateTimeField("límite de corrección")

        # Hasta cuándo se recibe la versión final para la publicación.
    limite_version_final = models.DateTimeField("límite de versión final")

    # --- Jornada diaria de la agenda (HU-35) --------------------------------
    # La misma para cada día del evento, de lunes a viernes. Son horas de
    # Colombia sin fecha (time). Los valores por defecto son una jornada
    # típica: 08:00 a 12:00 y 14:00 a 18:00, con presentaciones de 20 minutos.
    hora_inicio_jornada = models.TimeField("hora de inicio de la jornada", default=time(8, 0))
    inicio_almuerzo = models.TimeField("inicio del almuerzo", default=time(12, 0))
    fin_almuerzo = models.TimeField("fin del almuerzo", default=time(14, 0))
    hora_fin_jornada = models.TimeField("hora de fin de la jornada", default=time(18, 0))
    duracion_presentacion_min = models.PositiveSmallIntegerField(
        "duración de cada presentación (minutos)", default=20
    )

    # La agenda se ve para autores y asistentes solo cuando el comité la
    # publica (HU-38). Mientras sea False, es un borrador del comité.
    agenda_publicada = models.BooleanField("agenda publicada", default=False)

    # Manager con la consulta de la edición vigente: Conferencia.objects.vigente()
    objects = ConferenciaQuerySet.as_manager()

    class Meta:
        db_table = "conferencia"
        verbose_name = "conferencia"
        verbose_name_plural = "conferencias"
        ordering = ["-fecha_inicio_evento"]

        # Restricciones en la base de datos: aunque alguien guarde una
        # conferencia sin pasar por la API (panel de administración o
        # consola), PostgreSQL rechaza las fechas fuera de orden.
        # La comparación del límite de versión final con el día de inicio del
        # evento se hace solo en el serializador, porque compara una fecha con
        # hora contra un día y depende de la zona horaria de Colombia.
        constraints = [
            models.CheckConstraint(
                condition=Q(limite_postulacion__lt=F("limite_revision")),
                name="ck_conferencia_postulacion_antes_revision",
            ),
            models.CheckConstraint(
                condition=Q(limite_revision__lt=F("limite_correccion")),
                name="ck_conferencia_revision_antes_correccion",
            ),
            models.CheckConstraint(
                condition=Q(limite_correccion__lt=F("limite_version_final")),
                name="ck_conferencia_correccion_antes_version_final",
            ),
            models.CheckConstraint(
                condition=Q(fecha_inicio_evento__lte=F("fecha_fin_evento")),
                name="ck_conferencia_inicio_antes_fin_evento",
            ),
            # Jornada de la agenda en orden (HU-35).
            models.CheckConstraint(
                condition=Q(hora_inicio_jornada__lt=F("inicio_almuerzo")),
                name="ck_conferencia_jornada_antes_almuerzo",
            ),
            models.CheckConstraint(
                condition=Q(inicio_almuerzo__lt=F("fin_almuerzo")),
                name="ck_conferencia_almuerzo_en_orden",
            ),
            models.CheckConstraint(
                condition=Q(fin_almuerzo__lt=F("hora_fin_jornada")),
                name="ck_conferencia_almuerzo_antes_fin_jornada",
            ),
            models.CheckConstraint(
                condition=Q(duracion_presentacion_min__gte=5)
                & Q(duracion_presentacion_min__lte=240),
                name="ck_conferencia_duracion_5_a_240",
            ),
        ]

    def __str__(self):
        return f"{self.nombre} ({self.fecha_inicio_evento:%Y})"

    def postulacion_abierta(self):
        """
        Indica si todavía se pueden postular o editar artículos.

        Uso en la HU-14 y la HU-20:
            conferencia = Conferencia.objects.vigente()
            if conferencia is None or not conferencia.postulacion_abierta():
                -> rechazar con 400
        """
        return timezone.now() <= self.limite_postulacion


# ---------------------------------------------------------------------------
# RÚBRICA DE EVALUACIÓN (HU-22.2)
# ---------------------------------------------------------------------------
class CriterioEvaluacion(models.Model):
    """
    Criterio de la rúbrica de evaluación de una edición (tabla "criterio_evaluacion").

    Cada edición de la conferencia tiene su propia rúbrica: por ejemplo,
    "Originalidad" sobre 20 puntos, "Metodología" sobre 30... El comité
    calificará cada artículo con estos criterios en la etapa de revisión.

    El orden de la rúbrica es el orden en que se configuraron los criterios
    (el id): el modelo relacional no tiene una columna de orden.
    """

    # on_delete=CASCADE: la rúbrica no existe sin su edición.
    conferencia = models.ForeignKey(
        Conferencia,
        on_delete=models.CASCADE,
        related_name="criterios",
        verbose_name="conferencia",
    )
    nombre = models.CharField("nombre", max_length=100)
    descripcion = models.TextField("descripción", blank=True)

    # Puntaje más alto que puede recibir un artículo en este criterio.
    puntaje_maximo = models.PositiveSmallIntegerField("puntaje máximo")

    class Meta:
        db_table = "criterio_evaluacion"
        verbose_name = "criterio de evaluación"
        verbose_name_plural = "criterios de evaluación"
        ordering = ["conferencia", "id"]

        # Reglas también en la base de datos:
        #   - una edición no repite el nombre de un criterio, sin importar
        #     mayúsculas ("Metodología" y "metodología" son el mismo);
        #   - el puntaje máximo va de 1 a 100.
        constraints = [
            models.UniqueConstraint(
                Lower("nombre"), "conferencia", name="uk_criterio_evaluacion_nombre"
            ),
            models.CheckConstraint(
                condition=Q(puntaje_maximo__gte=1) & Q(puntaje_maximo__lte=100),
                name="ck_criterio_evaluacion_puntaje_1_a_100",
            ),
        ]

    def __str__(self):
        return f"{self.nombre} ({self.puntaje_maximo} puntos)"