"""
Serializadores de la agenda del evento.

  - SalaSerializer: datos de una sala y sus validaciones (HU-35).
  - SesionPropuestaSerializer: sesiones del borrador generado (HU-36).
  - PresentacionEditarSerializer y SesionEditarSerializer: edición manual (HU-37).
  - PublicarAgendaSerializer: confirmación al publicar la agenda (HU-38).
  - AgendaSesionSerializer: sesiones de la agenda general (HU-39).
  - PresentacionFichaSerializer: ficha pública de una ponencia (HU-40).
"""

from django.core.validators import URLValidator
from django.db import IntegrityError, transaction
from rest_framework import serializers

from conferencias.models import Conferencia
from core.models import LineaTematica

from .excepciones import SinEdicionVigente
from .models import Presentacion, Sala, Sesion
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
    Reasignación manual de sala, día u horario de una presentación (HU-37.1a).

    Entrada (PUT con todo, o PATCH con lo que cambia):
      - sala:        id de una sala de la misma edición.
      - fecha:       día de lunes a viernes del evento, "2027-05-17".
      - hora_inicio: inicio de una franja de la jornada, "08:20".
      - hora_fin:    opcional; si no llega, se suma la duración configurada.

    De solo lectura: la sesión y el orden los decide el servidor, para que la
    ponencia siempre quede dentro de su sesión (ver sesion_destino); el
    artículo y el estado no se modifican desde aquí. La detección de choques
    corre dentro de actualizar_presentacion().
    """

    articulo_titulo = serializers.CharField(source="articulo.titulo", read_only=True)
    sala_nombre = serializers.CharField(source="sala.nombre", read_only=True)
    hora_fin = serializers.TimeField(required=False)

    class Meta:
        model = Presentacion
        fields = [
            "id", "sesion", "articulo", "articulo_titulo",
            "sala", "sala_nombre", "fecha", "hora_inicio", "hora_fin",
            "orden", "estado",
        ]
        read_only_fields = ["id", "sesion", "articulo", "articulo_titulo", "sala_nombre", "orden", "estado"]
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


# ---------------------------------------------------------------------------
# HU-36: respuesta de la propuesta generada
# ---------------------------------------------------------------------------
def hora_hh_mm():
    """Hora de solo lectura en formato "08:00"."""
    return serializers.TimeField(format="%H:%M", read_only=True)


class PresentacionPropuestaSerializer(serializers.ModelSerializer):
    """Una ponencia del borrador, con el título del artículo y el nombre de su autor."""

    presentacion_id = serializers.IntegerField(source="id", read_only=True)
    titulo = serializers.CharField(source="articulo.titulo", read_only=True)
    autor_nombre = serializers.SerializerMethodField()
    hora_inicio = hora_hh_mm()
    hora_fin = hora_hh_mm()

    class Meta:
        model = Presentacion
        fields = ["presentacion_id", "articulo_id", "titulo", "autor_nombre", "hora_inicio", "hora_fin", "orden"]

    def get_autor_nombre(self, presentacion):
        autor = presentacion.articulo.autor_responsable
        return f"{autor.nombres} {autor.apellidos}"


class SesionPropuestaSerializer(serializers.ModelSerializer):
    """
    Una sesión del borrador generado (HU-36), con sus ponencias en orden.

    Usa los nombres de campo que ya lee el panel del front-end
    (IntelligentAgendaPanel): sesion_id, sala_nombre, linea_tematica...
    """

    sesion_id = serializers.IntegerField(source="id", read_only=True)
    sala_nombre = serializers.CharField(source="sala.nombre", read_only=True)
    linea_tematica = serializers.CharField(source="linea_tematica.nombre", read_only=True)
    hora_inicio = hora_hh_mm()
    hora_fin = hora_hh_mm()
    presentaciones = PresentacionPropuestaSerializer(many=True, read_only=True)

    class Meta:
        model = Sesion
        fields = [
            "sesion_id", "titulo", "fecha", "sala_id", "sala_nombre",
            "linea_tematica_id", "linea_tematica", "hora_inicio", "hora_fin",
            "estado", "presentaciones",
        ]


# ---------------------------------------------------------------------------
# HU-38: publicar la agenda
# ---------------------------------------------------------------------------
class PublicarAgendaSerializer(serializers.Serializer):
    """
    Cuerpo de PATCH /api/agenda/publicar/ (HU-38).

      - confirmar_sin_horario: opcional (false por defecto). Se envía true
        para publicar aunque haya artículos con aval sin horario, después de
        que el comité vio la lista en el aviso.
    """

    confirmar_sin_horario = serializers.BooleanField(default=False)


# ---------------------------------------------------------------------------
# HU-39: agenda general
# ---------------------------------------------------------------------------
DIAS_SEMANA = ("Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo")


class AgendaPresentacionSerializer(serializers.ModelSerializer):
    """
    Una ponencia en la agenda general (HU-39).

    Solo datos públicos del programa: título y nombres de los autores en orden
    de firma. Nada de correos, evaluadores ni calificaciones. El detalle
    completo de la ponencia lo da la HU-40.
    """

    titulo = serializers.CharField(source="articulo.titulo", read_only=True)
    autores = serializers.SerializerMethodField()
    hora_inicio = hora_hh_mm()
    hora_fin = hora_hh_mm()

    class Meta:
        model = Presentacion
        fields = ["id", "articulo_id", "titulo", "autores", "hora_inicio", "hora_fin", "orden"]

    def get_autores(self, presentacion) -> list[str]:
        """Autor responsable primero y luego los coautores en su orden de firma."""
        articulo = presentacion.articulo
        responsable = articulo.autor_responsable
        nombres = [f"{responsable.nombres} {responsable.apellidos}"]
        coautores = sorted(articulo.coautores.all(), key=lambda coautor: coautor.orden)
        nombres.extend(coautor.nombre_completo for coautor in coautores)
        return nombres


class AgendaSesionSerializer(serializers.ModelSerializer):
    """
    Una sesión de la agenda general (HU-39): una tarjeta de la vista, con su
    sala, su línea temática y sus ponencias en orden.
    """

    dia_semana = serializers.SerializerMethodField()
    sala = serializers.SerializerMethodField()
    linea_tematica = serializers.SerializerMethodField()
    hora_inicio = hora_hh_mm()
    hora_fin = hora_hh_mm()
    presentaciones = AgendaPresentacionSerializer(many=True, read_only=True)

    class Meta:
        model = Sesion
        fields = [
            "id", "titulo", "fecha", "dia_semana", "sala", "linea_tematica",
            "hora_inicio", "hora_fin", "estado", "presentaciones",
        ]

    def get_dia_semana(self, sesion) -> str:
        return DIAS_SEMANA[sesion.fecha.weekday()]

    def get_sala(self, sesion) -> dict:
        return {"id": sesion.sala_id, "nombre": sesion.sala.nombre}

    def get_linea_tematica(self, sesion) -> dict:
        return {"id": sesion.linea_tematica_id, "nombre": sesion.linea_tematica.nombre}


# ---------------------------------------------------------------------------
# HU-40: ficha pública de una ponencia
# ---------------------------------------------------------------------------
class PresentacionFichaSerializer(serializers.ModelSerializer):
    """
    Ficha pública de una ponencia (HU-40, criterio 1).

    Muestra lo que necesita el asistente: título, resumen, palabras clave,
    autores con su afiliación, línea temática, día, horario, sala (con su
    enlace virtual, si lo tiene) y sesión.

    No expone nada del arbitraje: ni jurados, ni comentarios, ni
    calificaciones, ni correos, ni el PDF. Por eso los campos se listan uno a
    uno: un campo nuevo del modelo nunca aparece aquí por accidente.
    """

    titulo = serializers.CharField(source="articulo.titulo", read_only=True)
    resumen = serializers.CharField(source="articulo.resumen", read_only=True)
    palabras_clave = serializers.SerializerMethodField()
    linea_tematica = serializers.SerializerMethodField()
    autores = serializers.SerializerMethodField()
    dia_semana = serializers.SerializerMethodField()
    hora_inicio = hora_hh_mm()
    hora_fin = hora_hh_mm()
    sala = serializers.SerializerMethodField()
    sesion = serializers.SerializerMethodField()

    class Meta:
        model = Presentacion
        fields = [
            "id", "articulo_id", "titulo", "resumen", "palabras_clave", "linea_tematica",
            "autores", "fecha", "dia_semana", "hora_inicio", "hora_fin", "sala", "sesion", "estado",
        ]

    def get_palabras_clave(self, presentacion) -> list[str]:
        """"IA, redes" -> ["IA", "redes"], para mostrarlas como chips."""
        return [palabra.strip() for palabra in presentacion.articulo.palabras_clave.split(",") if palabra.strip()]

    def get_linea_tematica(self, presentacion) -> dict:
        linea = presentacion.articulo.linea_tematica
        return {"id": linea.id, "nombre": linea.nombre}

    def get_autores(self, presentacion) -> list[dict]:
        """Autor responsable primero y luego los coautores en su orden de firma, con su afiliación."""
        articulo = presentacion.articulo
        responsable = articulo.autor_responsable
        autores = [{
            "nombre": f"{responsable.nombres} {responsable.apellidos}",
            "afiliacion": responsable.afiliacion,
        }]
        for coautor in sorted(articulo.coautores.all(), key=lambda c: c.orden):
            autores.append({"nombre": coautor.nombre_completo, "afiliacion": coautor.afiliacion})
        return autores

    def get_dia_semana(self, presentacion) -> str:
        return DIAS_SEMANA[presentacion.fecha.weekday()]

    def get_sala(self, presentacion) -> dict:
        sala = presentacion.sala
        return {"id": sala.id, "nombre": sala.nombre, "enlace_virtual": sala.enlace_virtual}

    def get_sesion(self, presentacion) -> dict:
        return {"id": presentacion.sesion_id, "titulo": presentacion.sesion.titulo}