"""
Modelos del dominio "Agenda del evento" (HU-35 a HU-40).

Este archivo define la tabla "sala" del modelo relacional: los espacios
donde se presentan los artículos de cada edición (HU-35). Cada edición de la
conferencia tiene sus propias salas, porque el lugar del evento puede cambiar
de un año a otro.

La jornada diaria (horas y duración de cada presentación) está en la tabla
"conferencia" (conferencias/models.py) y las franjas se calculan con
conferencias/jornada.py.
"""

from django.db import models
from django.db.models import Q
from django.db.models.functions import Lower

from conferencias.models import Conferencia


class Sala(models.Model):
    """
    Sala del evento (tabla "sala"), de una edición de la conferencia (HU-35).

    En cada franja horaria, una sala recibe una sola presentación (HU-36 y
    HU-37). El enlace virtual es opcional: sirve para salas híbridas o
    virtuales y se muestra en la ficha de la presentación (HU-40).
    """

    # on_delete=CASCADE: las salas no existen sin su edición.
    conferencia = models.ForeignKey(
        Conferencia,
        on_delete=models.CASCADE,
        related_name="salas",
        verbose_name="conferencia",
    )
    nombre = models.CharField("nombre", max_length=100)

    # Cuántas personas caben en la sala.
    capacidad = models.PositiveIntegerField("capacidad")

    # Enlace de la reunión virtual (Meet, Teams, Zoom...), si la sala lo tiene.
    enlace_virtual = models.URLField("enlace virtual", max_length=500, blank=True)

    class Meta:
        db_table = "sala"
        verbose_name = "sala"
        verbose_name_plural = "salas"
        ordering = ["conferencia", "nombre", "id"]

        # Reglas también en la base de datos:
        #   - una edición no repite el nombre de una sala, sin importar
        #     mayúsculas ("Sala 1" y "sala 1" son la misma);
        #   - la capacidad es de al menos una persona.
        constraints = [
            models.UniqueConstraint(Lower("nombre"), "conferencia", name="uk_sala_nombre"),
            models.CheckConstraint(condition=Q(capacidad__gte=1), name="ck_sala_capacidad_positiva"),
        ]

    def __str__(self):
        return f"{self.nombre} ({self.capacidad} personas)"