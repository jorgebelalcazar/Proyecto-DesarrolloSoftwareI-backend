"""
Vistas (endpoints) del proceso de revisión y arbitraje.

Cada vista solo recibe la petición, revisa permisos y responde. Las reglas
de negocio están en asignacion.py, evaluacion.py y reglas.py, para poder
probarlas y reutilizarlas sin pasar por HTTP.
"""

import logging

from django.db.models import Case, IntegerField, Value, When
from django.shortcuts import get_object_or_404
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import generics, status
from rest_framework.response import Response
from rest_framework.views import APIView

from articulos.almacenamiento import crear_url_firmada_pdf, crear_urls_firmadas_pdf
from articulos.models import Articulo
from conferencias.models import Conferencia
from core.paginacion import PaginacionEstandar
from usuarios.models import Rol
from usuarios.permisos import RequiereRolActivo

from .asignacion import (
    asignar_jurados_automaticamente,
    asignar_jurados_manualmente,
    datos_asignacion_manual,
)
from .evaluacion import registrar_evaluacion
from .aval import registrar_aval, revision_del_jurado
from .evaluacion import registrar_evaluacion
from .filters import RevisionFilter
from .models import Aval, Revision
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

    def get(self, request, pk):
        articulo = get_object_or_404(
            Articulo.objects.select_related("autor_responsable", "linea_tematica"), pk=pk
        )
        return Response(datos_asignacion_manual(articulo))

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

    def post(self, request, pk):
        # Paso 1: forma de los datos (400 por campo).
        serializer = RegistrarEvaluacionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        # Paso 2: reglas de la revisión, del plazo y de la rúbrica (400 o 404).
        resultado = registrar_evaluacion(pk, request.user, serializer.validated_data)
        return Response(resultado, status=status.HTTP_200_OK)


# ===========================================================================
# HU-31: AVAL DE PRESENTACIÓN
# ===========================================================================
class AvalPresentacionView(APIView):
    """
    POST /api/articulos/{id}/aval-presentacion/   (HU-31.1a y HU-31.1b)

    Uno de los 3 jurados que evaluaron el artículo revisa la versión
    corregida (HU-30) y registra su aval para la presentación.

    Entrada (JSON):
      {"decision": "OTORGADO" | "DENEGADO", "comentarios": "..."}

    Con 2 de 3 avales otorgados, el artículo pasa a CON_AVAL_PRESENTACION;
    con 2 de 3 denegados, a NO_SELECCIONADO (HU-34). Las reglas están en
    revisiones/aval.py.

    Quién puede usarlo: los jurados del artículo, con el rol activo COMITE.

    Respuestas:
      - 201 Created:      el aval, el estado del artículo y el conteo:
          {"aval": {...}, "articulo": {"id", "estado", "estado_nombre"},
           "conteo": {"otorgados", "denegados", "registrados", "jurados", "mayoria_requerida"}}
      - 400 Bad Request:  decisión inválida o comentarios vacíos (error en el
                          campo); o el artículo no está APROBADO, la fase ya
                          terminó, falta la versión corregida o el jurado ya
                          registró su aval ("detail").
      - 401 Unauthorized: no se envió un token válido.
      - 403 Forbidden:    el rol activo no es COMITE, o no es jurado de este artículo.
      - 404 Not Found:    no existe un artículo con ese id.
    """

    permission_classes = [RequiereRolActivo]
    roles_permitidos = [Rol.Nombre.COMITE]

    def post(self, request, pk):
        # Paso 1: 404 o 403 antes de mirar los datos.
        revision_del_jurado(pk, request.user)

        # Paso 2: forma de los datos (400 por campo).
        serializer = RegistrarAvalSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        # Paso 3: estado, PDF, aval único y mayoría (400), bajo bloqueo.
        resultado = registrar_aval(pk, request.user, Aval.Tipo.PRESENTACION, serializer.validated_data)
        return Response(resultado, status=status.HTTP_201_CREATED)