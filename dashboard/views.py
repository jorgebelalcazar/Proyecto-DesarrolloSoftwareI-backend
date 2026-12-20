"""
Vistas (endpoints) de los dashboards.

  GET /api/dashboard/admin/   -> indicadores del Administrador (HU-41).

Todos aceptan ?conferencia=<id> para ver los datos de una edición (HU-44.1a).
"""

from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from conferencias.models import Conferencia
from usuarios.models import Rol
from usuarios.permisos import RequiereRolActivo

from .metricas import metricas_admin, metricas_comite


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


class DashboardAdminView(APIView):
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

    permission_classes = [RequiereRolActivo]
    roles_permitidos = [Rol.Nombre.ADMIN]

    def get(self, request):
        conferencia = conferencia_del_filtro(request)
        datos = metricas_admin(conferencia)
        datos_conferencia = (
            {"id": conferencia.id, "nombre": conferencia.nombre} if conferencia else None
        )
        return Response({"conferencia": datos_conferencia, **datos})

class DashboardComiteView(APIView):
    """
    GET /api/dashboard/comite/   (HU-42.1a)

    Indicadores científicos y de arbitraje para las tarjetas KPI y las
    gráficas de ApexCharts (ver metricas.metricas_comite): barras por las
    5 líneas temáticas, dona por estado, tasas de aceptación/rechazo, avales
    y progreso de evaluaciones pendientes vs completadas.

    Con ?conferencia=<id> filtra todas las métricas a esa edición; sin él,
    considera todas las ediciones.

    Requiere:
    - Token JWT en el encabezado Authorization.
    - Rol activo COMITE.

    Respuestas:
    - 200 OK:           los indicadores (número fijo de consultas, <= 1.5 s).
    - 400 Bad Request:  ?conferencia= no es una edición que exista.
    - 401 Unauthorized: no se envió un token válido.
    - 403 Forbidden:    el rol activo no es COMITE.
    """

    permission_classes = [RequiereRolActivo]
    roles_permitidos = [Rol.Nombre.COMITE]

    def get(self, request):
        conferencia = conferencia_del_filtro(request)
        datos = metricas_comite(conferencia)
        datos_conferencia = (
            {"id": conferencia.id, "nombre": conferencia.nombre} if conferencia else None
        )
        return Response({"conferencia": datos_conferencia, **datos})