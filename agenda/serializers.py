"""
Serializadores de la agenda del evento.

  - SalaSerializer: datos de una sala y sus validaciones (HU-35).
"""

from django.core.validators import URLValidator
from django.db import IntegrityError, transaction
from rest_framework import serializers

from conferencias.models import Conferencia

from .excepciones import SinEdicionVigente
from .models import Sala
from core.models import LineaTematica

from .models import Presentacion, Sesion
from .services.edicion_agenda_service import actualizar_presentacion, actualizar_sesion

# Capacidad más alta que se acepta para una sala: evita errores de digitación
# como 50000 en lugar de 50.
CAPACIDAD_MAXIMA = 10000

NOMBRE_REPETIDO = "Ya existe una sala con este nombre en esta edición."


class SalaSerializer(serializers.ModelSerializer):
    """
    Una sala del evento (HU-35.1a).

    Entrada (JSON):
      - nombre:         obligatorio, máximo 100 caracteres; no se repite en
                        la misma edición, sin importar mayúsculas.
      - capacidad:      número entero de 1 a 10000.
      - enlace_virtual: opcional; enlace http o https de la reunión virtual.

    La edición la asigna el servidor, no el cliente: al crear, la edición
    vigente (HU-13); al editar, la sala sigue en la suya.

    Salida:
      {"id": 1, "conferencia": 3, "nombre": "Sala 1", "capacidad": 40,
       "enlace_virtual": "https://meet.google.com/abc-defg-hij"}
    """

    capacidad = serializers.IntegerField(
        min_value=1,
        max_value=CAPACIDAD_MAXIMA,
        error_messages={
            "min_value": "La capacidad debe ser de al menos 1 persona.",
            "max_value": f"La capacidad no puede superar {CAPACIDAD_MAXIMA} personas.",
        },
    )
    # Solo http y https: un enlace como "javascript:..." no llega al front-end.
    enlace_virtual = serializers.CharField(
        required=False,
        allow_blank=True,
        max_length=500,
        validators=[URLValidator(
            schemes=["http", "https"],
            message="Ingrese un enlace válido que empiece por http:// o https://.",
        )],
    )

    class Meta:
        model = Sala
        fields = ["id", "conferencia", "nombre", "capacidad", "enlace_virtual"]
        read_only_fields = ["id", "conferencia"]

    def validate_nombre(self, valor):
        """Nombre sin espacios sobrantes; no puede quedar vacío."""
        limpio = valor.strip()
        if not limpio:
            raise serializers.ValidationError("El nombre de la sala es obligatorio.")
        return limpio

    def validate(self, datos):
        """
        Asigna la edición y revisa que el nombre no se repita en ella.

        Al crear, la sala va a la edición vigente (400 si no hay ninguna);
        al editar, se queda en la suya.
        """
        if self.instance is None:
            conferencia = Conferencia.objects.vigente()
            if conferencia is None:
                raise SinEdicionVigente()
            datos["conferencia"] = conferencia
        else:
            conferencia = self.instance.conferencia

        nombre = datos.get("nombre")
        if nombre is not None:
            repetidas = Sala.objects.filter(conferencia=conferencia, nombre__iexact=nombre)
            if self.instance is not None:
                repetidas = repetidas.exclude(pk=self.instance.pk)
            if repetidas.exists():
                raise serializers.ValidationError({"nombre": [NOMBRE_REPETIDO]})
        return datos

    def save(self, **kwargs):
        """
        Guarda la sala. Si dos peticiones crean el mismo nombre al mismo
        tiempo, las dos pasan validate(), pero la base de datos rechaza la
        segunda (uk_sala_nombre): se responde 400, no 500.
        """
        try:
            with transaction.atomic():
                return super().save(**kwargs)
        except IntegrityError:
            raise serializers.ValidationError({"nombre": [NOMBRE_REPETIDO]})


class PresentacionResumenAgendaSerializer(serializers.ModelSerializer):
    """Resumen de una presentación dentro de la respuesta de su sesión."""

    articulo_titulo = serializers.CharField(source="articulo.titulo", read_only=True)

    class Meta:
        model = Presentacion
        fields = [
            "id", "articulo", "articulo_titulo", "sala",
            "fecha", "hora_inicio", "hora_fin", "orden", "estado",
        ]


class PresentacionEditarSerializer(serializers.ModelSerializer):
    """
    Reasignación manual de sala, día, horario, sesión u orden de una presentación (HU-37.1a).

    El artículo asociado y el estado no se modifican desde este endpoint.
    La detección de choques corre dentro de actualizar_presentacion().
    """

    articulo_titulo = serializers.CharField(source="articulo.titulo", read_only=True)
    sala_nombre = serializers.CharField(source="sala.nombre", read_only=True)
    sesion = serializers.PrimaryKeyRelatedField(queryset=Sesion.objects.all(), required=False)
    hora_fin = serializers.TimeField(required=False)
    orden = serializers.IntegerField(min_value=1, required=False)

    class Meta:
        model = Presentacion
        fields = [
            "id", "sesion", "articulo", "articulo_titulo",
            "sala", "sala_nombre", "fecha", "hora_inicio", "hora_fin",
            "orden", "estado",
        ]
        read_only_fields = ["id", "articulo", "articulo_titulo", "sala_nombre", "estado"]
        # Desactiva el validador UNIQUE automático de DRF para que todo choque
        # pase por el detector transaccional con un mensaje claro y uniforme.
        validators = []

    def update(self, instance, validated_data):
        return actualizar_presentacion(instance.pk, validated_data)


class SesionEditarSerializer(serializers.ModelSerializer):
    """
    Reasignación manual de sala, día, horario, línea temática o título de una sesión (HU-37.1a).

    Mover la sesión mueve y valida todas sus presentaciones en la misma transacción.
    """

    sala_nombre = serializers.CharField(source="sala.nombre", read_only=True)
    linea_tematica = serializers.PrimaryKeyRelatedField(
        queryset=LineaTematica.objects.all(), required=False
    )
    titulo = serializers.CharField(required=False, allow_blank=False, max_length=200)
    hora_fin = serializers.TimeField(required=False)
    presentaciones = PresentacionResumenAgendaSerializer(many=True, read_only=True)

    class Meta:
        model = Sesion
        fields = [
            "id", "conferencia", "linea_tematica", "sala", "sala_nombre",
            "titulo", "fecha", "hora_inicio", "hora_fin", "estado", "presentaciones",
        ]
        read_only_fields = ["id", "conferencia", "sala_nombre", "estado", "presentaciones"]
        validators = []

    def update(self, instance, validated_data):
        return actualizar_sesion(instance.pk, validated_data)