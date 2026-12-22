"""
Vistas (endpoints) de los dashboards.

  GET /api/dashboard/admin/    -> indicadores del Administrador (HU-41).
  GET /api/dashboard/comite/   -> indicadores del Comité Científico (HU-42).
  GET /api/dashboard/autor/    -> indicadores del Autor (HU-43).

Todos aceptan ?conferencia=<id> para ver los datos de una edición (HU-44.1a).
"""

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from core.openapi import OBJETO
from conferencias.models import Conferencia
from usuarios.models import Rol
from usuarios.permisos import RequiereRolActivo

from .metricas import metricas_admin, metricas_autor, metricas_comite


def conferencia_del_filtro(request):
    """
    Edición pedida en ?conferencia=<id>, o None si no se pidió ninguna.

    Un valor que no es un número o una edición que no existe responde 400,
    igual que los demás filtros del proyecto.
    """
    valor = request.query_params.get("conferencia")
    if valor is None:
        return None
    try:
        return Conferencia.objects.get(pk=int(valor))
    except (ValueError, Conferencia.DoesNotExist):
        raise ValidationError({"conferencia": ["No existe una edición con ese id."]})


class DashboardBaseView(APIView):
    """
    Base de los dashboards: aplica el permiso por rol, lee ?conferencia= y
    arma la respuesta {"conferencia": null | {"id", "nombre"}, **metricas}.

    Cada dashboard solo define roles_permitidos y el método metricas().
    """

    permission_classes = [RequiereRolActivo]
    roles_permitidos = []

    def metricas(self, request, conferencia):
        """Indicadores del rol. Cada dashboard lo implementa."""
        raise NotImplementedError

    @extend_schema(
        parameters=[
            OpenApiParameter(
                "conferencia", OpenApiTypes.INT,
                description="Id de la edición. Sin este parámetro se incluyen todas las ediciones.",
            )
        ],
        responses=OBJETO,
    )
    def get(self, request):
        conferencia = conferencia_del_filtro(request)
        datos_conferencia = (
            {"id": conferencia.id, "nombre": conferencia.nombre} if conferencia else None
        )
        return Response({"conferencia": datos_conferencia, **self.metricas(request, conferencia)})


class DashboardAdminView(DashboardBaseView):
    """
    GET /api/dashboard/admin/   (HU-41.1a)

    Indicadores del Administrador para las tarjetas KPI y las gráficas de
    ApexCharts (ver metricas.metricas_admin):

      {"conferencia": null | {"id": 3, "nombre": "Nexo 2027"},
       "kpis": {"usuarios_totales": 120, "usuarios_activos": 115,
                "usuarios_inactivos": 5, "conferencias": 2, "articulos": 48},
       "usuarios_por_rol": [{"rol": "ADMIN", "etiqueta": "Administrador",
                             "total": 2, "activos": 2}, ...],
       "articulos_por_estado": [{"estado": "POSTULADO", "etiqueta": "Postulado",
                                 "total": 10}, ...],
       "actividad_mensual": [{"mes": "2026-12", "usuarios_registrados": 8,
                              "articulos_postulados": 3}, ...]}

    Con ?conferencia=<id>, los artículos son solo de esa edición; sin él, de
    todas. Los usuarios siempre son de toda la plataforma.

    Requiere:
      - Token JWT en el encabezado Authorization.
      - Rol activo ADMIN (HU-41, criterio 2).

    Respuestas:
      - 200 OK:           los indicadores (número fijo de consultas, <= 1.5 s).
      - 400 Bad Request:  ?conferencia= no es una edición que exista.
      - 401 Unauthorized: no se envió un token válido.
      - 403 Forbidden:    el rol activo no es ADMIN (CP-38b).
    """

    roles_permitidos = [Rol.Nombre.ADMIN]

    def metricas(self, request, conferencia):
        return metricas_admin(conferencia)


class DashboardComiteView(DashboardBaseView):
    """
    GET /api/dashboard/comite/   (HU-42.1a)

    Indicadores de arbitraje para las tarjetas KPI y las gráficas de
    ApexCharts (ver metricas.metricas_comite): barras por las 5 líneas
    temáticas, dona por estado, tasas de aceptación y rechazo (desde
    HISTORIAL_ESTADO), avales y avance de las 3 evaluaciones por artículo.

    Con ?conferencia=<id>, todas las cifras son de esa edición; sin él, de todas.

    Requiere:
      - Token JWT en el encabezado Authorization.
      - Rol activo COMITE.

    Respuestas:
      - 200 OK:           los indicadores (número fijo de consultas, <= 1.5 s).
      - 400 Bad Request:  ?conferencia= no es una edición que exista.
      - 401 Unauthorized: no se envió un token válido.
      - 403 Forbidden:    el rol activo no es COMITE.
    """

    roles_permitidos = [Rol.Nombre.COMITE]

    def metricas(self, request, conferencia):
        return metricas_comite(conferencia)


class DashboardAutorView(DashboardBaseView):
    """
    GET /api/dashboard/autor/   (HU-43.1a)

    Indicadores de los artículos propios del Autor para las tarjetas KPI, el
    banner de la próxima fecha límite y el gráfico personal de ApexCharts
    (ver metricas.metricas_autor).

    Privacidad (criterio 1, CP-40a): solo cuenta los artículos con
    autor_responsable = request.user. No recibe un id de usuario: nadie
    puede pedir las cifras de otro autor.

    Con ?conferencia=<id>, los artículos y el plazo son de esa edición. Sin
    él, los artículos son de todas y el plazo es de la edición vigente.

    Requiere:
      - Token JWT en el encabezado Authorization.
      - Rol activo AUTOR.

    Respuestas:
      - 200 OK:           los indicadores (número fijo de consultas, <= 1.5 s).
      - 400 Bad Request:  ?conferencia= no es una edición que exista.
      - 401 Unauthorized: no se envió un token válido.
      - 403 Forbidden:    el rol activo no es AUTOR.
    """

    roles_permitidos = [Rol.Nombre.AUTOR]

    def metricas(self, request, conferencia):
        return metricas_autor(request.user, conferencia)