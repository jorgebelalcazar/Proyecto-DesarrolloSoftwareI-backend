"""
Vistas (endpoints) del dominio de artículos.

  POST /api/articulos/                      -> postular un artículo con su PDF (HU-14 y HU-16).
  GET  /api/articulos/                      -> catálogo con filtros (HU-18).
  GET y PUT /api/articulos/{id}/coautores/  -> coautores del artículo (HU-15).
  GET /api/articulos/mis-articulos/         -> artículos del autor (HU-17).
  POST /api/articulos/{id}/versiones/       -> reemplazar el PDF inicial (HU-23).
  GET /api/articulos/{id}/                  -> ficha completa del artículo (HU-19).
  PUT y PATCH /api/articulos/{id}/          -> modificar el artículo propio (HU-20).
  PATCH /api/articulos/{id}/deshabilitar/   -> retirar el artículo (HU-21, Comité).
  GET  /api/articulos/{id}/versiones/       -> historial de versiones del PDF (HU-24).
  POST /api/articulos/{id}/version-corregida/ -> subir la versión corregida (HU-30).
  POST /api/articulos/{id}/version-final/   -> subir la versión final y el copyright (HU-32).
"""

import logging

from django.db import IntegrityError, transaction
from django.db.models import Max
from django_filters.rest_framework import DjangoFilterBackend
from drf_spectacular.utils import extend_schema, inline_serializer
from rest_framework import generics, serializers, status
from rest_framework.filters import SearchFilter
from rest_framework.parsers import JSONParser, MultiPartParser
from rest_framework.response import Response

from core.paginacion import PaginacionEstandar
from usuarios.models import Rol
from usuarios.permisos import RequiereRolActivo

from .almacenamiento import crear_urls_firmadas_pdf, eliminar_pdf_articulo, subir_pdf_articulo
from .excepciones import (
    AlmacenamientoNoDisponible,
    ArticuloNoEditable,
    DeshabilitacionNoPermitida,
    VersionCorregidaNoPermitida,
    VersionFinalNoPermitida,
    VersionSimultanea,
)
from .filters import ArticuloCatalogoFilter, ArticuloFilter, OrdenEstable
from .models import Articulo, ArticuloYaDeshabilitado, VersionArticulo
from .notificaciones import avisar_deshabilitacion
from .permisos import EsAutorResponsable, PuedeVerArticulo
from .serializers import (
    ArticuloCatalogoSerializer,
    ArticuloDetalleSerializer,
    ArticuloResumenSerializer,
    CoautoresArticuloSerializer,
    CoautorSerializer,
    CrearArticuloSerializer,
    DeshabilitacionSerializer,
    DeshabilitarArticuloSerializer,
    EditarArticuloSerializer,
    HistorialVersionSerializer,
    SubirVersionCorregidaSerializer,
    SubirVersionFinalSerializer,
    SubirVersionInicialSerializer,
    VersionArticuloSerializer,
    VersionFinalSerializer,
        anotar_motivo_no_seleccionado,
    guardar_coautores,
)


# Forma de la respuesta de coautores para la documentación OpenAPI (HU-44).
RESPUESTA_COAUTORES = inline_serializer(
    "CoautoresDelArticulo",
    {"articulo": serializers.IntegerField(), "coautores": CoautorSerializer(many=True)},
)

logger = logging.getLogger(__name__)


class ArticulosView(generics.ListCreateAPIView):
    """
    GET y POST /api/articulos/   (HU-18 y HU-14)

    La misma ruta atiende dos operaciones, cada una para un rol distinto:

    POST: postular un artículo CON su PDF (HU-14 y HU-16), solo con rol
      activo AUTOR, en una sola petición multipart/form-data (ver
      CrearArticuloSerializer). Lo crea en estado POSTULADO, a nombre del
      usuario del token y en la edición vigente, con sus coautores (HU-15),
      la primera fila del historial y la versión 1 del PDF. O se guarda
      todo, o nada: nunca queda un artículo sin su PDF.

    GET: catálogo de TODOS los artículos (HU-18), solo con rol activo ADMIN
      o COMITE, paginado y con filtros combinables (HU-18.2):
        - ?linea_tematica=1
        - ?estado=POSTULADO
        - ?autor=5               id del autor responsable
        - ?search=redes          texto parcial en título, resumen, palabras
                                 clave, nombre del autor responsable o de un coautor
        - ?ordering=titulo       orden: titulo, fecha_postulacion o estado
                                 ("-" delante = descendente; por defecto,
                                 -fecha_postulacion)
        - ?page=2&page_size=20

    Respuestas:
      - 200 OK:           GET; página de artículos (count, next, previous, results).
      - 201 Created:      POST; el artículo creado, con sus coautores y "pdf".
      - 400 Bad Request:  POST con un campo inválido, sin PDF o con un PDF
                          inválido (error en "archivo"), o la postulación
                          cerrada; GET con un filtro de valor inexistente o
                          un ?ordering= que no está permitido.
      - 401 Unauthorized: no se envió un token válido.
      - 403 Forbidden:    el rol activo no corresponde a la operación.
      - 503 Service Unavailable: POST; Supabase Storage no respondió (no
                          se guarda nada).
    """

    pagination_class = PaginacionEstandar

    # Postular llega como multipart (datos + PDF). Se acepta JSON para que
    # una petición sin archivo reciba el 400 claro de "archivo" y no un 415.
    parser_classes = [MultiPartParser, JSONParser]

    # Rol activo por operación; lo revisa RequiereRolActivo.
    permission_classes = [RequiereRolActivo]

    # Filtros exactos (HU-18.2), búsqueda parcial por texto sin importar
    # mayúsculas, y orden con desempate por id.
    filter_backends = [DjangoFilterBackend, SearchFilter, OrdenEstable]
    filterset_class = ArticuloCatalogoFilter

    # Cada palabra buscada debe aparecer en ALGUNO de estos campos: "Ana Gómez"
    # encuentra a quien tenga "Ana" en el nombre y "Gómez" en el apellido.
    # Los coautores son varios por artículo; SearchFilter evita que un
    # artículo salga repetido (usa EXISTS en lugar de un JOIN).
    search_fields = [
        "titulo", "resumen", "palabras_clave",
        "autor_responsable__nombres", "autor_responsable__apellidos",
        "coautores__nombre_completo",
    ]

    # Campos por los que se puede ordenar, y el orden por defecto.
    ordering_fields = ["titulo", "fecha_postulacion", "estado"]
    ordering = ["-fecha_postulacion"]

    @property
    def roles_permitidos(self):
        """
        Roles que pueden usar el método de esta petición.

        RequiereRolActivo lee este atributo de la vista. Como depende del
        método, es una propiedad: postular es del Autor; el catálogo, de
        quienes gestionan la conferencia.
        """
        if self.request.method == "POST":
            return [Rol.Nombre.AUTOR]
        return [Rol.Nombre.ADMIN, Rol.Nombre.COMITE]

    def get_serializer_class(self):
        """Datos completos para postular; filas resumidas para el catálogo."""
        if self.request.method == "POST":
            return CrearArticuloSerializer
        return ArticuloCatalogoSerializer

    def get_queryset(self):
        """
        Todos los artículos, del más reciente al más antiguo.

        select_related (HU-18.1, criterio 3: respuesta en <= 1.5 s) trae la
        línea temática y el autor responsable en la MISMA consulta, con dos
        JOIN. Sin esto, cada fila haría dos consultas más (problema N+1).
        La causa de un NO_SELECCIONADO (HU-34.2a) también llega en esa consulta.
        """
        queryset = Articulo.objects.select_related("linea_tematica", "autor_responsable")
        return anotar_motivo_no_seleccionado(queryset).order_by("-fecha_postulacion", "-id")

    def perform_create(self, serializer):
        """
        Crea el artículo y registra su PDF en UNA transacción (HU-14 y HU-16).

        Para este momento los datos y el PDF ya se validaron (incluido el
        plazo): no se sube nada si algo está mal. Luego, en una transacción:
          1. se crea el artículo con sus coautores y su historial; el autor
             responsable es siempre el usuario del token, nunca uno enviado;
          2. se sube el PDF al bucket privado (503 si Supabase falla);
          3. se registra como la versión 1 INICIAL.
        Si cualquier paso falla, la transacción se deshace y no queda el
        artículo; si el PDF ya había subido, se borra del bucket.

        La subida va dentro de la transacción: el artículo recién creado no
        lo ve nadie más hasta el final, así que no bloquea a otros usuarios.
        """
        archivo = serializer.validated_data.pop("archivo")
        ruta = None
        try:
            with transaction.atomic():
                articulo = serializer.save(autor_responsable=self.request.user)
                try:
                    ruta = subir_pdf_articulo(articulo.id, archivo)
                except Exception as error:
                    logger.exception("No se pudo subir el PDF del artículo %s.", articulo.id)
                    raise AlmacenamientoNoDisponible() from error
                registrar_version_inicial(articulo.id, ruta, archivo)
        except Exception:
            if ruta:
                borrar_pdf_huerfano(ruta)
            raise


class CoautoresArticuloView(generics.GenericAPIView):
    """
    GET y PUT /api/articulos/{id}/coautores/   (HU-15)

    Consulta o reemplaza la lista de coautores o firmantes de un artículo.
    Con PUT se envía la lista COMPLETA en el orden de firma deseado: así se
    agregan, editan, quitan y reordenan los firmantes en una sola petición.

    Entrada del PUT (JSON):
        {"coautores": [
            {"nombre_completo": "...", "afiliacion": "...", "correo": "..."},
            ...
        ]}

    Requiere:
      - Token JWT en el encabezado Authorization.
      - Rol activo AUTOR.
      - Ser el autor responsable del artículo (HU-15, criterio 2).

    Respuestas:
      - 200 OK:           {"articulo": id, "coautores": [...]} en orden de firma.
      - 400 Bad Request:  un coautor con datos inválidos, un correo repetido o
                          el del autor responsable (error en la fila), o el
                          artículo ya no se puede modificar: deshabilitado
                          o plazo vencido ("detail").
      - 401 Unauthorized: no se envió un token válido.
      - 403 Forbidden:    el rol activo no es AUTOR, o el artículo es de otro autor.
      - 404 Not Found:    no existe un artículo con ese id.
    """

    # select_related trae la conferencia y el autor en la misma consulta: se
    # usan para revisar el plazo de postulación y que el autor no sea coautor.
    queryset = Articulo.objects.select_related("conferencia", "autor_responsable")

    # Dos permisos, en orden: rol activo AUTOR (antes de buscar el artículo)
    # y, con el artículo ya encontrado, que sea su autor responsable.
    permission_classes = [RequiereRolActivo, EsAutorResponsable]
    roles_permitidos = [Rol.Nombre.AUTOR]

    http_method_names = ["get", "put", "head", "options"]

    def respuesta(self, articulo):
        """El artículo y sus coautores en orden de firma."""
        return Response({
            "articulo": articulo.id,
            "coautores": CoautorSerializer(articulo.coautores.all(), many=True).data,
        })

    @extend_schema(responses=RESPUESTA_COAUTORES)
    def get(self, request, pk):
        return self.respuesta(self.get_object())

    @extend_schema(request=CoautoresArticuloSerializer, responses=RESPUESTA_COAUTORES)
    def put(self, request, pk):
        # Paso 1: buscar el artículo y revisar los permisos (404 o 403).
        articulo = self.get_object()

        # Paso 2: el artículo debe seguir siendo editable (400).
        motivo = articulo.motivo_no_editable()
        if motivo:
            raise ArticuloNoEditable(motivo)

        # Paso 3: validar la lista recibida (400 con el error en cada fila). El
        # correo del autor responsable no puede ir en la lista.
        serializer = CoautoresArticuloSerializer(
            data=request.data, context={"correo_autor": articulo.autor_responsable.correo}
        )
        serializer.is_valid(raise_exception=True)

        # Paso 4: reemplazar la lista en una transacción.
        with transaction.atomic():
            guardar_coautores(articulo, serializer.validated_data["coautores"])

        return self.respuesta(articulo)


class MisArticulosView(generics.ListAPIView):
    """
    GET /api/articulos/mis-articulos/   (HU-17)

    Lista paginada de los artículos que postuló el usuario del token, del más
    reciente al más antiguo, para hacer seguimiento a sus envíos.

    Privacidad (HU-17, criterio 1): la consulta SIEMPRE se filtra por
    autor_responsable = usuario del token. No hay ningún parámetro para pedir
    los artículos de otra persona.

    Filtros (HU-17, criterio 3), combinables entre sí y con la paginación:
      - ?estado=POSTULADO
      - ?linea_tematica=1
      - ?page=2&page_size=20

    Requiere:
      - Token JWT en el encabezado Authorization.
      - Rol activo AUTOR.

    Respuestas:
      - 200 OK:           página de artículos (count, next, previous, results).
      - 400 Bad Request:  un filtro con un valor que no existe.
      - 401 Unauthorized: no se envió un token válido.
      - 403 Forbidden:    el rol activo no es AUTOR.
    """

    serializer_class = ArticuloResumenSerializer
    pagination_class = PaginacionEstandar
    permission_classes = [RequiereRolActivo]
    # Solo para la documentación OpenAPI: indica el modelo sin consultar nada.
    # Los datos reales salen de get_queryset (filtrado por el usuario del token).
    queryset = Articulo.objects.none()
    roles_permitidos = [Rol.Nombre.AUTOR]

    # Filtros por estado y línea temática; un valor inválido responde 400.
    filter_backends = [DjangoFilterBackend]
    filterset_class = ArticuloFilter

    def get_queryset(self):
        """
        Artículos del usuario del token.

        select_related (HU-17, criterio 2: respuesta en <= 1.5 s) trae la
        línea temática en la MISMA consulta, con un JOIN. Sin esto, la tabla
        haría una consulta adicional por cada artículo para leer el nombre
        de su línea (el problema N+1). La causa de un NO_SELECCIONADO
        (HU-34.2a) también llega en esa consulta.

        El orden incluye "id" para que la paginación sea estable: dos
        artículos postulados en el mismo instante no se repiten ni se
        pierden entre páginas.
        """
        queryset = Articulo.objects.filter(autor_responsable=self.request.user).select_related(
            "linea_tematica"
        )
        return anotar_motivo_no_seleccionado(queryset).order_by("-fecha_postulacion", "-id")

class VersionesArticuloView(generics.GenericAPIView):
    """
    GET y POST /api/articulos/{id}/versiones/   (HU-24, HU-16 y HU-23)

    GET: historial de las versiones del PDF, de la más reciente a la más
    antigua (HU-24). Cada versión trae su número, tipo, nombre del archivo,
    peso, fecha de carga, si es la vigente y un enlace firmado y temporal
    para descargarla. Todos los enlaces se firman en UNA sola llamada a
    Supabase (criterio 3). Si Supabase no responde, el historial se entrega
    igual con "url": null y el error queda en el log.

    Quién puede consultar: los mismos que ven la ficha del artículo (HU-19):
    el Comité, el Administrador y su autor responsable (criterio 1).

    POST: sube un nuevo PDF del artículo a Supabase Storage y lo registra en
      - la versión 1 ya llega con la postulación (POST /api/articulos/);
      - la primera carga es la versión 1 (HU-16);
      - cada reemplazo antes del cierre es la versión siguiente: 2, 3...
        Las versiones anteriores y sus archivos se conservan (HU-23).

    Entrada (multipart/form-data): un campo "archivo" con el PDF.

    Quién puede subir: solo el autor responsable del artículo, con el rol
    activo AUTOR (HU-23, criterio 1).

    Respuestas:
      - 200 OK:           GET: la lista de versiones (vacía si aún no tiene PDF).
      - 201 Created:      la versión registrada (sin la ruta privada del bucket).
      - 400 Bad Request:  el archivo no es un PDF válido, su MIME no es
                          application/pdf o pesa más de 10 MB (error en
                          "archivo"); o el artículo está deshabilitado, su
                          plazo venció u otra carga llegó al mismo tiempo ("detail").
      - 401 Unauthorized: no se envió un token válido.
      - 403 Forbidden:    el rol activo no puede hacer la operación, o el
                          artículo es de otro autor.
      - 404 Not Found:    no existe un artículo con ese id.
      - 503 Service Unavailable: POST: Supabase Storage no respondió.
    """

    # select_related trae la conferencia en la misma consulta: se usa para
    # revisar el plazo de postulación.
    queryset = Articulo.objects.select_related("conferencia")
    serializer_class = SubirVersionInicialSerializer

    # Solo se reciben formularios con archivos (multipart/form-data). El GET
    # no envía cuerpo, así que no le afecta.
    parser_classes = [MultiPartParser]

    @property
    def roles_permitidos(self):
        """Consultar: Autor, Comité y Admin (HU-24). Subir: solo el Autor (HU-23)."""
        if self.request.method == "POST":
            return [Rol.Nombre.AUTOR]
        return [Rol.Nombre.AUTOR, Rol.Nombre.COMITE, Rol.Nombre.ADMIN]

    def get_permissions(self):
        """
        Primero el rol activo; luego, con el artículo encontrado:
          - consultar: PuedeVerArticulo, la misma regla de la ficha (HU-19):
            con rol AUTOR, solo su autor responsable;
          - subir: EsAutorResponsable, la misma regla de los coautores (HU-15).
        """
        if self.request.method == "POST":
            return [RequiereRolActivo(), EsAutorResponsable()]
        return [RequiereRolActivo(), PuedeVerArticulo()]

    def get(self, request, pk):
        # Paso 1: buscar el artículo y revisar los permisos (404 o 403).
        articulo = self.get_object()

        # Paso 2: versiones de la más reciente a la más antigua (criterio 2).
        versiones = list(articulo.versiones.order_by("-numero"))

        # Paso 3: firmar todos los enlaces en UNA llamada (criterio 3). Si
        # Supabase falla, el historial sale igual, sin enlaces.
        try:
            urls = crear_urls_firmadas_pdf([v.ruta_pdf for v in versiones])
        except Exception:
            logger.exception("No se pudieron firmar los PDF del artículo %s.", articulo.id)
            urls = {}

        contexto = {
            "urls": urls,
            "numero_vigente": versiones[0].numero if versiones else None,
        }
        return Response(HistorialVersionSerializer(versiones, many=True, context=contexto).data)

    def post(self, request, pk):
        # Paso 1: buscar el artículo y revisar los permisos (404 o 403).
        articulo = self.get_object()

        # Paso 2: el artículo debe seguir siendo editable (400). Se revisa
        # ANTES de subir, para no gastar espacio en Supabase en vano.
        motivo = articulo.motivo_no_editable()
        if motivo:
            raise ArticuloNoEditable(motivo)

        # Paso 3: validar el archivo: .pdf, MIME, <= 10 MB y firma %PDF (400).
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        archivo = serializer.validated_data["archivo"]

        # Paso 4: subir el PDF al bucket privado (503 si Supabase falla).
        # Se sube FUERA de la transacción: una subida de hasta 10 MB tarda,
        # y no debe tener bloqueada una fila de la base de datos mientras tanto.
        # Cada carga usa una ruta nueva (UUID): nunca pisa un PDF anterior.
        try:
            ruta = subir_pdf_articulo(articulo.id, archivo)
        except Exception as error:
            logger.exception("No se pudo subir el PDF del artículo %s.", articulo.id)
            raise AlmacenamientoNoDisponible() from error

        # Paso 5: registrar la versión con el número siguiente. Si algo falla,
        # se borra el PDF recién subido para que no quede huérfano en el bucket.
        try:
            version = registrar_version_inicial(articulo.id, ruta, archivo)
        except Exception as error:
            borrar_pdf_huerfano(ruta)
            # Dos cargas al mismo tiempo calcularon el mismo número: la
            # restricción uk_version_articulo_numero solo deja guardar una.
            if isinstance(error, IntegrityError):
                raise VersionSimultanea() from error
            raise

        return Response(VersionArticuloSerializer(version).data, status=status.HTTP_201_CREATED)

class VersionCorregidaView(generics.GenericAPIView):
    """
    POST /api/articulos/{id}/version-corregida/   (HU-30)

    El autor responsable sube el PDF corregido de su artículo APROBADO,
    atendiendo las observaciones de los jurados (HU-29). Con esa versión los
    mismos jurados dan su aval de presentación (HU-31).

    Requiere token JWT y el rol activo AUTOR (cabecera X-Rol-Activo).

    Entrada (multipart/form-data): campo "archivo" con el PDF.

    Reglas (Articulo.motivo_sin_correccion):
      - solo el autor responsable (403 para otro autor o para otro rol);
      - el artículo debe estar APROBADO (no RECHAZADO ni otro estado);
      - fecha actual <= límite de corrección de su edición;
      - ningún jurado ha registrado todavía su aval de presentación;
      - PDF real (.pdf, application/pdf, firma %PDF) de máximo 10 MB.

    Se guarda en el bucket privado de Supabase y se registra en
    VERSION_ARTICULO con tipo CORRECCION y el número siguiente (1, 2, 3...
    contando todas las versiones del artículo). Si el autor sube otra antes
    del primer aval, se conserva la anterior y la más reciente es la vigente.

    Respuestas:
      - 201 Created:      la versión registrada (sin la ruta privada del bucket).
      - 400 Bad Request:  el PDF no es válido (error en "archivo"); o el
                          artículo no está APROBADO, venció el plazo, ya hay
                          avales u otra carga llegó al mismo tiempo ("detail").
      - 401 Unauthorized: no se envió un token válido.
      - 403 Forbidden:    el rol activo no es AUTOR o el artículo es de otro autor.
      - 404 Not Found:    no existe un artículo con ese id.
      - 503 Service Unavailable: Supabase Storage no respondió.
    """

    queryset = Articulo.objects.select_related("conferencia")
    serializer_class = SubirVersionCorregidaSerializer
    parser_classes = [MultiPartParser]
    permission_classes = [RequiereRolActivo, EsAutorResponsable]
    roles_permitidos = [Rol.Nombre.AUTOR]
    http_method_names = ["post", "options"]

    def post(self, request, pk):
        # Paso 1: buscar el artículo y revisar rol y titularidad (404 o 403).
        articulo = self.get_object()

        # Paso 2: estado, plazo y avales (400). Se revisa ANTES de subir, para
        # no gastar espacio en Supabase en vano.
        validar_articulo_para_version_corregida(articulo)

        # Paso 3: validar el archivo: .pdf, MIME, <= 10 MB y firma %PDF (400).
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        archivo = serializer.validated_data["archivo"]

        # Paso 4: subir el PDF al bucket privado con una ruta nueva (UUID),
        # FUERA de la transacción: la subida tarda y no debe bloquear la fila.
        try:
            ruta = subir_pdf_articulo(articulo.id, archivo)
        except Exception as error:
            logger.exception("No se pudo subir el PDF corregido del artículo %s.", articulo.id)
            raise AlmacenamientoNoDisponible() from error

        # Paso 5: registrar la versión. Si algo falla (otra carga simultánea,
        # el plazo cerró o un jurado avaló mientras subía), se borra el PDF
        # recién subido para que no quede huérfano en el bucket.
        try:
            version = registrar_version_corregida(articulo.id, ruta, archivo)
        except Exception as error:
            borrar_pdf_huerfano(ruta)
            if isinstance(error, IntegrityError):
                raise VersionSimultanea() from error
            raise

        return Response(VersionArticuloSerializer(version).data, status=status.HTTP_201_CREATED)


def validar_articulo_para_version_corregida(articulo):
    """Lanza 400 con el motivo si el artículo no puede recibir la versión corregida (HU-30)."""
    motivo = articulo.motivo_sin_correccion()
    if motivo:
        raise VersionCorregidaNoPermitida(motivo)


def registrar_version_corregida(articulo_id, ruta, archivo):
    """
    Registra en VERSION_ARTICULO la versión CORRECCION con el número siguiente (HU-30).

    Igual que la HU-23: en una transacción y con la fila del artículo
    bloqueada (select_for_update). El aval de presentación (HU-31) bloquea
    la MISMA fila, así que una corrección y un aval nunca se cruzan:
      - si el aval llegó primero, aquí se ve y la corrección se rechaza;
      - si la corrección llegó primero, el jurado avala la versión nueva.

    Dentro del bloqueo se vuelven a revisar estado, plazo y avales: pudieron
    cambiar mientras el PDF subía a Supabase.
    """
    with transaction.atomic():
        # of=("self",): bloquea solo la fila del artículo, no la de la conferencia.
        articulo = (
            Articulo.objects.select_for_update(of=("self",))
            .select_related("conferencia")
            .get(pk=articulo_id)
        )
        validar_articulo_para_version_corregida(articulo)

        ultimo = articulo.versiones.aggregate(maximo=Max("numero"))["maximo"] or 0
        return VersionArticulo.objects.create(
            articulo=articulo,
            tipo=VersionArticulo.Tipo.CORRECCION,
            numero=ultimo + 1,
            ruta_pdf=ruta,
            nombre_archivo=archivo.name[:255],
            tamano_bytes=archivo.size,
        )


class VersionFinalView(generics.GenericAPIView):
    """
    POST /api/articulos/{id}/version-final/   (HU-32)

    El autor responsable entrega los DOS documentos de la publicación oficial:
    el PDF final del artículo y el formato diligenciado de cesión de derechos
    de autor (copyright). Con ellos los jurados dan su aval de publicación (HU-33).

    Requiere token JWT y el rol activo AUTOR (cabecera X-Rol-Activo).

    Entrada (multipart/form-data): "pdf_final" y "pdf_copyright", ambos obligatorios.

    Reglas (Articulo.motivo_sin_version_final):
      - solo el autor responsable (403 para otro autor o para otro rol);
      - el artículo debe estar CON_AVAL_PRESENTACION (criterio 1);
      - fecha actual <= límite de versión final de su edición;
      - ningún jurado ha registrado todavía su aval de publicación;
      - cada PDF: .pdf, application/pdf, firma %PDF y máximo 10 MB (criterio 2).

    Los dos archivos van al bucket privado en carpetas separadas (criterio 3):
    "articulos/<id>/final/<uuid>.pdf" y "articulos/<id>/copyright/<uuid>.pdf",
    y se registran en UNA fila de VERSION_ARTICULO con tipo FINAL y el número
    siguiente. Si el autor los sube otra vez antes del primer aval de
    publicación, se conserva la entrega anterior y la más reciente es la vigente.

    Respuestas:
      - 201 Created:      la versión FINAL con los datos de los dos archivos
                          (sin las rutas privadas del bucket).
      - 400 Bad Request:  falta un PDF o no es válido (error en su campo); o el
                          artículo no tiene aval de presentación, venció el
                          plazo, ya hay avales de publicación u otra carga llegó
                          al mismo tiempo ("detail").
      - 401 Unauthorized: no se envió un token válido.
      - 403 Forbidden:    el rol activo no es AUTOR o el artículo es de otro autor.
      - 404 Not Found:    no existe un artículo con ese id.
      - 503 Service Unavailable: Supabase Storage no respondió.
    """

    queryset = Articulo.objects.select_related("conferencia")
    serializer_class = SubirVersionFinalSerializer
    parser_classes = [MultiPartParser]
    permission_classes = [RequiereRolActivo, EsAutorResponsable]
    roles_permitidos = [Rol.Nombre.AUTOR]
    http_method_names = ["post", "options"]

    def post(self, request, pk):
        # Paso 1: buscar el artículo y revisar rol y titularidad (404 o 403).
        articulo = self.get_object()

        # Paso 2: estado, plazo y avales de publicación (400), ANTES de subir.
        validar_articulo_para_version_final(articulo)

        # Paso 3: validar los dos archivos (400 con el error en su campo).
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        pdf_final = serializer.validated_data["pdf_final"]
        pdf_copyright = serializer.validated_data["pdf_copyright"]

        # Paso 4: subir los dos PDF a carpetas separadas, FUERA de la
        # transacción. Si el segundo falla, se borra el primero: o quedan
        # los dos en el bucket o no queda ninguno.
        rutas = []
        try:
            rutas.append(subir_pdf_articulo(articulo.id, pdf_final, carpeta="final"))
            rutas.append(subir_pdf_articulo(articulo.id, pdf_copyright, carpeta="copyright"))
        except Exception as error:
            logger.exception("No se pudo subir la versión final del artículo %s.", articulo.id)
            for ruta in rutas:
                borrar_pdf_huerfano(ruta)
            raise AlmacenamientoNoDisponible() from error

        # Paso 5: registrar la versión FINAL. Si algo falla (otra carga
        # simultánea, el plazo cerró o un jurado avaló mientras subía), se
        # borran los dos PDF recién subidos.
        try:
            version = registrar_version_final(articulo.id, *rutas, pdf_final, pdf_copyright)
        except Exception as error:
            for ruta in rutas:
                borrar_pdf_huerfano(ruta)
            if isinstance(error, IntegrityError):
                raise VersionSimultanea() from error
            raise

        return Response(VersionFinalSerializer(version).data, status=status.HTTP_201_CREATED)


def validar_articulo_para_version_final(articulo):
    """Lanza 400 con el motivo si el artículo no puede recibir la versión final (HU-32)."""
    motivo = articulo.motivo_sin_version_final()
    if motivo:
        raise VersionFinalNoPermitida(motivo)


def registrar_version_final(articulo_id, ruta_final, ruta_copyright, pdf_final, pdf_copyright):
    """
    Registra en VERSION_ARTICULO la versión FINAL con sus dos archivos (HU-32).

    Igual que la versión corregida (HU-30): en una transacción, con la fila
    del artículo bloqueada y volviendo a revisar estado, plazo y avales,
    porque pudieron cambiar mientras los PDF subían. El aval de publicación
    (HU-33) bloquea la MISMA fila, así que una entrega y un aval no se cruzan.
    """
    with transaction.atomic():
        articulo = (
            Articulo.objects.select_for_update(of=("self",))
            .select_related("conferencia")
            .get(pk=articulo_id)
        )
        validar_articulo_para_version_final(articulo)

        ultimo = articulo.versiones.aggregate(maximo=Max("numero"))["maximo"] or 0
        return VersionArticulo.objects.create(
            articulo=articulo,
            tipo=VersionArticulo.Tipo.FINAL,
            numero=ultimo + 1,
            ruta_pdf=ruta_final,
            nombre_archivo=pdf_final.name[:255],
            tamano_bytes=pdf_final.size,
            ruta_copyright=ruta_copyright,
            nombre_copyright=pdf_copyright.name[:255],
            tamano_copyright_bytes=pdf_copyright.size,
        )


def registrar_version_inicial(articulo_id, ruta, archivo):
    """
    Registra en VERSION_ARTICULO la siguiente versión INICIAL del artículo (HU-23).

    Todo ocurre en una transacción con la fila del artículo bloqueada
    (select_for_update): si llegan dos cargas a la vez, la segunda espera a
    que termine la primera y calcula su número después. Así no se repiten.

    Dentro del bloqueo se vuelve a revisar que el artículo sea editable:
    mientras el PDF subía, el plazo pudo cerrar o el comité pudo deshabilitarlo.
    """
    with transaction.atomic():
        # of=("self",): bloquea solo la fila del artículo, no la de la conferencia.
        articulo = (
            Articulo.objects.select_for_update(of=("self",))
            .select_related("conferencia")
            .get(pk=articulo_id)
        )

        motivo = articulo.motivo_no_editable()
        if motivo:
            raise ArticuloNoEditable(motivo)

        ultimo = articulo.versiones.aggregate(maximo=Max("numero"))["maximo"] or 0
        return VersionArticulo.objects.create(
            articulo=articulo,
            tipo=VersionArticulo.Tipo.INICIAL,
            numero=ultimo + 1,
            ruta_pdf=ruta,
            nombre_archivo=archivo.name[:255],
            tamano_bytes=archivo.size,
        )


def borrar_pdf_huerfano(ruta):
    """
    Intenta borrar del bucket un PDF que no quedó registrado (HU-16 y HU-23).

    Si tampoco se puede borrar, solo se deja en el log: el error que importa
    es el original, y es el que se le responde al usuario.
    """
    try:
        eliminar_pdf_articulo(ruta)
    except Exception:
        logger.exception("No se pudo borrar el PDF huérfano %s.", ruta)


class ArticuloDetalleView(generics.RetrieveUpdateAPIView):
    """
    GET, PUT y PATCH /api/articulos/{id}/   (HU-19 y HU-20)

    GET (HU-19): ficha completa del artículo: metadatos, autor responsable,
      coautores en orden de firma y un enlace firmado de 15 minutos para
      abrir su PDF. Rol activo AUTOR (solo sus artículos), COMITE o ADMIN.

    PUT y PATCH (HU-20): modificar título, resumen, palabras clave, línea
      temática y coautores. Solo el autor responsable, con rol activo AUTOR,
      y solo si el artículo no está DESHABILITADO y el plazo de postulación
      de su edición sigue abierto.

    Respuestas:
      - 200 OK:           GET: la ficha; "pdf" es null si aún no tiene PDF, y
                          "pdf.url" es null si Supabase no respondió.
                          PUT/PATCH: el artículo modificado, con sus coautores.
      - 400 Bad Request:  PUT/PATCH con un campo inválido (error en el campo),
                          o el artículo ya no se puede modificar ("detail").
      - 401 Unauthorized: no se envió un token válido.
      - 403 Forbidden:    el rol activo no corresponde a la operación, o el
                          artículo es de otro autor.
      - 404 Not Found:    no existe un artículo con ese id.
    """

    # El artículo, su línea temática, su autor y su edición llegan en UNA
    # consulta (select_related, con JOIN). Los coautores y las versiones
    # suman una consulta cada uno, sin importar cuántos haya. Las revisiones,
    # sus calificaciones y criterios (retroalimentación de la HU-29) suman 3.
    queryset = Articulo.objects.select_related(
        "linea_tematica", "autor_responsable", "conferencia"
    ).prefetch_related("revisiones__calificaciones__criterio")

    # Primero el rol activo (antes de buscar el artículo); luego, con el
    # artículo encontrado, si ese rol puede verlo. Con rol AUTOR,
    # PuedeVerArticulo solo deja pasar al autor responsable: por eso sirve
    # también para la modificación (HU-20, criterio 1).
    permission_classes = [RequiereRolActivo, PuedeVerArticulo]
    http_method_names = ["get", "put", "patch", "head", "options"]

    @property
    def roles_permitidos(self):
        """Consultar: Autor, Comité y Admin. Modificar: solo el Autor."""
        if self.request.method in ("PUT", "PATCH"):
            return [Rol.Nombre.AUTOR]
        return [Rol.Nombre.AUTOR, Rol.Nombre.COMITE, Rol.Nombre.ADMIN]

    def get_serializer_class(self):
        if self.request.method in ("PUT", "PATCH"):
            return EditarArticuloSerializer
        return ArticuloDetalleSerializer

    def update(self, request, *args, **kwargs):
        """
        Revisa el bloqueo ANTES de validar los datos (HU-20.2): si el
        artículo está deshabilitado o el plazo venció, no importa qué se
        envió, la respuesta es 400 con el motivo.
        """
        motivo = self.get_object().motivo_no_editable()
        if motivo:
            raise ArticuloNoEditable(motivo)
        return super().update(request, *args, **kwargs)


class DeshabilitarArticuloView(generics.GenericAPIView):
    """
    PATCH /api/articulos/{id}/deshabilitar/   (HU-21)

    Retira el artículo de la conferencia de forma permanente, con un motivo
    obligatorio que queda en el artículo y en el historial de estados. Luego
    le avisa al autor responsable por correo, con el motivo.

    Entrada (JSON): {"motivo": "..."}   de 10 a 1000 caracteres.

    Requiere:
      - Token JWT en el encabezado Authorization.
      - Rol activo COMITE: es una acción exclusiva del comité científico
        (HU-21, criterio 1). Ni el Administrador ni el Autor pueden hacerlo.

    Respuestas:
      - 200 OK:           el nuevo estado: {id, estado, estado_nombre, habilitado,
                          motivo_deshabilitacion, fecha_deshabilitacion,
                          aviso_enviado}. "aviso_enviado" es false si el
                          correo al autor no salió (el retiro igual quedó hecho).
      - 400 Bad Request:  falta el motivo o es muy corto (error en "motivo"),
                          o el artículo ya estaba deshabilitado ("detail").
      - 401 Unauthorized: no se envió un token válido.
      - 403 Forbidden:    el rol activo no es COMITE.
      - 404 Not Found:    no existe un artículo con ese id.

    No hay operación para rehabilitar: el cambio es irreversible (criterio 2).
    """

    # El autor (destinatario del aviso) y la edición (nombre en el correo)
    # llegan en la misma consulta.
    queryset = Articulo.objects.select_related("autor_responsable", "conferencia")
    serializer_class = DeshabilitarArticuloSerializer
    permission_classes = [RequiereRolActivo]
    roles_permitidos = [Rol.Nombre.COMITE]
    http_method_names = ["patch", "options"]

    def patch(self, request, pk):
        # Paso 1: buscar el artículo (404) después de revisar el rol (403).
        articulo = self.get_object()

        # Paso 2: validar el motivo (400 en "motivo").
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        # Paso 3: deshabilitar y registrar en el historial, en una transacción.
        try:
            articulo.deshabilitar(request.user, serializer.validated_data["motivo"])
        except ArticuloYaDeshabilitado as error:
            raise DeshabilitacionNoPermitida(str(error)) from error

        # Paso 4: avisar al autor por correo, ya con el retiro guardado. Si el
        # correo falla, el retiro no se deshace: la respuesta lo indica.
        datos = DeshabilitacionSerializer(articulo).data
        datos["aviso_enviado"] = avisar_deshabilitacion(articulo)
        return Response(datos)