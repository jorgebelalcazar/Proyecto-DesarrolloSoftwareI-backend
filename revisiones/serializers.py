"""
Serializadores del proceso de revisión y arbitraje.

Solo validan la FORMA de los datos que llegan. Las reglas que necesitan
consultar la base de datos (rol, conflicto de interés, evaluaciones ya
entregadas) están en asignacion.py, dentro de la transacción.
"""

from rest_framework import serializers
from django.utils import timezone
from articulos.almacenamiento import crear_url_firmada_pdf
from .models import Revision

from .reglas import JURADOS_POR_ARTICULO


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

class AsignacionRevisionSerializer(serializers.ModelSerializer):
    """
    Formatea cada asignación de revisión para la bandeja del jurado (HU-27.2).

    Incluye los metadatos del artículo, la fecha límite de revisión de la
    conferencia y la URL firmada temporal de la última versión PDF subida.
    """

    articulo_id = serializers.IntegerField(source="articulo.id", read_only=True)
    titulo = serializers.CharField(source="articulo.titulo", read_only=True)
    linea_tematica = serializers.SerializerMethodField()
    estado_revision = serializers.CharField(source="estado", read_only=True)
    estado_revision_display = serializers.CharField(source="get_estado_display", read_only=True)
    fecha_limite = serializers.DateTimeField(
        source="articulo.conferencia.limite_revision",
        read_only=True,
    )
    puede_evaluar = serializers.SerializerMethodField()
    version_pdf = serializers.SerializerMethodField()
    url_pdf = serializers.SerializerMethodField()

    class Meta:
        model = Revision
        fields = [
            "id",
            "articulo_id",
            "titulo",
            "linea_tematica",
            "estado_revision",
            "estado_revision_display",
            "fecha_asignacion",
            "fecha_limite",
            "puede_evaluar",
            "version_pdf",
            "url_pdf",
        ]

    def _obtener_ultima_version(self, obj):
        """
        Obtiene la versión más reciente del PDF usando la relación precargada.

        Como VersionArticulo está ordenada por "numero" ascendente (1, 2, 3...),
        el último elemento de la lista en memoria es la versión vigente sin
        ejecutar consultas SQL adicionales.
        """
        versiones = list(obj.articulo.versiones.all())
        if not versiones:
            return None
        return versiones[-1]

    def get_linea_tematica(self, obj):
        """Devuelve el identificador y nombre de la línea temática del artículo."""
        linea = obj.articulo.linea_tematica
        return {
            "id": linea.id,
            "nombre": linea.nombre,
        }

    def get_puede_evaluar(self, obj):
        """Indica si la revisión está pendiente y dentro de la fecha límite."""
        limite = obj.articulo.conferencia.limite_revision
        return obj.estado == Revision.Estado.PENDIENTE and timezone.now() <= limite

    def get_version_pdf(self, obj):
        """Devuelve el número de la última versión PDF del artículo, o None."""
        ultima = self._obtener_ultima_version(obj)
        return ultima.numero if ultima else None

    def get_url_pdf(self, obj):
        """
        Genera la URL firmada temporal de Supabase Storage para la última versión PDF.
        """
        ultima = self._obtener_ultima_version(obj)
        if not ultima:
            return None
        return crear_url_firmada_pdf(ultima.ruta_pdf)