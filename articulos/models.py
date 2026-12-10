"""
Modelos del dominio de artículos.

Este archivo define las tablas del modelo relacional del Sprint 0 para la
postulación de artículos:
  - articulo:         artículo postulado por un autor responsable (HU-14).
  - historial_estado: trazabilidad de cada cambio de estado del artículo.
  - autor_articulo:   coautores o firmantes del artículo (HU-15).
  - version_articulo: archivos PDF del artículo (HU-16).

La versión FINAL (HU-32) guarda, además del PDF de publicación, el formato
de cesión de derechos de autor (ruta_copyright, nombre_copyright y
tamano_copyright_bytes).
"""

from django.conf import settings
from django.db import models, transaction
from django.db.models import Q
from django.utils import timezone


def mensaje_plazo_vencido(conferencia, etapa="postulación", limite=None):
    """
    Mensaje para cuando ya pasó uno de los límites de una edición.

    Por defecto habla del límite de postulación: lo usan la postulación
    (HU-14), los coautores (HU-15) y la edición del artículo (HU-20). La
    versión corregida (HU-30) lo usa con su propio límite:

        mensaje_plazo_vencido(conferencia, "corrección", conferencia.limite_correccion)

    La fecha se muestra en hora de Colombia:
        "El plazo de corrección de Nexo 2027 venció el 15/05/2027 a las 23:59."
    """
    limite = timezone.localtime(limite or conferencia.limite_postulacion)
    return (
        f"El plazo de {etapa} de {conferencia.nombre} venció el "
        f"{limite:%d/%m/%Y} a las {limite:%H:%M}."
    )

class ArticuloYaDeshabilitado(Exception):
    """El artículo ya estaba deshabilitado: la deshabilitación no se repite (HU-21)."""


# ---------------------------------------------------------------------------
# ARTÍCULO
# ---------------------------------------------------------------------------
class Articulo(models.Model):
    """
    Artículo científico postulado a una edición de la conferencia (tabla "articulo").

    Pertenece a una edición (conferencia), a una de las 5 líneas temáticas
    oficiales y a un autor responsable: el usuario que lo postula. Nace en
    estado POSTULADO (HU-14.1).
    """

    class Estado(models.TextChoices):
        """
        Ciclo de vida del artículo:

            POSTULADO -> EN_REVISION -> APROBADO -> CON_AVAL_PRESENTACION -> CON_AVAL_PUBLICACION
                                     -> RECHAZADO
            APROBADO o CON_AVAL_PRESENTACION -> NO_SELECCIONADO (2 de 3 jurados niegan el
                                                aval, o vence el plazo sin entrega: HU-34)
            Cualquier estado -> DESHABILITADO (retiro por el Comité, HU-21)

        Los códigos van en mayúsculas y sin espacios ni tildes, como los demás:
        son los que viajan en la API y se guardan en la base de datos.
        """

        POSTULADO = "POSTULADO", "Postulado"
        EN_REVISION = "EN_REVISION", "En revisión"
        APROBADO = "APROBADO", "Aprobado"
        CON_AVAL_PRESENTACION = "CON_AVAL_PRESENTACION", "Con aval para presentación"
        CON_AVAL_PUBLICACION = "CON_AVAL_PUBLICACION", "Con aval para publicación"
        RECHAZADO = "RECHAZADO", "Rechazado"
        NO_SELECCIONADO = "NO_SELECCIONADO", "No seleccionado"
        DESHABILITADO = "DESHABILITADO", "Deshabilitado"

    # --- Relaciones ---------------------------------------------------------
    # on_delete=PROTECT: no se puede borrar una edición, una línea temática ni
    # un usuario mientras tengan artículos. Los artículos son el registro
    # científico de la conferencia y no deben quedar huérfanos.
    conferencia = models.ForeignKey(
        "conferencias.Conferencia",
        on_delete=models.PROTECT,
        related_name="articulos",
        verbose_name="conferencia",
    )
    linea_tematica = models.ForeignKey(
        "core.LineaTematica",
        on_delete=models.PROTECT,
        related_name="articulos",
        verbose_name="línea temática",
    )
    # En la base de datos crea la columna "autor_responsable_id".
    autor_responsable = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="articulos_responsable",
        verbose_name="autor responsable",
    )

    # --- Metadatos (HU-14) ----------------------------------------------------
    # Las longitudes de las columnas siguen el modelo relacional. Los límites
    # del negocio (título de 200 caracteres y resumen de 300 palabras) los
    # valida el serializador, que es donde se responde el error al usuario.
    titulo = models.CharField("título", max_length=300)
    resumen = models.TextField("resumen")
    palabras_clave = models.CharField("palabras clave", max_length=300)

    # --- Estado ---------------------------------------------------------------
    estado = models.CharField(
        "estado", max_length=30, choices=Estado.choices, default=Estado.POSTULADO
    )

    # auto_now_add=True: Django pone la fecha automáticamente al crear el registro.
    fecha_postulacion = models.DateTimeField("fecha de postulación", auto_now_add=True)

    # --- Deshabilitación por el comité (HU-21) --------------------------------
    # Un artículo deshabilitado sale de la conferencia para siempre: no se
    # borra (el registro científico se conserva) y no se puede rehabilitar.
    habilitado = models.BooleanField("habilitado", default=True)
    motivo_deshabilitacion = models.TextField("motivo de la deshabilitación", blank=True)
    fecha_deshabilitacion = models.DateTimeField(
        "fecha de la deshabilitación", null=True, blank=True
    )

    class Meta:
        db_table = "articulo"
        verbose_name = "artículo"
        verbose_name_plural = "artículos"
        ordering = ["-fecha_postulacion"]

        # Regla en la base de datos (HU-21): las columnas de la deshabilitación
        # siempre van de acuerdo con el estado. O el artículo está habilitado
        # y no tiene motivo ni fecha, o está DESHABILITADO con motivo y fecha.
        # Así nunca queda un artículo "a medias".
        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(habilitado=True, motivo_deshabilitacion="", fecha_deshabilitacion=None)
                    & ~Q(estado="DESHABILITADO")
                ) | (
                    Q(habilitado=False, estado="DESHABILITADO", fecha_deshabilitacion__isnull=False)
                    & ~Q(motivo_deshabilitacion="")
                ),
                name="ck_articulo_deshabilitacion_coherente",
            ),
        ]

    def __str__(self):
        return f"{self.titulo} ({self.get_estado_display()})"

    def motivo_no_editable(self):
        """
        Indica por qué el autor ya no puede modificar el artículo, o None si sí puede.

        Un artículo se puede modificar (coautores en la HU-15, metadatos en la
        HU-20) mientras:
          - no esté DESHABILITADO por el comité (HU-21);
          - siga abierto el plazo de postulación de SU edición (HU-13).
        """
        if self.estado == self.Estado.DESHABILITADO:
            return "El artículo está deshabilitado y ya no se puede modificar."
        if not self.conferencia.postulacion_abierta():
            return mensaje_plazo_vencido(self.conferencia)
        return None

    def motivo_sin_correccion(self):
        """
        Indica por qué el autor no puede subir la versión corregida, o None si sí puede (HU-30).

        La versión corregida se recibe mientras:
          1. el artículo esté APROBADO (criterio 1): no POSTULADO, EN_REVISION,
             RECHAZADO, DESHABILITADO ni en una fase posterior;
          2. no haya pasado el límite de corrección de SU edición (el instante
             exacto del límite todavía cuenta);
          3. ningún jurado haya registrado aún su aval de presentación (HU-31):
             los 3 jurados deben avalar el MISMO archivo. Antes del primer aval
             el autor puede subir otra corrección y la más reciente es la que
             se revisa.

        La usan la carga (POST /version-corregida/) y las acciones de la ficha
        (HU-19): el botón del front-end y la respuesta del back siempre coinciden.
        """
        if self.estado != self.Estado.APROBADO:
            return (
                f"El artículo está {self.get_estado_display().upper()}: solo un artículo "
                f"APROBADO puede recibir la versión corregida."
            )
        conferencia = self.conferencia
        if timezone.now() > conferencia.limite_correccion:
            return mensaje_plazo_vencido(conferencia, "corrección", conferencia.limite_correccion)
        # "revisiones" y "avales" son las relaciones inversas de la app
        # revisiones: así no hace falta importarla aquí.
        if self.revisiones.filter(avales__isnull=False).exists():
            return (
                "Los jurados ya empezaron a dar su aval de presentación sobre la "
                "versión corregida: ya no se puede reemplazar."
            )
        return None

    def motivo_sin_version_final(self):
        """
        Indica por qué el autor no puede subir la versión final, o None si sí puede (HU-32).

        La versión final (PDF de publicación + copyright) se recibe mientras:
          1. el artículo esté CON_AVAL_PRESENTACION (criterio 1);
          2. no haya pasado el límite de versión final de SU edición (el
             instante exacto del límite todavía cuenta). Al vencer, la HU-34
             deja el artículo NO_SELECCIONADO;
          3. ningún jurado haya registrado aún su aval de PUBLICACIÓN (HU-33):
             los 3 jurados deben avalar los MISMOS documentos. Antes del primer
             aval el autor puede volver a subirlos y la versión más reciente
             es la que se revisa (igual que la versión corregida, HU-30).

        La usan la carga (POST /version-final/) y las acciones de la ficha (HU-19).
        """
        if self.estado != self.Estado.CON_AVAL_PRESENTACION:
            return (
                f"El artículo está {self.get_estado_display().upper()}: solo un artículo "
                f"CON AVAL PARA PRESENTACIÓN puede recibir la versión final."
            )
        conferencia = self.conferencia
        if timezone.now() > conferencia.limite_version_final:
            return mensaje_plazo_vencido(
                conferencia, "versión final", conferencia.limite_version_final
            )
        # En esta fase ya hay avales de PRESENTACIÓN (HU-31): solo cuentan los de
        # PUBLICACIÓN. Se usa el código del tipo para no importar la app revisiones.
        if self.revisiones.filter(avales__tipo="PUBLICACION").exists():
            return (
                "Los jurados ya empezaron a dar su aval de publicación sobre la "
                "versión final: ya no se puede reemplazar."
            )
        return None

    def deshabilitar(self, usuario, motivo):
        """
        Retira el artículo de la conferencia de forma permanente (HU-21).

        En una sola transacción:
          1. Pasa el artículo a DESHABILITADO, con habilitado=False, el motivo
             y la fecha. No hay DELETE: el registro se conserva (criterio 2).
          2. Guarda en el historial quién lo hizo, cuándo, desde qué estado
             y por qué (criterio 3).

        Es irreversible: no existe la operación contraria, y si el artículo
        ya estaba deshabilitado lanza ArticuloYaDeshabilitado.

        select_for_update() bloquea la fila mientras dura la transacción: si
        dos miembros del comité lo deshabilitan al mismo tiempo, el segundo
        espera, ve el estado ya cambiado y recibe el error, en lugar de dejar
        dos filas en el historial.
        """
        with transaction.atomic():
            actual = Articulo.objects.select_for_update().get(pk=self.pk)
            if actual.estado == self.Estado.DESHABILITADO:
                raise ArticuloYaDeshabilitado("El artículo ya está deshabilitado.")

            estado_anterior = actual.estado
            self.estado = self.Estado.DESHABILITADO
            self.habilitado = False
            self.motivo_deshabilitacion = motivo
            self.fecha_deshabilitacion = timezone.now()
            self.save(update_fields=[
                "estado", "habilitado", "motivo_deshabilitacion", "fecha_deshabilitacion",
            ])

            HistorialEstado.objects.create(
                articulo=self,
                usuario=usuario,
                estado_anterior=estado_anterior,
                estado_nuevo=self.Estado.DESHABILITADO,
                observacion=motivo,
            )

    def cambiar_estado(self, nuevo_estado, usuario, observacion=""):
        """
        Cambia el estado del artículo y deja la fila en el historial.

        La usan la asignación de jurados (HU-25 y HU-26: POSTULADO -> EN_REVISION),
        el veredicto (HU-29: EN_REVISION -> APROBADO o RECHAZADO), los avales
        (HU-31 y HU-33) y el cierre por plazo vencido (HU-34). Así, todo cambio
        de estado queda trazado de la misma forma.

        "usuario" es quien hizo el cambio, o None si lo hizo el sistema por
        su cuenta (el comando cerrar_plazos de la HU-34).

        Debe llamarse dentro de una transacción y con la fila del artículo
        bloqueada (select_for_update): el cambio y su fila en el historial se
        guardan juntos o no se guarda ninguno.
        """
        estado_anterior = self.estado
        self.estado = nuevo_estado
        self.save(update_fields=["estado"])

        HistorialEstado.objects.create(
            articulo=self,
            usuario=usuario,
            estado_anterior=estado_anterior,
            estado_nuevo=nuevo_estado,
            observacion=observacion,
        )

# ---------------------------------------------------------------------------
# HISTORIAL DE ESTADOS DEL ARTÍCULO
# ---------------------------------------------------------------------------
class HistorialEstado(models.Model):
    """
    Cambio de estado de un artículo (tabla "historial_estado").

    Cada vez que un artículo nace (HU-14.2) o cambia de estado (por ejemplo,
    al deshabilitarlo en la HU-21), se guarda una fila con el estado anterior,
    el nuevo, quién hizo el cambio, cuándo y por qué. Es la trazabilidad que
    pide el enunciado: nunca se edita ni se borra.

    "usuario" queda vacío (NULL) cuando el cambio lo hizo el sistema solo,
    sin que nadie lo pidiera: el cierre automático por plazo vencido (HU-34).
    """

    articulo = models.ForeignKey(
        Articulo,
        on_delete=models.CASCADE,
        related_name="historial",
        verbose_name="artículo",
    )
    usuario = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="cambios_estado_articulo",
        verbose_name="usuario",
    )

    # Vacío en la primera fila: un artículo recién postulado no tenía estado.
    estado_anterior = models.CharField(
        "estado anterior", max_length=30, choices=Articulo.Estado.choices, blank=True
    )
    estado_nuevo = models.CharField(
        "estado nuevo", max_length=30, choices=Articulo.Estado.choices
    )
    observacion = models.TextField("observación", blank=True)
    fecha = models.DateTimeField("fecha", auto_now_add=True)

    class Meta:
        db_table = "historial_estado"
        verbose_name = "cambio de estado"
        verbose_name_plural = "historial de estados"
        ordering = ["fecha", "id"]

    def __str__(self):
        origen = self.estado_anterior or "INICIO"
        return f"Artículo #{self.articulo_id}: {origen} -> {self.estado_nuevo}"

# ---------------------------------------------------------------------------
# COAUTORES O FIRMANTES DEL ARTÍCULO (HU-15)
# ---------------------------------------------------------------------------
class AutorArticulo(models.Model):
    """
    Coautor o firmante de un artículo (tabla "autor_articulo").

    Guarda el nombre, la afiliación y el correo de cada investigador que firma
    el artículo, SIN exigir que tenga cuenta en el sistema (HU-15, criterio 1):
    por eso no tiene llave foránea a "usuario".

    "orden" es la posición de la firma (1, 2, 3...): el orden en que aparecen
    los nombres en el artículo publicado.
    """

    articulo = models.ForeignKey(
        Articulo,
        on_delete=models.CASCADE,
        related_name="coautores",
        verbose_name="artículo",
    )
    nombre_completo = models.CharField("nombre completo", max_length=200)
    afiliacion = models.CharField("afiliación", max_length=200)
    correo = models.EmailField("correo electrónico", max_length=254)
    orden = models.PositiveSmallIntegerField("orden de firma")

    class Meta:
        db_table = "autor_articulo"
        verbose_name = "coautor del artículo"
        verbose_name_plural = "coautores del artículo"
        ordering = ["orden"]

        # Reglas también en la base de datos (HU-15, criterio 3):
        #   - un correo no se repite dentro del mismo artículo;
        #   - dos firmantes no ocupan la misma posición;
        #   - las posiciones empiezan en 1.
        constraints = [
            models.UniqueConstraint(
                fields=["articulo", "correo"], name="uk_autor_articulo_correo"
            ),
            models.UniqueConstraint(
                fields=["articulo", "orden"], name="uk_autor_articulo_orden"
            ),
            models.CheckConstraint(
                condition=Q(orden__gte=1), name="ck_autor_articulo_orden_positivo"
            ),
        ]

    def __str__(self):
        return f"{self.orden}. {self.nombre_completo} <{self.correo}>"


# ---------------------------------------------------------------------------
# VERSIONES DEL ARCHIVO PDF DEL ARTÍCULO (HU-16, HU-23 y HU-32)
# ---------------------------------------------------------------------------
class VersionArticulo(models.Model):
    """
    Archivo PDF de una versión del artículo (tabla "version_articulo").

    Un artículo entrega varias versiones durante la conferencia:
      - INICIAL:    el manuscrito de la postulación (HU-16) y cada reemplazo que
                    el autor sube antes del cierre (HU-23): versión 1, 2, 3...
      - CORRECCION: la versión corregida después de la revisión.
      - FINAL:      la versión final para la publicación (HU-32), junto con el
                    formato de cesión de derechos de autor (copyright).

    El PDF NO se guarda en la base de datos: está en un bucket PRIVADO de
    Supabase Storage. Aquí solo se guarda su ruta dentro del bucket
    ("ruta_pdf"). Como el bucket es privado, la ruta no sirve para abrir el
    archivo directamente: el detalle del artículo (HU-19) genera, a partir
    de ella, un enlace firmado que vence a los pocos minutos.
    """

    class Tipo(models.TextChoices):
        INICIAL = "INICIAL", "Inicial"
        CORRECCION = "CORRECCION", "Corrección"
        FINAL = "FINAL", "Final"

    articulo = models.ForeignKey(
        Articulo,
        on_delete=models.CASCADE,
        related_name="versiones",
        verbose_name="artículo",
    )
    tipo = models.CharField("tipo", max_length=20, choices=Tipo.choices)

    # Número consecutivo de la versión dentro del artículo: 1, 2, 3...
    numero = models.PositiveSmallIntegerField("número de versión")

    # Ruta del archivo dentro del bucket, por ejemplo "articulos/7/<uuid>.pdf".
    ruta_pdf = models.CharField("ruta del PDF", max_length=500)

    # Nombre con el que el autor subió el archivo, por ejemplo "manuscrito.pdf".
    # En el bucket el archivo se guarda con un UUID; este nombre es el que ve
    # el usuario en el historial de versiones (HU-24, criterio 2).
    nombre_archivo = models.CharField("nombre del archivo", max_length=255, blank=True, default="")

    # Peso del archivo en bytes, para mostrarlo en el historial (HU-24).
    # Es NULL en las versiones subidas antes de la HU-23.
    tamano_bytes = models.PositiveIntegerField("tamaño en bytes", null=True, blank=True)

    # --- Formato de cesión de derechos de autor (HU-32) -----------------------
    # Solo la versión FINAL lo tiene: es el segundo PDF que exige la
    # publicación. Va en su propia carpeta del bucket
    # ("articulos/7/copyright/<uuid>.pdf"); en las demás versiones queda vacío.
    ruta_copyright = models.CharField("ruta del copyright", max_length=500, blank=True, default="")
    nombre_copyright = models.CharField(
        "nombre del archivo de copyright", max_length=255, blank=True, default=""
    )
    tamano_copyright_bytes = models.PositiveIntegerField(
        "tamaño del copyright en bytes", null=True, blank=True
    )

    fecha_subida = models.DateTimeField("fecha de subida", auto_now_add=True)

    class Meta:
        db_table = "version_articulo"
        verbose_name = "versión del artículo"
        verbose_name_plural = "versiones del artículo"
        ordering = ["articulo", "numero"]

        # Reglas también en la base de datos:
        #   - un artículo no repite un número de versión (HU-16);
        #   - los números empiezan en 1;
        #   - el archivo pesa máximo 10 MB (HU-16 y HU-23, criterio 2).
        # La HU-23 quitó la regla "la versión INICIAL es siempre la número 1":
        # cada reemplazo es una nueva versión INICIAL con el número siguiente,
        # y las anteriores se conservan (criterio 3).
        constraints = [
            models.UniqueConstraint(
                fields=["articulo", "numero"], name="uk_version_articulo_numero"
            ),
            models.CheckConstraint(
                condition=Q(numero__gte=1), name="ck_version_articulo_numero_positivo"
            ),
            models.CheckConstraint(
                condition=Q(tamano_bytes__isnull=True)
                | Q(tamano_bytes__gte=1, tamano_bytes__lte=10 * 1024 * 1024),
                name="ck_version_articulo_tamano_max_10mb",
            ),
            # HU-32: el copyright también pesa máximo 10 MB, y solo la versión
            # FINAL lo tiene, completo (ruta y tamaño). Las demás no tienen
            # ninguno de sus datos: nunca queda un copyright "a medias".
            models.CheckConstraint(
                condition=Q(tamano_copyright_bytes__isnull=True)
                | Q(tamano_copyright_bytes__gte=1, tamano_copyright_bytes__lte=10 * 1024 * 1024),
                name="ck_version_copyright_tamano_max_10mb",
            ),
            models.CheckConstraint(
                condition=(
                    Q(tipo="FINAL", tamano_copyright_bytes__isnull=False) & ~Q(ruta_copyright="")
                ) | (
                    ~Q(tipo="FINAL")
                    & Q(ruta_copyright="", nombre_copyright="", tamano_copyright_bytes=None)
                ),
                name="ck_version_copyright_solo_en_final",
            ),
        ]

    def __str__(self):
        return f"Artículo #{self.articulo_id}, versión {self.numero} ({self.get_tipo_display()})"
