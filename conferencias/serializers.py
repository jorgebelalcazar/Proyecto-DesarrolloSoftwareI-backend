"""
Serializadores de la conferencia (HU-13 y HU-35) y de su rúbrica (HU-22.2).

  - ConferenciaSerializer traduce la tabla "conferencia" a JSON y valida que
    los plazos de las etapas vayan en orden cronológico estricto y que la
    jornada diaria de la agenda sea coherente (HU-35).
  - CriterioEvaluacionSerializer y RubricaSerializer validan la rúbrica de
    evaluación de una edición.

Zona horaria: las fechas con hora se responden en la hora de Colombia, por
ejemplo "2026-03-15T23:59:00-05:00" (TIME_ZONE = "America/Bogota" en
settings.py). Si el front-end envía una fecha con hora sin zona horaria,
Django la interpreta también como hora de Colombia.
"""

from datetime import date

from django.db import transaction
from django.utils import timezone
from rest_framework import serializers

from .jornada import (
    DURACION_MAXIMA_MIN,
    DURACION_MINIMA_MIN,
    dias_de_la_agenda,
    franjas_de_la_jornada,
    franjas_del_bloque,
)
from .models import Conferencia, CriterioEvaluacion

# Orden de los plazos: cada uno debe ser posterior al anterior.
# Cada tupla es (campo, campo anterior, mensaje si no es posterior).
ORDEN_DE_LOS_PLAZOS = [
    ("limite_revision", "limite_postulacion",
     "Debe ser posterior al límite de postulación."),
    ("limite_correccion", "limite_revision",
     "Debe ser posterior al límite de revisión."),
    ("limite_version_final", "limite_correccion",
     "Debe ser posterior al límite de corrección."),
]

# Orden de la jornada diaria (HU-35), con el mismo formato de ORDEN_DE_LOS_PLAZOS.
ORDEN_DE_LA_JORNADA = [
    ("inicio_almuerzo", "hora_inicio_jornada",
     "Debe ser posterior a la hora de inicio de la jornada."),
    ("fin_almuerzo", "inicio_almuerzo",
     "Debe ser posterior al inicio del almuerzo."),
    ("hora_fin_jornada", "fin_almuerzo",
     "Debe ser posterior al fin del almuerzo."),
]

CAMPOS_DE_LA_JORNADA = (
    "hora_inicio_jornada", "inicio_almuerzo", "fin_almuerzo",
    "hora_fin_jornada", "duracion_presentacion_min",
)


def hora_opcional():
    """Hora de la jornada: se recibe "08:00" (o "08:00:00") y se responde "08:00"."""
    return serializers.TimeField(
        format="%H:%M",
        required=False,
        error_messages={"invalid": "Hora inválida. Use el formato HH:MM, por ejemplo 08:00."},
    )


class ConferenciaSerializer(serializers.ModelSerializer):
    """
    Datos de una edición de la conferencia (HU-13 y HU-35).

    Entrada (JSON), todos obligatorios al crear (POST) o reemplazar (PUT):
      - nombre: por ejemplo "Nexo 2027".
      - fecha_inicio_evento y fecha_fin_evento: días, "2027-05-20".
      - limite_postulacion, limite_revision, limite_correccion y
        limite_version_final: fecha y hora, "2027-03-15T23:59:00-05:00".

    Jornada diaria de la agenda (HU-35), opcional; si no llega, queda la
    jornada por defecto (08:00-12:00 y 14:00-18:00, presentaciones de 20 min):
      - hora_inicio_jornada, inicio_almuerzo, fin_almuerzo y
        hora_fin_jornada: horas "HH:MM", en ese orden.
      - duracion_presentacion_min: minutos de cada presentación, de 5 a 240.

    Salida, además de lo anterior (solo lectura):
      - agenda_publicada: lo cambia la publicación de la agenda (HU-38).
      - dias_agenda: días del evento con agenda, de lunes a viernes.
      - franjas: las franjas de un día, [{"inicio": "08:00", "fin": "08:20"}, ...].

    Con PATCH se envían solo los campos que cambian, y el orden se valida
    junto con los valores que ya tiene la conferencia.
    """

    hora_inicio_jornada = hora_opcional()
    inicio_almuerzo = hora_opcional()
    fin_almuerzo = hora_opcional()
    hora_fin_jornada = hora_opcional()
    duracion_presentacion_min = serializers.IntegerField(
        required=False,
        min_value=DURACION_MINIMA_MIN,
        max_value=DURACION_MAXIMA_MIN,
        error_messages={
            "min_value": f"La duración debe ser de al menos {DURACION_MINIMA_MIN} minutos.",
            "max_value": f"La duración no puede superar {DURACION_MAXIMA_MIN} minutos.",
        },
    )
    dias_agenda = serializers.SerializerMethodField()
    franjas = serializers.SerializerMethodField()

    class Meta:
        model = Conferencia
        fields = [
            "id", "nombre", "fecha_inicio_evento", "fecha_fin_evento",
            "limite_postulacion", "limite_revision", "limite_correccion",
            "limite_version_final",
            "hora_inicio_jornada", "inicio_almuerzo", "fin_almuerzo",
            "hora_fin_jornada", "duracion_presentacion_min",
            "agenda_publicada", "dias_agenda", "franjas",
        ]
        read_only_fields = ["id", "agenda_publicada"]

    def get_dias_agenda(self, conferencia) -> list[date]:
        return dias_de_la_agenda(conferencia)

    def get_franjas(self, conferencia) -> list[dict]:
        return [
            {"inicio": inicio.strftime("%H:%M"), "fin": fin.strftime("%H:%M")}
            for inicio, fin in franjas_de_la_jornada(conferencia)
        ]

    def valor(self, datos, campo):
        """
        Valor que tendrá el campo después de guardar: el que llegó en la
        petición; si no llegó, el que ya tiene la conferencia (PATCH) o, al
        crearla, el valor por defecto del modelo (la jornada típica).
        """
        if campo in datos:
            return datos[campo]
        if self.instance is not None:
            return getattr(self.instance, campo)
        return Conferencia._meta.get_field(campo).get_default()
    def validate(self, datos):
        """
        Valida el orden cronológico estricto de las etapas (HU-13.2) y la
        jornada diaria de la agenda (HU-35).

        Cada error se reporta en el campo que quedó fuera de orden, para que
        el front-end lo muestre debajo del selector correspondiente.
        """
        errores = {}

        # Paso 1: cada plazo debe ser posterior al anterior.
        for campo, anterior, mensaje in ORDEN_DE_LOS_PLAZOS:
            if self.valor(datos, campo) <= self.valor(datos, anterior):
                errores[campo] = [mensaje]

        # Paso 2: la versión final se entrega antes del día en que empieza el evento.
        # localtime() pasa la fecha con hora a la hora de Colombia antes de
        # tomar el día; si no, una entrega a las 22:00 del 19 de mayo en
        # Colombia (03:00 del 20 en UTC) parecería del día 20.
        version_final = self.valor(datos, "limite_version_final")
        inicio_evento = self.valor(datos, "fecha_inicio_evento")
        if timezone.localtime(version_final).date() >= inicio_evento:
            errores.setdefault("fecha_inicio_evento", []).append(
                "El evento debe empezar después del límite de versión final."
            )

        # Paso 3: el evento no puede terminar antes de empezar.
        if self.valor(datos, "fecha_fin_evento") < inicio_evento:
            errores["fecha_fin_evento"] = [
                "Debe ser igual o posterior a la fecha de inicio del evento."
            ]

        # Paso 4: la jornada diaria de la agenda (HU-35).
        errores.update(self.errores_de_la_jornada(datos))

        if errores:
            raise serializers.ValidationError(errores)
        return datos

    def errores_de_la_jornada(self, datos):
        """
        Valida la jornada diaria de la agenda (HU-35, criterio 2).

        Reglas, cada error en el campo afectado:
          1. Con la agenda ya publicada (HU-38), la jornada no cambia: las
             presentaciones publicadas quedarían fuera de sus franjas.
          2. hora_inicio_jornada < inicio_almuerzo < fin_almuerzo < hora_fin_jornada.
          3. En la mañana y en la tarde cabe al menos una presentación.
        """
        # Regla 1: agenda publicada.
        if self.instance is not None and self.instance.agenda_publicada:
            return {
                campo: ["La agenda ya está publicada: la jornada no se puede modificar."]
                for campo in CAMPOS_DE_LA_JORNADA
                if campo in datos and datos[campo] != getattr(self.instance, campo)
            }

        # Regla 2: orden de las horas.
        errores = {}
        for campo, anterior, mensaje in ORDEN_DE_LA_JORNADA:
            if self.valor(datos, campo) <= self.valor(datos, anterior):
                errores[campo] = [mensaje]
        if errores:
            return errores

        # Regla 3: la duración cabe en la mañana y en la tarde.
        duracion = self.valor(datos, "duracion_presentacion_min")
        bloques = (
            ("mañana", "hora_inicio_jornada", "inicio_almuerzo"),
            ("tarde", "fin_almuerzo", "hora_fin_jornada"),
        )
        for nombre, desde, hasta in bloques:
            inicio, fin = self.valor(datos, desde), self.valor(datos, hasta)
            if not franjas_del_bloque(inicio, fin, duracion):
                errores["duracion_presentacion_min"] = [
                    f"Una presentación de {duracion} minutos no cabe en la {nombre} "
                    f"({inicio:%H:%M} a {fin:%H:%M})."
                ]
                break
        return errores

# ===========================================================================
# HU-22.2: RÚBRICA DE EVALUACIÓN
# ===========================================================================
class CriterioEvaluacionSerializer(serializers.ModelSerializer):
    """
    Un criterio de la rúbrica (HU-22.2).

    Entrada (JSON): {"nombre": "...", "descripcion": "...", "puntaje_maximo": 20}
      - nombre: obligatorio, máximo 100 caracteres.
      - descripcion: opcional; explica qué evalúa el criterio.
      - puntaje_maximo: número entero de 1 a 100.
    """

    puntaje_maximo = serializers.IntegerField(
        min_value=1,
        max_value=100,
        error_messages={
            "min_value": "El puntaje máximo debe ser al menos 1.",
            "max_value": "El puntaje máximo no puede superar 100.",
        },
    )

    class Meta:
        model = CriterioEvaluacion
        fields = ["id", "nombre", "descripcion", "puntaje_maximo"]
        read_only_fields = ["id"]
        extra_kwargs = {"descripcion": {"required": False}}


def validar_criterios(criterios):
    """
    Valida la rúbrica completa (HU-22.2).

    Reglas:
      - Tiene al menos un criterio.
      - Un nombre no se repite, sin importar mayúsculas. El error se marca
        en la fila repetida, igual que los coautores de la HU-15:
            {"criterios": [{}, {"nombre": ["Este criterio ya está..."]}]}
    """
    if not criterios:
        raise serializers.ValidationError("La rúbrica debe tener al menos un criterio.")

    errores = []
    nombres_vistos = set()
    for criterio in criterios:
        nombre = criterio["nombre"].lower()
        if nombre in nombres_vistos:
            errores.append({"nombre": ["Este criterio ya está en la rúbrica."]})
        else:
            errores.append({})
            nombres_vistos.add(nombre)

    if any(errores):
        raise serializers.ValidationError(errores)
    return criterios


class RubricaSerializer(serializers.Serializer):
    """
    Rúbrica completa de una edición, para reemplazarla (HU-22.2).

    Entrada (JSON): {"criterios": [{...}, {...}]}
    Se envía la lista COMPLETA en el orden en que se debe mostrar: así se
    agregan, editan, quitan y reordenan los criterios en una sola petición.
    """

    criterios = CriterioEvaluacionSerializer(many=True)

    def validate_criterios(self, criterios):
        return validar_criterios(criterios)

    def guardar(self, conferencia):
        """
        Reemplaza la rúbrica de la edición por la lista recibida.

        Usa una transacción: si algo falla, la edición conserva su rúbrica
        anterior completa, nunca queda a medias.
        """
        with transaction.atomic():
            conferencia.criterios.all().delete()
            CriterioEvaluacion.objects.bulk_create(
                CriterioEvaluacion(conferencia=conferencia, **criterio)
                for criterio in self.validated_data["criterios"]
            )