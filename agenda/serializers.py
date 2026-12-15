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