"""
Vistas (endpoints) del proceso de revisión y arbitraje.

Cada vista solo recibe la petición, revisa permisos y responde. Las reglas
de negocio están en asignacion.py y reglas.py, para poder probarlas y
reutilizarlas sin pasar por HTTP.
"""

from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework import generics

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
from .serializers import AsignacionManualSerializer
from .models import Revision
from .serializers import AsignacionRevisionSerializer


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

class MisAsignacionesRevisionView(generics.ListAPIView):
    """
    GET /api/revisiones/mis-asignaciones/   (HU-27.1 y HU-27.2)

    Lista exclusivamente los artículos asignados para revisión al miembro del
    Comité Científico autenticado:
    - Exige rol activo COMITE mediante RequiereRolActivo (X-Rol-Activo: COMITE).
    - Filtra estrictamente por revisor_id = request.user.id.
    - Optimiza consultas con select_related y prefetch_related (<= 1.5s).
    """

    serializer_class = AsignacionRevisionSerializer
    permission_classes = [RequiereRolActivo]
    roles_permitidos = [Rol.Nombre.COMITE]
    pagination_class = PaginacionEstandar

    def get_queryset(self):
        return (
            Revision.objects.filter(revisor_id=self.request.user.id)
            .select_related(
                "articulo",
                "articulo__linea_tematica",
                "articulo__conferencia",
            )
            .prefetch_related("articulo__versiones")
            .order_by("-fecha_asignacion", "id")
        )