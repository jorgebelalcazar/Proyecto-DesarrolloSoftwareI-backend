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
    
class Sesion(models.Model):
    """
    Bloque temático de la agenda en un día y sala (tabla "sesion") (HU-36 a HU-39).

    Agrupa las presentaciones de una misma Línea Temática dentro de una sala
    en una fecha de lunes a viernes. Nace en estado BORRADOR al generar la
    propuesta con IA (HU-36) y pasa a PUBLICADA cuando el Comité publica la
    agenda oficial (HU-38).
    """

    class Estado(models.TextChoices):
        BORRADOR = "BORRADOR", "Borrador"
        PUBLICADA = "PUBLICADA", "Publicada"

    conferencia = models.ForeignKey(
        Conferencia,
        on_delete=models.CASCADE,
        related_name="sesiones",
        verbose_name="conferencia",
    )
    sala = models.ForeignKey(
        Sala,
        on_delete=models.PROTECT,
        related_name="sesiones",
        verbose_name="sala",
    )
    linea_tematica = models.ForeignKey(
        "core.LineaTematica",
        on_delete=models.PROTECT,
        related_name="sesiones",
        verbose_name="línea temática",
    )
    titulo = models.CharField("título de la sesión", max_length=200)
    fecha = models.DateField("fecha de la sesión")
    hora_inicio = models.TimeField("hora de inicio")
    hora_fin = models.TimeField("hora de fin")
    estado = models.CharField(
        "estado",
        max_length=20,
        choices=Estado.choices,
        default=Estado.BORRADOR,
    )

    class Meta:
        db_table = "sesion"
        verbose_name = "sesión"
        verbose_name_plural = "sesiones"
        ordering = ["fecha", "hora_inicio", "sala"]
        constraints = [
            models.CheckConstraint(
                condition=Q(hora_inicio__lt=models.F("hora_fin")),
                name="ck_sesion_inicio_antes_fin",
            ),
        ]

    def __str__(self):
        return f"{self.titulo} · {self.fecha} ({self.hora_inicio:%H:%M}-{self.hora_fin:%H:%M})"


class Presentacion(models.Model):
    """
    Ponencia individual programada dentro de una sesión (tabla "presentacion") (HU-36 a HU-40).

    Cada artículo con aval para presentación aparece como máximo una vez en
    la agenda de la conferencia. Las restricciones de base de datos impiden
    que dos presentaciones ocupen la misma sala en la misma fecha y franja.
    """

    class Estado(models.TextChoices):
        BORRADOR = "BORRADOR", "Borrador"
        PUBLICADA = "PUBLICADA", "Publicada"

    sesion = models.ForeignKey(
        Sesion,
        on_delete=models.CASCADE,
        related_name="presentaciones",
        verbose_name="sesión",
    )
    articulo = models.OneToOneField(
        "articulos.Articulo",
        on_delete=models.PROTECT,
        related_name="presentacion",
        verbose_name="artículo",
    )
    sala = models.ForeignKey(
        Sala,
        on_delete=models.PROTECT,
        related_name="presentaciones",
        verbose_name="sala",
    )
    fecha = models.DateField("fecha")
    hora_inicio = models.TimeField("hora de inicio")
    hora_fin = models.TimeField("hora de fin")
    orden = models.PositiveSmallIntegerField("orden en la sesión", default=1)
    estado = models.CharField(
        "estado",
        max_length=20,
        choices=Estado.choices,
        default=Estado.BORRADOR,
    )

    class Meta:
        db_table = "presentacion"
        verbose_name = "presentación"
        verbose_name_plural = "presentaciones"
        ordering = ["fecha", "hora_inicio", "orden"]
        constraints = [
            models.UniqueConstraint(
                fields=["sala", "fecha", "hora_inicio"],
                name="uk_presentacion_sala_fecha_hora",
            ),
            models.CheckConstraint(
                condition=Q(hora_inicio__lt=models.F("hora_fin")),
                name="ck_presentacion_inicio_antes_fin",
            ),
            models.CheckConstraint(
                condition=Q(orden__gte=1),
                name="ck_presentacion_orden_positivo",
            ),
        ]

    def __str__(self):
        return f"Ponencia #{self.articulo_id} · {self.fecha} {self.hora_inicio:%H:%M} ({self.sala.nombre})"