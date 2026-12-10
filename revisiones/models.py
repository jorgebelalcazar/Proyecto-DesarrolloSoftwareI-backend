"""
Modelos del proceso de revisión y arbitraje (Épica 3, Sprint 3).

Este archivo define las tablas que comparten las HU-24 a HU-34:
  - revision:     un jurado (miembro del Comité) asignado a un artículo,
                  con su decisión y sus comentarios (HU-25, HU-26, HU-28).
  - calificacion: el puntaje que ese jurado da en cada criterio de la
                  rúbrica de la conferencia (HU-28).
  - aval:         la decisión de cada jurado sobre la versión corregida
                  (aval de presentación, HU-31) y sobre la versión final con
                  su copyright (aval de publicación, HU-33).

Reglas que viven en la base de datos (Meta.constraints):
  - un jurado no se asigna dos veces al mismo artículo;
  - una revisión PENDIENTE no tiene decisión ni fecha de entrega, y una
    COMPLETADA tiene las dos;
  - un criterio se califica una sola vez en cada revisión;
  - un jurado da un solo aval de cada tipo por artículo.

Reglas que NO caben en una restricción de la base de datos, porque cruzan
varias filas o tablas, y que validan los servicios de cada historia:
  - un artículo tiene exactamente 3 jurados (HU-25 y HU-26);
  - el jurado tiene el rol Comité y no es autor ni coautor del artículo
    (HU-25 y HU-26);
  - el puntaje no supera el puntaje máximo del criterio (HU-28).
"""

from django.conf import settings
from django.db import models
from django.db.models import Q

from articulos.models import Articulo
from conferencias.models import CriterioEvaluacion


# ---------------------------------------------------------------------------
# REVISIÓN (asignación de un jurado a un artículo)
# ---------------------------------------------------------------------------
class Revision(models.Model):
    """
    Asignación de un jurado a un artículo y su evaluación (tabla "revision").

    Nace PENDIENTE cuando el Comité asigna al jurado (HU-25 automática o
    HU-26 manual). Pasa a COMPLETADA cuando el jurado registra su evaluación
    (HU-28): en ese momento quedan la decisión, los comentarios y la fecha
    de entrega. Con 3 revisiones completadas se calcula el veredicto (HU-29).
    """

    class Estado(models.TextChoices):
        PENDIENTE = "PENDIENTE", "Pendiente"
        COMPLETADA = "COMPLETADA", "Completada"

    class Decision(models.TextChoices):
        # Es el voto del jurado. El estado del ARTÍCULO se llama APROBADO;
        # la HU-29 traduce: mayoría de ACEPTADO -> artículo APROBADO.
        ACEPTADO = "ACEPTADO", "Aceptado"
        RECHAZADO = "RECHAZADO", "Rechazado"

    # --- Relaciones ---------------------------------------------------------
    # on_delete=PROTECT: un artículo o un jurado con revisiones no se puede
    # borrar; las evaluaciones son parte del registro científico del evento.
    articulo = models.ForeignKey(
        Articulo,
        on_delete=models.PROTECT,
        related_name="revisiones",
        verbose_name="artículo",
    )
    revisor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="revisiones",
        verbose_name="jurado",
    )

    # Miembro del Comité que hizo la asignación (automática o manual).
    # Deja constancia de quién asignó a cada jurado (HU-26, criterio 3).
    # SET_NULL: si algún día se borra ese usuario, la revisión se conserva.
    asignado_por = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="revisiones_asignadas",
        verbose_name="asignado por",
    )

    # --- Estado y evaluación ------------------------------------------------
    estado = models.CharField(
        "estado", max_length=20, choices=Estado.choices, default=Estado.PENDIENTE
    )

    # Vacía mientras la revisión está PENDIENTE (regla en Meta.constraints).
    decision = models.CharField(
        "decisión", max_length=20, choices=Decision.choices, blank=True, default=""
    )

    # Retroalimentación del jurado para el autor (obligatoria en la HU-28).
    comentarios = models.TextField("comentarios", blank=True, default="")

    # --- Fechas -------------------------------------------------------------
    fecha_asignacion = models.DateTimeField("fecha de asignación", auto_now_add=True)
    fecha_entrega = models.DateTimeField("fecha de entrega", null=True, blank=True)

    class Meta:
        db_table = "revision"
        verbose_name = "revisión"
        verbose_name_plural = "revisiones"
        ordering = ["articulo", "id"]

        # Reglas también en la base de datos:
        #   - un jurado no se asigna dos veces al mismo artículo (HU-25, criterio 3);
        #   - PENDIENTE: sin decisión y sin fecha de entrega;
        #     COMPLETADA: con decisión válida y con fecha de entrega.
        constraints = [
            models.UniqueConstraint(
                fields=["articulo", "revisor"], name="uk_revision_articulo_revisor"
            ),
            models.CheckConstraint(
                condition=(
                    Q(estado="PENDIENTE", decision="", fecha_entrega__isnull=True)
                    | Q(
                        estado="COMPLETADA",
                        decision__in=["ACEPTADO", "RECHAZADO"],
                        fecha_entrega__isnull=False,
                    )
                ),
                name="ck_revision_estado_coherente",
            ),
        ]
        indexes = [
            # La bandeja del jurado (HU-27) y el balanceo de carga (HU-25)
            # consultan por jurado y estado.
            models.Index(fields=["revisor", "estado"], name="ix_revision_revisor_estado"),
        ]

    def __str__(self):
        return f"Artículo #{self.articulo_id} — jurado {self.revisor} ({self.get_estado_display()})"

    @property
    def completada(self):
        """Indica si el jurado ya entregó su evaluación."""
        return self.estado == self.Estado.COMPLETADA


# ---------------------------------------------------------------------------
# CALIFICACIÓN (puntaje de un criterio de la rúbrica)
# ---------------------------------------------------------------------------
class Calificacion(models.Model):
    """
    Puntaje que un jurado da a un criterio de la rúbrica (tabla "calificacion").

    Cada revisión completada tiene una calificación por cada criterio de la
    rúbrica de su conferencia (HU-22.2). La HU-28 valida que el puntaje no
    supere el puntaje máximo del criterio.
    """

    # on_delete=CASCADE: las calificaciones no existen sin su revisión.
    revision = models.ForeignKey(
        Revision,
        on_delete=models.CASCADE,
        related_name="calificaciones",
        verbose_name="revisión",
    )

    # on_delete=PROTECT: un criterio ya usado para calificar no se puede
    # borrar; cambiaría el resultado de evaluaciones ya entregadas.
    criterio = models.ForeignKey(
        CriterioEvaluacion,
        on_delete=models.PROTECT,
        related_name="calificaciones",
        verbose_name="criterio",
    )

    # Entero desde 0. PositiveSmallIntegerField ya impide negativos.
    puntaje = models.PositiveSmallIntegerField("puntaje")

    class Meta:
        db_table = "calificacion"
        verbose_name = "calificación"
        verbose_name_plural = "calificaciones"
        ordering = ["revision", "criterio"]

        # Un criterio se califica una sola vez en cada revisión.
        constraints = [
            models.UniqueConstraint(
                fields=["revision", "criterio"], name="uk_calificacion_revision_criterio"
            ),
        ]

    def __str__(self):
        return f"{self.criterio.nombre}: {self.puntaje}/{self.criterio.puntaje_maximo}"


# ===========================================================================
# AVALES DE PRESENTACIÓN Y PUBLICACIÓN (HU-31 y HU-33)
# ===========================================================================
class Aval(models.Model):
    """
    Decisión de un jurado en una fase de aval (tabla "aval").

    Después del veredicto (HU-29), los MISMOS 3 jurados que evaluaron el
    artículo deciden dos veces más:
      - PRESENTACION (HU-31): revisan la versión corregida (HU-30). Con 2 de
        3 avales otorgados, el artículo pasa a CON_AVAL_PRESENTACION.
      - PUBLICACION (HU-33): revisan la versión final y el copyright (HU-32).
        Con 2 de 3, pasa a CON_AVAL_PUBLICACION.
    En las dos fases, con 2 de 3 avales denegados pasa a NO_SELECCIONADO (HU-34).

    Se enlaza a la REVISIÓN, no directamente al usuario: así la base de datos
    garantiza que solo avala quien fue jurado de ese artículo, y del aval se
    llega al artículo y al jurado (revision.articulo y revision.revisor).
    """

    class Tipo(models.TextChoices):
        PRESENTACION = "PRESENTACION", "Aval para presentación"
        PUBLICACION = "PUBLICACION", "Aval para publicación"

    class Decision(models.TextChoices):
        OTORGADO = "OTORGADO", "Otorgado"
        DENEGADO = "DENEGADO", "Denegado"

    # PROTECT: un aval es parte de la trazabilidad del artículo; su revisión
    # no se puede borrar mientras exista.
    revision = models.ForeignKey(
        Revision,
        on_delete=models.PROTECT,
        related_name="avales",
        verbose_name="revisión",
    )
    tipo = models.CharField("tipo", max_length=20, choices=Tipo.choices)
    decision = models.CharField("decisión", max_length=10, choices=Decision.choices)
    comentarios = models.TextField("comentarios")
    fecha = models.DateTimeField("fecha del aval", auto_now_add=True)

    class Meta:
        db_table = "aval"
        verbose_name = "aval"
        verbose_name_plural = "avales"
        ordering = ["revision__articulo", "tipo", "fecha", "id"]

        # Reglas también en la base de datos:
        #   - un jurado da UN aval de cada tipo por artículo (HU-31, criterio 3);
        #   - los comentarios nunca quedan vacíos.
        constraints = [
            models.UniqueConstraint(fields=["revision", "tipo"], name="uk_aval_revision_tipo"),
            models.CheckConstraint(condition=~Q(comentarios=""), name="ck_aval_comentarios_no_vacios"),
        ]

    def __str__(self):
        return f"{self.get_tipo_display()} de la revisión #{self.revision_id}: {self.get_decision_display()}"