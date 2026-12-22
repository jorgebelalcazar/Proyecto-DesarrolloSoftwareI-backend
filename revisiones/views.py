"""
Vistas (endpoints) del proceso de revisión y arbitraje.

Cada vista solo recibe la petición, revisa permisos y responde. Las reglas
de negocio están en asignacion.py, evaluacion.py, aval.py, no_seleccionado.py
y reglas.py, para poder probarlas y reutilizarlas sin pasar por HTTP.
"""

import logging

from django.db.models import Case, IntegerField, Value, When
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django_filters.rest_framework import DjangoFilterBackend
from drf_spectacular.utils import extend_schema
from rest_framework import generics, status
from rest_framework.response import Response
from rest_framework.views import APIView

from articulos.almacenamiento import (
    VIGENCIA_URL_FIRMADA_SEGUNDOS,
    crear_url_firmada_pdf,
    crear_urls_firmadas_pdf,
)
from articulos.models import Articulo
from conferencias.models import Conferencia
from core.openapi import OBJETO
from core.paginacion import PaginacionEstandar
from usuarios.models import Rol
from usuarios.permisos import RequiereRolActivo

from .asignacion import (
    asignar_jurados_automaticamente,
    asignar_jurados_manualmente,
    datos_asignacion_manual,
)
from .aval import (
    aval_a_dict,
    conteo_de_avales,
    registrar_aval,
    revision_del_jurado,
    version_para_aval,
)
from .evaluacion import registrar_evaluacion
from .filters import RevisionFilter
from .models import Aval, Revision
from .no_seleccionado import cerrar_plazos_vencidos
from .serializers import (
    AsignacionManualSerializer,
    RegistrarAvalSerializer,
    RegistrarEvaluacionSerializer,
    RevisionBandejaSerializer,
    RevisionDetalleSerializer,
    ultima_version,
)

logger = logging.getLogger(__name__)


class AsignacionAutomaticaView(APIView):
    """
    POST /api/revisiones/asignar-automatico/   (HU-25)

    Asigna automáticamente 3 jurados del Comité a cada artículo POSTULADO
    de la edición vigente, una vez cerrada la postulación. No recibe datos.

    Quién puede usarlo: un miembro del Comité Científico (rol activo COMITE).

    Respuestas:
      - 200 OK: resumen de la asignación:
          {"conferencia": {...},
           "resumen": {"articulos_asignados": 4, "articulos_sin_asignar": 0, "articulos_sin_pdf": 1},
           "asignaciones": [{"articulo": {...}, "linea_tematica": "...",
                             "jurados": [{"id", "nombre", "especialista", "nuevo"}, ...]}],
           "sin_asignar": [{"articulo": {...}, "motivo": "..."}],
           "sin_pdf": [{"id", "titulo"}],
           "alertas": ["Artículo #7 ...: solo 1 de 3 jurados son especialistas en ..."],
           "carga_por_jurado": [{"id", "nombre", "revisiones_pendientes"}]}
        Se puede repetir: si no hay artículos pendientes, responde 200 con
        las listas vacías y no duplica nada.
      - 400 Bad Request: no hay edición vigente, la postulación sigue abierta
                         o el plazo de revisión ya venció.
      - 401 Unauthorized: no se envió un token válido.
      - 403 Forbidden: el rol activo no es COMITE.
    """

    permission_classes = [RequiereRolActivo]
    roles_permitidos = [Rol.Nombre.COMITE]

    @extend_schema(request=None, responses=OBJETO)
    def post(self, request):
        conferencia = Conferencia.objects.vigente()
        resultado = asignar_jurados_automaticamente(conferencia, request.user)
        return Response(resultado, status=status.HTTP_200_OK)


class JuradosArticuloView(APIView):
    """
    GET y PUT /api/articulos/{id}/evaluadores/   (HU-26)

    La ruta vive en articulos/urls.py (es un recurso del artículo), pero la
    vista está aquí porque usa las reglas de revisión y de asignación.

    GET: jurados actuales del artículo y candidatos para el selector del
         Comité, con especialidades y carga (HU-26.2a).
    PUT: deja exactamente los 3 jurados enviados:
           {"evaluadores": [4, 9, 12]}

    Quién puede usarlo: un miembro del Comité Científico (rol activo COMITE).

    Respuestas del PUT:
      - 200 OK: {"articulo": {...}, "jurados": [...], "entran": [...], "salen": [...]}
      - 400 Bad Request: no son 3 jurados distintos ("evaluadores"); o algún
        jurado no es del Comité, tiene conflicto de interés o ya evaluó y se
        intenta retirar; o el artículo no admite cambios (fuera de la ventana
        de revisión, con veredicto o deshabilitado) ("detail").
      - 401 Unauthorized: no se envió un token válido.
      - 403 Forbidden: el rol activo no es COMITE.
      - 404 Not Found: no existe un artículo con ese id.
    """

    permission_classes = [RequiereRolActivo]
    roles_permitidos = [Rol.Nombre.COMITE]

    @extend_schema(responses=OBJETO)
    def get(self, request, pk):
        articulo = get_object_or_404(
            Articulo.objects.select_related("autor_responsable", "linea_tematica"), pk=pk
        )
        return Response(datos_asignacion_manual(articulo))

    @extend_schema(request=AsignacionManualSerializer, responses=OBJETO)
    def put(self, request, pk):
        # Paso 1: 404 si el artículo no existe.
        get_object_or_404(Articulo, pk=pk)

        # Paso 2: forma de los datos: exactamente 3 ids distintos (400).
        serializer = AsignacionManualSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        # Paso 3: reglas del Comité, conflicto y evaluaciones entregadas (400).
        resultado = asignar_jurados_manualmente(
            pk, serializer.validated_data["evaluadores"], request.user
        )
        return Response(resultado, status=status.HTTP_200_OK)
    # ===========================================================================
# HU-27: BANDEJA DEL JURADO
# ===========================================================================
class RevisionesDelJuradoMixin:
    """
    Lo que comparten la bandeja y el detalle de una revisión (HU-27).

      - Solo el rol activo COMITE.
      - Aislamiento (criterio 1): el queryset SOLO contiene las revisiones
        del usuario del token. Una revisión de otro jurado no existe para él:
        el detalle responde 404 y no revela que ese id exista.
      - Los artículos deshabilitados (HU-21) no aparecen: ya no se evalúan.
      - Una sola consulta trae artículo, línea temática y conferencia; las
        versiones del PDF suman una más (sin importar cuántas filas haya).
    """

    permission_classes = [RequiereRolActivo]
    roles_permitidos = [Rol.Nombre.COMITE]
    # Solo para la documentación OpenAPI: indica el modelo sin consultar nada.
    # Los datos reales salen de get_queryset (filtrado por el jurado del token).
    queryset = Revision.objects.none()

    def get_queryset(self):
        return (
            Revision.objects.filter(revisor=self.request.user)
            .exclude(articulo__estado=Articulo.Estado.DESHABILITADO)
            .select_related("articulo__linea_tematica", "articulo__conferencia")
            .prefetch_related("articulo__versiones")
        )


class MisAsignacionesView(RevisionesDelJuradoMixin, generics.ListAPIView):
    """
    GET /api/revisiones/mis-asignaciones/   (HU-27.1a y HU-27.1b)

    Bandeja del jurado: los artículos que le asignaron para evaluar, con
    título, línea temática, estado de su revisión, fecha límite y enlace
    firmado del PDF vigente.

    Filtros: ?estado=PENDIENTE o ?estado=COMPLETADA (pestañas de la bandeja).
    Orden: primero las pendientes; luego, las más recientes.
    Paginación estándar: ?page=2&page_size=20.

    Todos los enlaces de la página se firman en UNA sola llamada a Supabase
    (HU-24.1b): así se cumple el límite de 1,5 segundos (criterio 3). Si
    Supabase no responde, la bandeja sale igual con "url_pdf": null.

    Respuestas:
      - 200 OK:           {"count", "next", "previous", "results": [...]}
      - 400 Bad Request:  ?estado con un valor que no existe.
      - 401 Unauthorized: no se envió un token válido.
      - 403 Forbidden:    el rol activo no es COMITE.
    """

    serializer_class = RevisionBandejaSerializer
    pagination_class = PaginacionEstandar
    filter_backends = [DjangoFilterBackend]
    filterset_class = RevisionFilter

    def get_queryset(self):
        # Pendientes primero (0), completadas después (1); dentro de cada
        # grupo, la asignación más reciente arriba.
        pendientes_primero = Case(
            When(estado=Revision.Estado.PENDIENTE, then=Value(0)),
            default=Value(1),
            output_field=IntegerField(),
        )
        return super().get_queryset().order_by(pendientes_primero, "-fecha_asignacion", "-id")

    def list(self, request, *args, **kwargs):
        # Paso 1: filtrar y paginar (400 si ?estado no es válido).
        pagina = self.paginate_queryset(self.filter_queryset(self.get_queryset()))

        # Paso 2: firmar en UNA llamada los PDF vigentes de esta página.
        rutas = [v.ruta_pdf for v in (ultima_version(r.articulo) for r in pagina) if v]
        try:
            urls = crear_urls_firmadas_pdf(rutas)
        except Exception:
            logger.exception("No se pudieron firmar los PDF de la bandeja del jurado %s.", request.user.id)
            urls = {}

        # Paso 3: responder con el formato de paginación estándar.
        serializer = self.get_serializer(pagina, many=True, context={**self.get_serializer_context(), "urls": urls})
        return self.get_paginated_response(serializer.data)


class RevisionDetalleView(RevisionesDelJuradoMixin, generics.RetrieveAPIView):
    """
    GET /api/revisiones/{id}/   (HU-27 y formulario de la HU-28)

    Una revisión del jurado del token: los datos de la bandeja, más el
    resumen del artículo, la rúbrica que debe calificar y lo que ya entregó.

    Respuestas:
      - 200 OK:           la revisión.
      - 401 Unauthorized: no se envió un token válido.
      - 403 Forbidden:    el rol activo no es COMITE.
      - 404 Not Found:    la revisión no existe o es de otro jurado (CP-23).
    """

    serializer_class = RevisionDetalleSerializer

    def get_queryset(self):
        return super().get_queryset().prefetch_related(
            "articulo__conferencia__criterios", "calificaciones"
        )

    def retrieve(self, request, *args, **kwargs):
        revision = self.get_object()

        # El PDF vigente con su enlace firmado. Si Supabase falla, sale sin enlace.
        version = ultima_version(revision.articulo)
        urls = {}
        if version:
            try:
                urls = {version.ruta_pdf: crear_url_firmada_pdf(version.ruta_pdf)}
            except Exception:
                logger.exception("No se pudo firmar el PDF de la revisión %s.", revision.id)

        serializer = self.get_serializer(revision, context={**self.get_serializer_context(), "urls": urls})
        return Response(serializer.data)


# ===========================================================================
# HU-28: REGISTRO DE LA EVALUACIÓN
# ===========================================================================
class RegistrarEvaluacionView(APIView):
    """
    POST /api/revisiones/{id}/evaluar/   (HU-28.1a, 28.1b y 28.1c)

    El jurado entrega su evaluación: un puntaje por cada criterio de la
    rúbrica, comentarios para el autor y su decisión.

    Entrada (JSON):
      {"calificaciones": [{"criterio": 1, "puntaje": 18}, {"criterio": 2, "puntaje": 27}],
       "comentarios": "Retroalimentación para el autor.",
       "decision": "ACEPTADO"}

    Solo POST: una evaluación entregada no se modifica (cambiaría el
    veredicto de la HU-29), así que no hay PUT.

    Quién puede usarlo: el jurado asignado, con el rol activo COMITE.

    Respuestas:
      - 200 OK:           la revisión COMPLETADA, con sus puntajes, el total y
                          "veredicto": el conteo de evaluaciones y, con la
                          tercera, la mayoría (HU-29):
                            {"listo_para_veredicto": true, "evaluaciones_completadas": 3,
                             "evaluaciones_requeridas": 3, "aceptaciones": 2,
                             "veredicto": "APROBADO", "estado_articulo": "APROBADO"}
      - 400 Bad Request:  datos con formato inválido (error en el campo); o
                          la rúbrica incompleta, un criterio ajeno, un puntaje
                          mayor al máximo, la revisión ya completada, el
                          artículo fuera de revisión o el plazo vencido ("detail").
      - 401 Unauthorized: no se envió un token válido.
      - 403 Forbidden:    el rol activo no es COMITE.
      - 404 Not Found:    la revisión no existe o es de otro jurado.
    """

    permission_classes = [RequiereRolActivo]
    roles_permitidos = [Rol.Nombre.COMITE]

    @extend_schema(request=RegistrarEvaluacionSerializer, responses=OBJETO)
    def post(self, request, pk):
        # Paso 1: forma de los datos (400 por campo).
        serializer = RegistrarEvaluacionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        # Paso 2: reglas de la revisión, del plazo y de la rúbrica (400 o 404).
        resultado = registrar_evaluacion(pk, request.user, serializer.validated_data)
        return Response(resultado, status=status.HTTP_200_OK)


# ===========================================================================
# HU-31 Y HU-33: AVALES DE PRESENTACIÓN Y DE PUBLICACIÓN
# ===========================================================================
class AvalView(APIView):
    """
    Base de los dos avales: GET para revisar los documentos y POST para avalar.

    Cada fase define su "tipo" (PRESENTACION o PUBLICACION). Las reglas de
    cada una (estado, PDF que se revisa, mayoría) están en revisiones/aval.py.

    Quién puede usarlo: SOLO los 3 jurados que evaluaron el artículo, con el
    rol activo COMITE. El autor, otro miembro del Comité o el Administrador
    reciben 403.

    GET: lo que el jurado necesita para decidir:
      {"articulo": {"id", "titulo", "estado", "estado_nombre"},
       "fase": "PUBLICACION",
       "documentos": {"version": 4, "tipo": "FINAL", "fecha_subida": "...",
                      "pdf": {"nombre", "tamano_bytes", "url", "vence_en_segundos"},
                      "copyright": {... igual ...} o null},
       "mi_aval": null o {"id", "tipo", "decision", "comentarios", "fecha"},
       "conteo": {"otorgados", "denegados", "registrados", "jurados", "mayoria_requerida"}}
      "documentos" es null si el autor aún no ha subido el PDF de la fase.
      Los enlaces son firmados y vencen a los 15 minutos; si Supabase no
      responde, salen con "url": null y el error queda en el log.

    POST (JSON): {"decision": "OTORGADO" | "DENEGADO", "comentarios": "..."}
      Con 2 de 3 avales otorgados, el artículo avanza de estado; con 2 de 3
      denegados, pasa a NO_SELECCIONADO (HU-34). El cambio queda en el
      historial de estados.

    Respuestas:
      - 200 OK:           GET: los documentos, el aval del jurado y el conteo.
      - 201 Created:      POST: el aval, el estado del artículo y el conteo.
      - 400 Bad Request:  POST: decisión inválida o comentarios vacíos (error
                          en el campo); o el artículo no está en el estado de
                          la fase, falta el PDF o el jurado ya registró su
                          aval ("detail").
      - 401 Unauthorized: no se envió un token válido.
      - 403 Forbidden:    el rol activo no es COMITE, o no es jurado de este artículo.
      - 404 Not Found:    no existe un artículo con ese id.
    """

    tipo = None  # lo define cada fase
    permission_classes = [RequiereRolActivo]
    roles_permitidos = [Rol.Nombre.COMITE]

    @extend_schema(responses=OBJETO)
    def get(self, request, pk):
        # Paso 1: 404 o 403.
        revision = revision_del_jurado(pk, request.user)
        articulo = revision.articulo

        # Paso 2: el PDF vigente de la fase con sus enlaces, el aval del jurado y el conteo.
        version = version_para_aval(articulo, self.tipo)
        return Response({
            "articulo": {
                "id": articulo.id,
                "titulo": articulo.titulo,
                "estado": articulo.estado,
                "estado_nombre": articulo.get_estado_display(),
            },
            "fase": self.tipo,
            "documentos": documentos_firmados(version),
            "mi_aval": aval_a_dict(revision.avales.filter(tipo=self.tipo).first()),
            "conteo": conteo_de_avales(articulo, self.tipo),
        })

    @extend_schema(request=RegistrarAvalSerializer, responses={201: OBJETO})
    def post(self, request, pk):
        # Paso 1: 404 o 403 antes de mirar los datos.
        revision_del_jurado(pk, request.user)

        # Paso 2: forma de los datos (400 por campo).
        serializer = RegistrarAvalSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        # Paso 3: estado, PDF, aval único y mayoría (400), bajo bloqueo.
        resultado = registrar_aval(pk, request.user, self.tipo, serializer.validated_data)
        return Response(resultado, status=status.HTTP_201_CREATED)


def documentos_firmados(version):
    """
    Los PDF de la versión con enlaces firmados y temporales, o None si no hay versión.

    El PDF y el copyright (si la versión lo tiene) se firman en UNA sola
    llamada a Supabase. La ruta del bucket nunca sale en la respuesta.
    """
    if version is None:
        return None

    rutas = [version.ruta_pdf] + ([version.ruta_copyright] if version.ruta_copyright else [])
    try:
        urls = crear_urls_firmadas_pdf(rutas)
    except Exception:
        logger.exception("No se pudieron firmar los documentos del artículo %s.", version.articulo_id)
        urls = {}

    def archivo(ruta, nombre, tamano):
        url = urls.get(ruta)
        return {
            "nombre": nombre,
            "tamano_bytes": tamano,
            "url": url,
            "vence_en_segundos": VIGENCIA_URL_FIRMADA_SEGUNDOS if url else None,
        }

    return {
        "version": version.numero,
        "tipo": version.tipo,
        "fecha_subida": timezone.localtime(version.fecha_subida),
        "pdf": archivo(version.ruta_pdf, version.nombre_archivo, version.tamano_bytes),
        "copyright": (
            archivo(version.ruta_copyright, version.nombre_copyright, version.tamano_copyright_bytes)
            if version.ruta_copyright else None
        ),
    }


class AvalPresentacionView(AvalView):
    """
    GET y POST /api/articulos/{id}/aval-presentacion/   (HU-31)

    Los jurados revisan la versión CORRECCION (HU-30) de un artículo APROBADO.
    Con 2 de 3 avales otorgados, pasa a CON_AVAL_PRESENTACION.
    Ver AvalView para el formato y las respuestas.
    """

    tipo = Aval.Tipo.PRESENTACION


class AvalPublicacionView(AvalView):
    """
    GET y POST /api/articulos/{id}/aval-publicacion/   (HU-33)

    Los jurados revisan la versión FINAL y el formato de copyright (HU-32) de
    un artículo CON_AVAL_PRESENTACION (criterio 1). Con 2 de 3 avales
    otorgados, pasa a CON_AVAL_PUBLICACION (criterio 2); el GET entrega los
    dos PDF con enlaces firmados y temporales (criterio 3).
    Ver AvalView para el formato y las respuestas.
    """

    tipo = Aval.Tipo.PUBLICACION

# ===========================================================================
# HU-34: CIERRE DE ARTÍCULOS NO SELECCIONADOS
# ===========================================================================
class EvaluarNoSeleccionadosView(APIView):
    """
    POST /api/revisiones/evaluar-no-seleccionados/   (HU-34)

    Pasa a NO_SELECCIONADO, en TODAS las ediciones, los artículos cuyo plazo
    ya venció sin la entrega que les tocaba:
      - APROBADO sin versión corregida después de limite_correccion;
      - CON_AVAL_PRESENTACION sin versión final después de limite_version_final.
    Es lo mismo que hace el comando "python manage.py cerrar_plazos", que corre
    solo en el servidor; este endpoint permite que el Comité lo ejecute en el
    momento. Queda en el historial con el motivo y con el usuario que lo pidió.

    El cierre por 2 de 3 avales denegados no se hace aquí: ocurre en el
    instante en que se registra el segundo aval denegado (revisiones/aval.py).

    No recibe datos. Se puede ejecutar las veces que sea: un artículo ya
    cerrado no se vuelve a cerrar.

    Requiere rol activo COMITE.

    Respuestas:
      - 200 OK: {"candidatos": 3,
                 "no_seleccionados": [{"id", "titulo", "estado_anterior", "motivo"}]}
      - 401 Unauthorized: no se envió un token válido.
      - 403 Forbidden:    el rol activo no es COMITE.
    """

    permission_classes = [RequiereRolActivo]
    roles_permitidos = [Rol.Nombre.COMITE]

    @extend_schema(request=None, responses=OBJETO)
    def post(self, request):
        return Response(cerrar_plazos_vencidos(usuario=request.user), status=status.HTTP_200_OK)