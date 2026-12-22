"""
Serializadores del dominio de artículos.

Contenido:
  - CoautorSerializer y validar_coautores: firmantes del artículo (HU-15).
  - CrearArticuloSerializer: postular un artículo, con sus coautores (HU-14 y HU-15).
  - CoautoresArticuloSerializer: reemplazar la lista de coautores (HU-15).
  - ArticuloResumenSerializer: una fila de los listados de artículos (HU-17).
  - ArticuloCatalogoSerializer: una fila del catálogo, con su autor (HU-18).
  - SubirVersionInicialSerializer y VersionArticuloSerializer: PDF inicial (HU-16).
  - HistorialVersionSerializer: historial de versiones del PDF (HU-24).
  - SubirVersionCorregidaSerializer: PDF de la versión corregida (HU-30).
  - SubirVersionFinalSerializer y VersionFinalSerializer: PDF final y copyright (HU-32).
  - ArticuloDetalleSerializer: ficha completa del artículo con su PDF (HU-19)
    y, con veredicto, la retroalimentación anónima de los jurados (HU-29).
  - EditarArticuloSerializer: modificar el artículo propio (HU-20).
  - DeshabilitarArticuloSerializer y DeshabilitacionSerializer: retiro por el comité (HU-21).
"""

import json
import logging

from django.db import transaction
from django.db.models import OuterRef, Subquery
from django.utils import timezone
from rest_framework import serializers

from conferencias.models import Conferencia
from core.models import LineaTematica
from core.serializers import LineaTematicaSerializer
from revisiones.models import Revision
from revisiones.reglas import JURADOS_POR_ARTICULO
from usuarios.models import Rol, Usuario
from usuarios.permisos import obtener_rol_activo

from .almacenamiento import VIGENCIA_URL_FIRMADA_SEGUNDOS, crear_url_firmada_pdf
from .excepciones import PostulacionCerrada
from .models import (
    Articulo,
    AutorArticulo,
    HistorialEstado,
    VersionArticulo,
    mensaje_plazo_vencido,
)
from .validadores_archivo import validar_pdf

logger = logging.getLogger(__name__)

# Límites de la HU-14 (criterio 3).
MAX_CARACTERES_TITULO = 200
MAX_PALABRAS_RESUMEN = 300


# ===========================================================================
# HU-15: COAUTORES O FIRMANTES
# ===========================================================================
class CoautorSerializer(serializers.ModelSerializer):
    """
    Un coautor o firmante del artículo (HU-15).

    Entrada (JSON): {"nombre_completo": "...", "afiliacion": "...", "correo": "..."}
      - Los tres son obligatorios y no pueden quedar en blanco (DRF quita
        los espacios de los extremos y responde 400 si queda vacío).
      - El correo debe tener formato válido (EmailField).

    "orden" es de solo lectura: lo asigna el servidor según la posición en
    la lista (ver validar_coautores).
    """

    class Meta:
        model = AutorArticulo
        fields = ["nombre_completo", "afiliacion", "correo", "orden"]
        read_only_fields = ["orden"]

    def validate_correo(self, valor):
        """Correo en minúsculas: "Ana@X.co" y "ana@x.co" son el mismo firmante."""
        return valor.lower()


def validar_coautores(coautores, correo_autor=""):
    """
    Valida la lista completa de coautores y les asigna su orden de firma.

    Reglas (HU-15, criterio 3):
      - Un correo no se repite en la lista.
      - El autor responsable no se agrega como coautor: ya firma el artículo
        como su autor. "correo_autor" es su correo.
      - El orden de firma es la posición en la lista: el primero es 1, el
        segundo 2... Para reordenar, el front-end envía la lista en el
        nuevo orden. Así nunca hay posiciones repetidas ni saltos.

    Cada error se marca en su fila, para que el front-end lo muestre junto
    a ese firmante:
        {"coautores": [{}, {}, {"correo": ["Este correo ya está..."]}]}

    Todos los correos se comparan en minúsculas: los de los coautores los
    pasa a minúsculas CoautorSerializer, y el del autor ya se guarda así al
    registrarse (HU-01). "Ana@X.co" y "ana@x.co" son el mismo.
    """
    # Paso 1: buscar correos repetidos o del autor; cada fila tiene su propio
    # diccionario de errores.
    errores = []
    correos_vistos = set()
    for coautor in coautores:
        if correo_autor and coautor["correo"] == correo_autor:
            errores.append({"correo": [
                "Este es el correo del autor responsable, que ya firma el artículo: "
                "no lo agregue como coautor."
            ]})
        elif coautor["correo"] in correos_vistos:
            errores.append({"correo": ["Este correo ya está en la lista de coautores."]})
        else:
            errores.append({})
            correos_vistos.add(coautor["correo"])

    if any(errores):
        raise serializers.ValidationError(errores)

    # Paso 2: el orden de firma es la posición en la lista, empezando en 1.
    for posicion, coautor in enumerate(coautores, start=1):
        coautor["orden"] = posicion

    return coautores


def guardar_coautores(articulo, coautores):
    """
    Reemplaza los coautores del artículo por la lista recibida (ya validada).

    Debe llamarse dentro de una transacción: si falla, el artículo conserva
    su lista anterior completa, nunca queda a medias.
    """
    articulo.coautores.all().delete()
    AutorArticulo.objects.bulk_create(
        AutorArticulo(articulo=articulo, **coautor) for coautor in coautores
    )


class CoautoresArticuloSerializer(serializers.Serializer):
    """
    Lista completa de coautores de un artículo, para reemplazarla (HU-15).

    Entrada (JSON): {"coautores": [{...}, {...}]}
    Una lista vacía quita todos los coautores (artículo de un solo autor).

    La vista pasa en el contexto "correo_autor": el correo del autor
    responsable, que no puede ir en la lista.
    """

    coautores = CoautorSerializer(many=True)

    def validate_coautores(self, coautores):
        return validar_coautores(coautores, self.context.get("correo_autor", ""))


# ===========================================================================
# HU-14: POSTULAR UN ARTÍCULO
# ===========================================================================
class CrearArticuloSerializer(serializers.ModelSerializer):
    """
    Datos para postular un artículo, con su PDF (HU-14 y HU-16).

    Entrada (multipart/form-data), todo en UNA sola petición:
      - titulo:         máximo 200 caracteres.
      - resumen:        máximo 300 palabras.
      - palabras_clave: separadas por comas, por ejemplo "IA, redes, salud".
      - linea_tematica: id de una de las 5 líneas oficiales
                        (ver GET /api/lineas-tematicas/).
      - archivo:        el PDF del manuscrito (obligatorio): .pdf,
                        application/pdf, firma %PDF y máximo 10 MB.
      - coautores:      opcional (HU-15); TEXTO con la lista en JSON, porque
                        un formulario multipart no admite listas anidadas:
                        '[{"nombre_completo": "...", "afiliacion": "...", "correo": "..."}]'

    Lo asigna el servidor, no el cliente: la conferencia (la edición vigente),
    el autor responsable (el usuario del token), el estado (POSTULADO) y la
    fecha de postulación. Si alguien los envía, se ignoran.

    Salida: el artículo creado, con la línea temática como {id, nombre},
    sus coautores con su orden de firma y "pdf": la versión 1 registrada.
    """

    linea_tematica = serializers.PrimaryKeyRelatedField(
        queryset=LineaTematica.objects.all(),
        error_messages={
            "required": "Debe seleccionar una línea temática.",
            "null": "Debe seleccionar una línea temática.",
            "does_not_exist": "La línea temática seleccionada no existe.",
            "incorrect_type": "El identificador de la línea temática debe ser numérico.",
        },
    )

    # Coautores en la misma petición: se guardan junto con el artículo, en
    # una sola transacción (serializador anidado, HU-15.2).
    coautores = CoautorSerializer(many=True, required=False)

    # El PDF llega con los datos (HU-16): o se crea todo, o nada. Lo sube y
    # lo registra la vista (ArticulosView.perform_create).
    archivo = serializers.FileField(
        write_only=True,
        error_messages={
            "required": "Debe adjuntar el PDF del artículo.",
            "empty": "El archivo está vacío.",
            "invalid": "El archivo debe tener extensión .pdf.",
        },
    )

    class Meta:
        model = Articulo
        fields = [
            "id", "titulo", "resumen", "palabras_clave", "linea_tematica",
            "coautores", "archivo", "conferencia", "autor_responsable", "estado",
            "fecha_postulacion",
        ]
        read_only_fields = [
            "id", "conferencia", "autor_responsable", "estado", "fecha_postulacion",
        ]
        # La columna admite 300 caracteres (modelo relacional), pero la HU-14
        # limita el título a 200: este límite es el que se valida en la API.
        extra_kwargs = {"titulo": {"max_length": MAX_CARACTERES_TITULO}}

    def to_internal_value(self, data):
        """
        En un formulario multipart, "coautores" llega como texto JSON: se
        convierte en lista antes de validar. Vacío equivale a sin coautores.
        """
        if hasattr(data, "getlist"):  # multipart: QueryDict con texto y archivos
            data = data.dict()
            texto = data.get("coautores")
            if isinstance(texto, str):
                try:
                    data["coautores"] = json.loads(texto) if texto.strip() else []
                except ValueError:
                    raise serializers.ValidationError({
                        "coautores": ["Los coautores deben enviarse como una lista en formato JSON."]
                    })
        return super().to_internal_value(data)

    def validate_archivo(self, archivo):
        """Extensión .pdf, MIME application/pdf, máximo 10 MB y firma %PDF (HU-16)."""
        return validar_pdf(archivo)

    def validate_titulo(self, valor):
        """Título sin espacios sobrantes; no puede quedar vacío."""
        limpio = valor.strip()
        if not limpio:
            raise serializers.ValidationError("El título del artículo es obligatorio.")
        return limpio

    def validate_resumen(self, valor):
        """Resumen obligatorio de máximo 300 palabras."""
        limpio = valor.strip()
        if not limpio:
            raise serializers.ValidationError("El resumen del artículo es obligatorio.")

        # split() separa por cualquier espacio, salto de línea o tabulación.
        cantidad = len(limpio.split())
        if cantidad > MAX_PALABRAS_RESUMEN:
            raise serializers.ValidationError(
                f"El resumen no puede superar las {MAX_PALABRAS_RESUMEN} palabras "
                f"(tiene {cantidad})."
            )
        return limpio

    def validate_palabras_clave(self, valor):
        """
        Al menos una palabra clave. Se normaliza el formato:
        " IA ,redes,, salud " -> "IA, redes, salud".
        """
        etiquetas = [etiqueta.strip() for etiqueta in valor.split(",") if etiqueta.strip()]
        if not etiquetas:
            raise serializers.ValidationError("Debe ingresar al menos una palabra clave.")
        return ", ".join(etiquetas)

    def validate_coautores(self, coautores):
        """Correos sin repetir, sin el del autor, y orden de firma por posición (HU-15)."""
        return validar_coautores(coautores, self.correo_del_autor())

    def correo_del_autor(self):
        """
        Correo del autor responsable, que no puede ir como coautor (HU-15).

        Al postular es el usuario del token; al editar (HU-20), el autor del
        artículo que se modifica.
        """
        if self.instance is not None:
            return self.instance.autor_responsable.correo
        request = self.context.get("request")
        return request.user.correo if request else ""

    def validate(self, datos):
        """
        Verifica que la postulación esté abierta (HU-14, criterio 1).

        La fecha límite es la de la edición vigente de la conferencia (HU-13).
        Si está abierta, deja esa edición en los datos para guardarla con el
        artículo.
        """
        conferencia = Conferencia.objects.vigente()

        # Caso 1: nadie ha configurado una edición que no haya terminado.
        if conferencia is None:
            raise PostulacionCerrada(
                "No hay una edición de la conferencia abierta para postulaciones."
            )

        # Caso 2: la edición existe, pero su plazo de postulación ya venció.
        if not conferencia.postulacion_abierta():
            raise PostulacionCerrada(mensaje_plazo_vencido(conferencia))

        datos["conferencia"] = conferencia
        return datos

    def create(self, datos):
        """
        Crea el artículo en estado POSTULADO, sus coautores y su primera fila
        en el historial.

        Usa una transacción: o se crea todo, o nada. Así nunca queda un
        artículo sin sus coautores ni sin la trazabilidad de su postulación.
        """
        # Los coautores no son una columna de "articulo": se guardan aparte.
        # El PDF lo sube y lo registra la vista, dentro de la misma transacción.
        coautores = datos.pop("coautores", [])
        datos.pop("archivo", None)

        # autor_responsable llega desde la vista: serializer.save(autor_responsable=...).
        with transaction.atomic():
            articulo = Articulo.objects.create(**datos)
            guardar_coautores(articulo, coautores)
            HistorialEstado.objects.create(
                articulo=articulo,
                usuario=articulo.autor_responsable,
                estado_anterior="",
                estado_nuevo=Articulo.Estado.POSTULADO,
                observacion="Postulación inicial del artículo.",
            )
        return articulo

    def to_representation(self, instance):
        """
        Devuelve la línea temática como {"id": 1, "nombre": "..."}, el mismo
        formato del directorio (HU-08) y de GET /api/lineas-tematicas/.
        """
        datos = super().to_representation(instance)
        datos["linea_tematica"] = LineaTematicaSerializer(instance.linea_tematica).data
        # Al postular, la respuesta trae también la versión 1 del PDF (HU-16).
        if "archivo" in self.fields:
            version = instance.versiones.last()
            datos["pdf"] = VersionArticuloSerializer(version).data if version else None
        return datos

# ===========================================================================
# HU-17: LISTADOS DE ARTÍCULOS
# ===========================================================================
class ArticuloResumenSerializer(serializers.ModelSerializer):
    """
    Datos resumidos de un artículo, para una fila de tabla (HU-17).

    Es lo que muestra la tabla "Mis artículos": título, línea temática,
    estado y fecha. No incluye el resumen completo ni los coautores, que se
    consultan en el detalle (HU-19): así la respuesta es liviana y rápida.

    Formato de salida:
      {
        "id": 7, "titulo": "...",
        "linea_tematica": {"id": 1, "nombre": "Sistemas Inteligentes"},
        "estado": "POSTULADO", "estado_nombre": "Postulado",
        "motivo_no_seleccionado": null,
        "conferencia": 1, "fecha_postulacion": "2027-02-10T15:30:00-05:00"
      }

    "motivo_no_seleccionado" (HU-34.2a): solo en un artículo NO_SELECCIONADO,
    la causa que guardó el historial, para el tooltip del badge ("venció el
    plazo de corrección..." o "2 de 3 jurados negaron el aval..."). En los
    demás estados es null.
    """

    # Línea temática con id y nombre, el formato de toda la API.
    linea_tematica = LineaTematicaSerializer(read_only=True)

    # Nombre del estado para mostrarlo; "estado" (el código) sirve para el color del badge.
    estado_nombre = serializers.CharField(source="get_estado_display", read_only=True)

    motivo_no_seleccionado = serializers.SerializerMethodField()

    class Meta:
        model = Articulo
        fields = [
            "id", "titulo", "linea_tematica", "estado", "estado_nombre",
            "motivo_no_seleccionado", "conferencia", "fecha_postulacion",
        ]
        read_only_fields = fields

    def get_motivo_no_seleccionado(self, articulo) -> str | None:
        """
        La observación del cambio a NO_SELECCIONADO (HU-34.2a), o None.

        Los listados ya la traen en la misma consulta (anotar_motivo_no_seleccionado);
        la ficha de un solo artículo la busca en el historial.
        """
        if articulo.estado != Articulo.Estado.NO_SELECCIONADO:
            return None
        if hasattr(articulo, "motivo_cierre"):
            return articulo.motivo_cierre
        fila = articulo.historial.filter(estado_nuevo=Articulo.Estado.NO_SELECCIONADO).last()
        return fila.observacion if fila else None


def anotar_motivo_no_seleccionado(queryset):
    """
    Agrega a cada artículo del listado la causa de su NO_SELECCIONADO (HU-34.2a).

    Subquery trae la observación de la última fila NO_SELECCIONADO del
    historial en la MISMA consulta del listado: no hace una consulta por fila
    (sin problema N+1). Queda en el atributo "motivo_cierre".
    """
    ultima = (
        HistorialEstado.objects.filter(
            articulo=OuterRef("pk"), estado_nuevo=Articulo.Estado.NO_SELECCIONADO
        )
        .order_by("-fecha", "-id")
        .values("observacion")[:1]
    )
    return queryset.annotate(motivo_cierre=Subquery(ultima))

class AutorResponsableSerializer(serializers.ModelSerializer):
    """
    Datos del autor responsable en el catálogo (HU-18).

    Solo lo ven el Comité y el Administrador, que ya ven los correos en el
    directorio de usuarios (HU-08). No incluye documento ni teléfono.
    """

    class Meta:
        model = Usuario
        fields = ["id", "nombres", "apellidos", "correo"]
        read_only_fields = fields


class ArticuloCatalogoSerializer(ArticuloResumenSerializer):
    """
    Una fila del catálogo de artículos para el Comité y el Administrador (HU-18).

    Hereda las columnas de "Mis artículos" (HU-17) y agrega el autor
    responsable, que en el catálogo sí hace falta porque hay artículos de
    todos los autores.
    """

    autor_responsable = AutorResponsableSerializer(read_only=True)

    class Meta(ArticuloResumenSerializer.Meta):
        fields = ArticuloResumenSerializer.Meta.fields + ["autor_responsable"]
        read_only_fields = fields

# ===========================================================================
# HU-16: PDF INICIAL DEL ARTÍCULO
# ===========================================================================
class SubirVersionInicialSerializer(serializers.Serializer):
    """
    Archivo PDF que envía el autor (HU-16.2 y HU-23).

    Entrada (multipart/form-data): un campo "archivo" con el PDF.
    Los errores quedan en ese campo, igual que en el resto de la API:
        {"archivo": ["El archivo debe tener extensión .pdf."]}
    """

    archivo = serializers.FileField(
        error_messages={
            "required": "Debe adjuntar el PDF del artículo.",
            "empty": "El archivo está vacío.",
            "invalid": "El archivo debe tener extensión .pdf.",
        },
    )

    def validate_archivo(self, archivo):
        """Extensión .pdf, MIME application/pdf, máximo 10 MB y firma %PDF (validadores_archivo.py)."""
        return validar_pdf(archivo)


class SubirVersionCorregidaSerializer(SubirVersionInicialSerializer):
    """
    PDF de la versión corregida (HU-30, criterio 2).

    Hereda las mismas validaciones del PDF inicial: .pdf, MIME
    application/pdf, máximo 10 MB y firma %PDF. Es una clase aparte para
    que la HU-30 pueda cambiar sus mensajes sin tocar la HU-16.
    """


class SubirVersionFinalSerializer(serializers.Serializer):
    """
    Los DOS PDF de la versión final (HU-32, criterios 1 y 2).

    Entrada (multipart/form-data):
      - pdf_final:     el artículo listo para la publicación oficial;
      - pdf_copyright: el formato diligenciado de cesión de derechos de autor.

    Los dos son obligatorios y cada uno pasa las mismas validaciones del PDF
    inicial: .pdf, MIME application/pdf, máximo 10 MB y firma %PDF. El error
    queda en el campo del archivo que falló:
        {"pdf_copyright": ["Debe adjuntar el formato de cesión de derechos (copyright)."]}
    """

    pdf_final = serializers.FileField(
        error_messages={
            "required": "Debe adjuntar el PDF final del artículo.",
            "empty": "El PDF final está vacío.",
            "invalid": "El PDF final debe tener extensión .pdf.",
        },
    )
    pdf_copyright = serializers.FileField(
        error_messages={
            "required": "Debe adjuntar el formato de cesión de derechos (copyright).",
            "empty": "El formato de copyright está vacío.",
            "invalid": "El formato de copyright debe tener extensión .pdf.",
        },
    )

    def validate_pdf_final(self, archivo):
        return validar_pdf(archivo)

    def validate_pdf_copyright(self, archivo):
        return validar_pdf(archivo)


class VersionArticuloSerializer(serializers.ModelSerializer):
    """
    Versión registrada del artículo, para la respuesta (HU-16 y HU-23).

    No incluye "ruta_pdf": el bucket es privado y la ruta no le sirve al
    front-end. Para ver el PDF, el detalle del artículo (HU-19) entrega un
    enlace firmado y temporal.
    """

    tipo_nombre = serializers.CharField(source="get_tipo_display", read_only=True)

    class Meta:
        model = VersionArticulo
        fields = [
            "id", "articulo", "tipo", "tipo_nombre", "numero",
            "nombre_archivo", "tamano_bytes", "fecha_subida",
        ]
        read_only_fields = fields


class HistorialVersionSerializer(VersionArticuloSerializer):
    """
    Una fila del historial de versiones del PDF (HU-24.1a).

    Agrega a los datos de la versión (HU-16 y HU-23):
      - vigente: True solo en la versión más reciente, la que evalúan los jurados;
      - url: enlace firmado y temporal para descargarla, o null si Supabase
        no respondió;
      - vence_en_segundos: cuánto dura el enlace.

    Los enlaces llegan ya firmados en el contexto ("urls"), todos en una sola
    llamada a Supabase: el serializador no se conecta con Supabase.
    """

    vigente = serializers.SerializerMethodField()
    url = serializers.SerializerMethodField()
    vence_en_segundos = serializers.SerializerMethodField()

    class Meta(VersionArticuloSerializer.Meta):
        fields = VersionArticuloSerializer.Meta.fields + ["vigente", "url", "vence_en_segundos"]
        read_only_fields = fields

    def get_vigente(self, version):
        return version.numero == self.context.get("numero_vigente")

    def get_url(self, version):
        return self.context.get("urls", {}).get(version.ruta_pdf)

    def get_vence_en_segundos(self, version) -> int | None:
        return VIGENCIA_URL_FIRMADA_SEGUNDOS if self.get_url(version) else None


class VersionFinalSerializer(VersionArticuloSerializer):
    """
    Versión FINAL registrada, para la respuesta de la HU-32.

    Agrega a los datos de la versión los del formato de copyright (nombre y
    tamaño). Igual que con el PDF, nunca sale la ruta del bucket.
    """

    class Meta(VersionArticuloSerializer.Meta):
        fields = VersionArticuloSerializer.Meta.fields + [
            "nombre_copyright", "tamano_copyright_bytes",
        ]
        read_only_fields = fields

# ===========================================================================
# HU-19: DETALLE DEL ARTÍCULO
# ===========================================================================
# Estados en que el artículo ya tiene veredicto (HU-29) y sus evaluaciones se
# pueden mostrar: el veredicto y todas las fases de aval que vienen después.
ESTADOS_CON_VEREDICTO = (
    Articulo.Estado.APROBADO,
    Articulo.Estado.RECHAZADO,
    Articulo.Estado.CON_AVAL_PRESENTACION,
    Articulo.Estado.CON_AVAL_PUBLICACION,
    Articulo.Estado.NO_SELECCIONADO,
)


class ArticuloDetalleSerializer(ArticuloCatalogoSerializer):
    """
    Ficha completa de un artículo (HU-19.1).

    Hereda la fila del catálogo (HU-18: título, línea temática, estado,
    conferencia, fecha y autor responsable) y agrega lo que solo se ve en
    el detalle (HU-19, criterio 1):
      - resumen y palabras_clave completos;
      - coautores: los firmantes en su orden de firma (HU-15);
      - pdf: la versión más reciente del PDF, con un enlace firmado y
        temporal para abrirlo (criterio 2), o null si aún no tiene PDF.
      - retroalimentacion: con veredicto, las 3 evaluaciones ANÓNIMAS
        (HU-29.1b); null mientras el artículo no tiene veredicto. Se sigue
        viendo en las fases de aval (HU-30 a HU-34): el autor las necesita
        para corregir.
      - habilitado, motivo_deshabilitacion y fecha_deshabilitacion (HU-21).
      - acciones: qué botones puede mostrar el front-end para QUIEN consulta,
        calculado con las mismas reglas que aplica el back al ejecutarlas.

    Formato de "acciones":
      {"puede_editar": false,
       "motivo_no_editable": "El plazo de postulación de ... venció el ...",
       "puede_subir_correccion": true,
       "motivo_sin_correccion": null,
       "puede_subir_version_final": false,
       "motivo_sin_version_final": "El artículo está APROBADO: ...",
       "puede_deshabilitar": false}
      - puede_editar: modificar metadatos (HU-20), coautores (HU-15) y subir
        una versión del PDF (HU-23). Solo el autor responsable, con el rol
        activo AUTOR, mientras el artículo esté habilitado y el plazo abierto.
      - motivo_no_editable: por qué no puede editar, o null si puede.
      - puede_subir_correccion: subir la versión corregida (HU-30). Solo el
        autor responsable, con el artículo APROBADO, el plazo de corrección
        abierto y sin avales de presentación.
      - motivo_sin_correccion: por qué no puede subirla, o null si puede.
      - puede_subir_version_final: subir el PDF final y el copyright (HU-32).
        Solo el autor responsable, con el artículo CON_AVAL_PRESENTACION, el
        plazo de versión final abierto y sin avales de publicación.
      - motivo_sin_version_final: por qué no puede subirla, o null si puede.
      - puede_deshabilitar: rol activo COMITE y el artículo aún habilitado (HU-21).

    Formato de "pdf" (la versión de la HU-16 más su enlace):
      {"id": 3, "articulo": 7, "tipo": "INICIAL", "tipo_nombre": "Inicial",
       "numero": 1, "fecha_subida": "...",
       "url": "https://...?token=...", "vence_en_segundos": 900}

    Formato de "retroalimentacion":
      {"veredicto": "APROBADO", "veredicto_nombre": "Aprobado", "aceptaciones": 2,
       "evaluaciones": [
         {"jurado": "Jurado 1", "decision": "ACEPTADO", "decision_nombre": "Aceptado",
          "comentarios": "...", "fecha_entrega": "...-05:00",
          "puntaje_total": 45, "puntaje_maximo_total": 50,
          "calificaciones": [{"criterio": "Originalidad", "puntaje": 18, "puntaje_maximo": 20}]},
         ...]}

    La ruta del bucket (ruta_pdf) nunca sale en la respuesta: solo el enlace
    firmado, que vence.
    """

    coautores = CoautorSerializer(many=True, read_only=True)
    pdf = serializers.SerializerMethodField()
    retroalimentacion = serializers.SerializerMethodField()
    acciones = serializers.SerializerMethodField()

    class Meta(ArticuloCatalogoSerializer.Meta):
        fields = ArticuloCatalogoSerializer.Meta.fields + [
            "resumen", "palabras_clave", "coautores", "pdf", "retroalimentacion",
            "habilitado", "motivo_deshabilitacion", "fecha_deshabilitacion", "acciones",
        ]
        read_only_fields = fields

    def get_acciones(self, articulo) -> dict:
        """
        Qué puede hacer con este artículo el usuario que lo consulta.

        Reutiliza las MISMAS reglas que validan las operaciones:
          - Articulo.motivo_no_editable() (deshabilitado o plazo vencido), la
            que revisan la HU-15, la HU-20 y la HU-23 antes de modificar;
          - Articulo.motivo_sin_correccion() (estado, plazo de corrección y
            avales), la que revisa la carga de la versión corregida (HU-30);
          - Articulo.motivo_sin_version_final(), la que revisa la carga de la
            versión final y el copyright (HU-32);
          - el rol activo (obtener_rol_activo, HU-04) y el autor responsable,
            como EsAutorResponsable y PuedeVerArticulo.
        Así el botón que muestra el front-end nunca contradice la respuesta
        que daría el back al presionarlo.
        """
        request = self.context.get("request")
        rol = obtener_rol_activo(request) if request else None
        es_su_autor = (
            rol == Rol.Nombre.AUTOR and articulo.autor_responsable_id == request.user.id
        )

        if es_su_autor:
            motivo = articulo.motivo_no_editable()
            motivo_correccion = articulo.motivo_sin_correccion()
            motivo_final = articulo.motivo_sin_version_final()
        else:
            motivo = "Solo el autor responsable puede modificar el artículo."
            motivo_correccion = "Solo el autor responsable puede subir la versión corregida."
            motivo_final = "Solo el autor responsable puede subir la versión final."

        return {
            "puede_editar": motivo is None,
            "motivo_no_editable": motivo,
            "puede_subir_correccion": motivo_correccion is None,
            "motivo_sin_correccion": motivo_correccion,
            "puede_subir_version_final": motivo_final is None,
            "motivo_sin_version_final": motivo_final,
            "puede_deshabilitar": (
                rol == Rol.Nombre.COMITE and articulo.estado != Articulo.Estado.DESHABILITADO
            ),
        }

    def get_retroalimentacion(self, articulo) -> dict | None:
        """
        Las evaluaciones de los jurados, anónimas, una vez hay veredicto (HU-29.1b).

          - null mientras el artículo no tiene veredicto (POSTULADO o
            EN_REVISION) o está DESHABILITADO: nadie ve evaluaciones a medias.
          - Se sigue mostrando en las fases de aval (CON_AVAL_PRESENTACION,
            CON_AVAL_PUBLICACION y NO_SELECCIONADO). Ahí el estado ya no es el
            veredicto, pero a esas fases solo se llega desde APROBADO: el
            veredicto es RECHAZADO solo si el estado es RECHAZADO.
          - Cada evaluación sale como "Jurado 1", "Jurado 2" y "Jurado 3", en
            el orden de asignación. Nunca sale QUIÉN evaluó: ni id, ni nombre,
            ni correo (revisión por pares ciega).

        Usa las revisiones y calificaciones precargadas por la vista
        (prefetch_related): no hace consultas adicionales.
        """
        if articulo.estado not in ESTADOS_CON_VEREDICTO:
            return None
        revisiones = [r for r in articulo.revisiones.all() if r.completada]
        if len(revisiones) < JURADOS_POR_ARTICULO:
            return None

        aceptaciones = sum(1 for r in revisiones if r.decision == Revision.Decision.ACEPTADO)
        veredicto = (
            Articulo.Estado.RECHAZADO if articulo.estado == Articulo.Estado.RECHAZADO
            else Articulo.Estado.APROBADO
        )
        return {
            "veredicto": veredicto,
            "veredicto_nombre": veredicto.label,
            "aceptaciones": aceptaciones,
            "evaluaciones": [
                self._evaluacion_anonima(numero, revision)
                for numero, revision in enumerate(revisiones, start=1)
            ],
        }

    @staticmethod
    def _evaluacion_anonima(numero, revision):
        """Una evaluación sin datos del jurado, con sus puntajes por criterio."""
        calificaciones = [
            {
                "criterio": c.criterio.nombre,
                "puntaje": c.puntaje,
                "puntaje_maximo": c.criterio.puntaje_maximo,
            }
            for c in revision.calificaciones.all()
        ]
        return {
            "jurado": f"Jurado {numero}",
            "decision": revision.decision,
            "decision_nombre": revision.get_decision_display(),
            "comentarios": revision.comentarios,
            "fecha_entrega": timezone.localtime(revision.fecha_entrega),
            "puntaje_total": sum(c["puntaje"] for c in calificaciones),
            "puntaje_maximo_total": sum(c["puntaje_maximo"] for c in calificaciones),
            "calificaciones": calificaciones,
        }

    def get_pdf(self, articulo) -> dict | None:
        """
        Datos de la versión más reciente del PDF y su enlace firmado.

        Si Supabase no responde, la ficha se entrega igual (el resto de los
        datos sí está disponible) con "url": null, y el error queda en el log.
        """
        # Las versiones se ordenan por número (Meta.ordering de VersionArticulo):
        # la última es la más reciente (inicial, corrección o final).
        version = articulo.versiones.last()
        if version is None:
            return None

        try:
            url = crear_url_firmada_pdf(version.ruta_pdf)
        except Exception:
            logger.exception("No se pudo firmar el PDF del artículo %s.", articulo.id)
            url = None

        # Los datos de la versión con el mismo formato de la HU-16, más el enlace.
        datos = VersionArticuloSerializer(version).data
        datos["url"] = url
        datos["vence_en_segundos"] = VIGENCIA_URL_FIRMADA_SEGUNDOS if url else None
        return datos


# ===========================================================================
# HU-20: MODIFICAR UN ARTÍCULO PROPIO
# ===========================================================================
class EditarArticuloSerializer(CrearArticuloSerializer):
    """
    Datos para modificar un artículo (HU-20.1).

    Hereda TODAS las validaciones de la postulación (HU-14 y HU-15): título
    de 200 caracteres, resumen de 300 palabras, palabras clave, línea
    temática y coautores sin correos repetidos. Así una edición nunca deja
    el artículo en un estado que la postulación no habría aceptado.

    Con PATCH se envían solo los campos que cambian; con PUT, todos.
    Si llega "coautores", la lista reemplaza a la anterior (como en la HU-15);
    si no llega, los coautores no cambian.

    El plazo y el estado DESHABILITADO los revisa la vista ANTES de validar
    (HU-20.2), con Articulo.motivo_no_editable().
    
    No recibe el PDF: la edición solo cambia datos. El PDF se reemplaza con
    POST /api/articulos/{id}/versiones/ (HU-23).
    """
    archivo = None  # quita el campo heredado de la postulación

    class Meta(CrearArticuloSerializer.Meta):
        fields = [campo for campo in CrearArticuloSerializer.Meta.fields if campo != "archivo"]

    def validate(self, datos):
        """
        No busca la edición vigente como la postulación: el artículo ya
        pertenece a su edición, y el plazo de ESA edición lo revisa la vista.
        """
        return datos

    def update(self, articulo, datos):
        """Guarda los metadatos y, si llegaron, los coautores, en una transacción."""
        coautores = datos.pop("coautores", None)

        with transaction.atomic():
            if datos:
                for campo, valor in datos.items():
                    setattr(articulo, campo, valor)
                articulo.save(update_fields=list(datos))

            if coautores is not None:
                guardar_coautores(articulo, coautores)
        return articulo


# ===========================================================================
# HU-21: DESHABILITAR UN ARTÍCULO (COMITÉ)
# ===========================================================================
# Longitud mínima del motivo (HU-21.2): evita motivos vacíos como "no" u "ok".
MIN_CARACTERES_MOTIVO = 10


class DeshabilitarArticuloSerializer(serializers.Serializer):
    """
    Motivo con el que el comité deshabilita un artículo (HU-21.1).

    Entrada (JSON): {"motivo": "El artículo no corresponde al alcance del evento."}
    El motivo es obligatorio, de 10 a 1000 caracteres, y queda guardado en
    el artículo y en el historial de estados.
    """

    motivo = serializers.CharField(
        min_length=MIN_CARACTERES_MOTIVO,
        max_length=1000,
        error_messages={
            "required": "Debe indicar el motivo de la deshabilitación.",
            "blank": "Debe indicar el motivo de la deshabilitación.",
            "min_length": f"El motivo debe tener al menos {MIN_CARACTERES_MOTIVO} caracteres.",
        },
    )


class DeshabilitacionSerializer(serializers.ModelSerializer):
    """Respuesta de la deshabilitación: el nuevo estado del artículo (HU-21)."""

    estado_nombre = serializers.CharField(source="get_estado_display", read_only=True)

    class Meta:
        model = Articulo
        fields = [
            "id", "estado", "estado_nombre", "habilitado",
            "motivo_deshabilitacion", "fecha_deshabilitacion",
        ]
        read_only_fields = fields