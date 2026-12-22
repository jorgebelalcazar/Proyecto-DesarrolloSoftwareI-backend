"""
Serializadores del proceso de revisión y arbitraje.

  - AsignacionManualSerializer (HU-26): valida la FORMA de la terna enviada.
    Las reglas que consultan la base de datos (rol, conflicto de interés,
    evaluaciones entregadas) están en asignacion.py, dentro de la transacción.
  - RevisionBandejaSerializer (HU-27): una fila de la bandeja del jurado.
  - RevisionDetalleSerializer (HU-27 y HU-28): la revisión abierta, con el
    resumen del artículo y la rúbrica que el jurado debe calificar.
  - RegistrarAvalSerializer (HU-31 y HU-33): la decisión y los comentarios
    de un aval. Las reglas del estado y la mayoría están en aval.py.

Los serializadores de la bandeja NO se conectan con Supabase: los enlaces
firmados llegan ya calculados en el contexto ("urls"), todos en una sola
llamada (HU-24.1b).
"""

from django.utils import timezone
from rest_framework import serializers

from articulos.almacenamiento import VIGENCIA_URL_FIRMADA_SEGUNDOS

from .models import Aval, Revision
from .reglas import JURADOS_POR_ARTICULO


def ultima_version(articulo):
    """
    Versión más reciente del PDF del artículo, la que el jurado evalúa, o None.

    Usa las versiones ya precargadas con prefetch_related("articulo__versiones"):
    como VersionArticulo se ordena por número (1, 2, 3...), la última de la
    lista es la vigente, sin consultas adicionales.
    """
    versiones = list(articulo.versiones.all())
    return versiones[-1] if versiones else None


# ===========================================================================
# HU-26: ASIGNACIÓN MANUAL
# ===========================================================================
class AsignacionManualSerializer(serializers.Serializer):
    """
    Jurados que el Comité elige para un artículo (HU-26).

    Entrada (JSON): {"evaluadores": [4, 9, 12]}, exactamente 3 ids distintos.
    Los errores quedan en el campo "evaluadores":
        {"evaluadores": ["Debe enviar exactamente 3 jurados."]}
    """

    evaluadores = serializers.ListField(
        child=serializers.IntegerField(min_value=1),
        error_messages={"not_a_list": "Debe enviar una lista con los ids de los jurados."},
    )

    def validate_evaluadores(self, ids):
        if len(ids) != JURADOS_POR_ARTICULO:
            raise serializers.ValidationError(
                f"Debe enviar exactamente {JURADOS_POR_ARTICULO} jurados."
            )
        if len(set(ids)) != len(ids):
            raise serializers.ValidationError("Los jurados deben ser personas distintas.")
        return ids


# ===========================================================================
# HU-27: BANDEJA DEL JURADO
# ===========================================================================
class RevisionBandejaSerializer(serializers.ModelSerializer):
    """
    Una asignación en la bandeja del jurado (HU-27.1b, criterio 2).

    Formato:
      {"id": 12, "articulo_id": 7, "titulo": "...",
       "linea_tematica": {"id": 1, "nombre": "Sistemas Inteligentes"},
       "estado_revision": "PENDIENTE", "estado_revision_display": "Pendiente",
       "decision": "", "fecha_asignacion": "...", "fecha_entrega": null,
       "fecha_limite": "...", "puede_evaluar": true,
       "version_pdf": 2, "url_pdf": "https://...?token=...", "vence_en_segundos": 900}

    No incluye al autor ni a los coautores: el jurado evalúa el trabajo, no
    a quién lo firma.
    """

    articulo_id = serializers.IntegerField(source="articulo.id", read_only=True)
    titulo = serializers.CharField(source="articulo.titulo", read_only=True)
    linea_tematica = serializers.SerializerMethodField()
    estado_revision = serializers.CharField(source="estado", read_only=True)
    estado_revision_display = serializers.CharField(source="get_estado_display", read_only=True)
    fecha_limite = serializers.DateTimeField(
        source="articulo.conferencia.limite_revision", read_only=True
    )
    puede_evaluar = serializers.SerializerMethodField()
    version_pdf = serializers.SerializerMethodField()
    url_pdf = serializers.SerializerMethodField()
    vence_en_segundos = serializers.SerializerMethodField()

    class Meta:
        model = Revision
        fields = [
            "id", "articulo_id", "titulo", "linea_tematica",
            "estado_revision", "estado_revision_display", "decision",
            "fecha_asignacion", "fecha_entrega", "fecha_limite", "puede_evaluar",
            "version_pdf", "url_pdf", "vence_en_segundos",
        ]
        read_only_fields = fields

    def get_linea_tematica(self, revision) -> dict:
        linea = revision.articulo.linea_tematica
        return {"id": linea.id, "nombre": linea.nombre}

    def get_puede_evaluar(self, revision) -> bool:
        """True si la revisión sigue pendiente y no ha vencido el plazo de revisión."""
        limite = revision.articulo.conferencia.limite_revision
        return revision.estado == Revision.Estado.PENDIENTE and timezone.now() <= limite

    def get_version_pdf(self, revision) -> int | None:
        version = ultima_version(revision.articulo)
        return version.numero if version else None

    def get_url_pdf(self, revision) -> str | None:
        """Enlace firmado de la versión vigente, o None si no hay PDF o Supabase falló."""
        version = ultima_version(revision.articulo)
        if version is None:
            return None
        return self.context.get("urls", {}).get(version.ruta_pdf)

    def get_vence_en_segundos(self, revision) -> int | None:
        return VIGENCIA_URL_FIRMADA_SEGUNDOS if self.get_url_pdf(revision) else None


class RevisionDetalleSerializer(RevisionBandejaSerializer):
    """
    Una revisión abierta por el jurado (HU-27 y formulario de la HU-28).

    Agrega a la fila de la bandeja:
      - resumen y palabras_clave del artículo;
      - rubrica: los criterios de la conferencia que el jurado debe calificar,
        en su orden (HU-22.2);
      - comentarios y calificaciones: lo que el jurado ya entregó (vacíos
        mientras la revisión está PENDIENTE).
    """

    resumen = serializers.CharField(source="articulo.resumen", read_only=True)
    palabras_clave = serializers.CharField(source="articulo.palabras_clave", read_only=True)
    rubrica = serializers.SerializerMethodField()
    calificaciones = serializers.SerializerMethodField()

    class Meta(RevisionBandejaSerializer.Meta):
        fields = RevisionBandejaSerializer.Meta.fields + [
            "resumen", "palabras_clave", "rubrica", "comentarios", "calificaciones",
        ]
        read_only_fields = fields

    def get_rubrica(self, revision) -> list[dict]:
        return [
            {
                "id": criterio.id,
                "nombre": criterio.nombre,
                "descripcion": criterio.descripcion,
                "puntaje_maximo": criterio.puntaje_maximo,
            }
            for criterio in revision.articulo.conferencia.criterios.all()
        ]

    def get_calificaciones(self, revision) -> list[dict]:
        return [
            {"criterio": c.criterio_id, "puntaje": c.puntaje}
            for c in revision.calificaciones.all()
        ]


# ===========================================================================
# HU-28: REGISTRO DE LA EVALUACIÓN
# ===========================================================================
class CalificacionItemSerializer(serializers.Serializer):
    """
    Puntaje de un criterio de la rúbrica (HU-28.1b).

    Aquí solo se valida que sean enteros y que el puntaje no sea negativo.
    El máximo depende del criterio y lo revisa evaluacion.validar_rubrica().
    """

    criterio = serializers.IntegerField(min_value=1)
    puntaje = serializers.IntegerField(min_value=0)


class RegistrarEvaluacionSerializer(serializers.Serializer):
    """
    Forma de la evaluación que envía el jurado (HU-28.1b).

    Las reglas que necesitan la base de datos (rúbrica completa, máximo de
    cada criterio, plazo y estado) están en evaluacion.py.

    Entrada (JSON):
    {
        "calificaciones": [{"criterio": 1, "puntaje": 18}, ...],
        "comentarios": "Retroalimentación detallada para el autor.",
        "decision": "ACEPTADO"
    }
    """

    calificaciones = serializers.ListField(
        child=CalificacionItemSerializer(),
        allow_empty=False,
        error_messages={
            "not_a_list": "Debe enviar una lista con las calificaciones de la rúbrica.",
            "empty": "Debe calificar todos los criterios de la rúbrica.",
        },
    )
    comentarios = serializers.CharField(
        allow_blank=False,
        trim_whitespace=True,
        error_messages={
            "blank": "Los comentarios de retroalimentación son obligatorios.",
            "required": "Los comentarios de retroalimentación son obligatorios.",
        },
    )
    decision = serializers.ChoiceField(
        choices=Revision.Decision.choices,
        error_messages={
            "invalid_choice": "La decisión debe ser ACEPTADO o RECHAZADO.",
        },
    )

    def validate_calificaciones(self, items):
        ids = [item["criterio"] for item in items]
        if len(set(ids)) != len(ids):
            raise serializers.ValidationError(
                "No puede enviar criterios repetidos en la evaluación."
            )
        return items


# ===========================================================================
# HU-31 y HU-33: AVALES
# ===========================================================================
class RegistrarAvalSerializer(serializers.Serializer):
    """
    Aval que registra el jurado en una fase (HU-31.2b y HU-33.2b).

    Entrada (JSON):
      {"decision": "OTORGADO", "comentarios": "Atendió todas las observaciones."}

    Los comentarios son obligatorios en las dos decisiones: el autor y el
    Comité necesitan saber por qué se otorgó o se negó el aval.
    """

    decision = serializers.ChoiceField(
        choices=Aval.Decision.choices,
        error_messages={"invalid_choice": "La decisión debe ser OTORGADO o DENEGADO."},
    )
    comentarios = serializers.CharField(
        trim_whitespace=True,
        error_messages={
            "blank": "Los comentarios del aval son obligatorios.",
            "required": "Los comentarios del aval son obligatorios.",
        },
    )