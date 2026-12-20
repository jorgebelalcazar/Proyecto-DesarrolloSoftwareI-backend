"""
Vistas (endpoints) de los dashboards.

  GET /api/dashboard/admin/   -> indicadores del Administrador (HU-41).

Todos aceptan ?conferencia=<id> para ver los datos de una edición (HU-44.1a).
"""

from rest_framework.exceptions import ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView
from django.db.models import Count
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import IsAuthenticated

from articulos.models import Articulo
from conferencias.models import Conferencia
from usuarios.models import Rol
from usuarios.permisos import RequiereRolActivo

from .metricas import metricas_admin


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

def _obtener_proxima_fecha_limite(conferencia):
    """
    Evalúa los límites de la conferencia vigente en orden cronológico
    y devuelve el próximo que aún no haya vencido, en hora local (Colombia).
    """
    ahora = timezone.now()
    hitos = [
        ("POSTULACION", "Cierre de postulación", getattr(conferencia, "limite_postulacion", None)),
        ("CORRECCION", "Entrega de versión corregida", getattr(conferencia, "limite_correccion", None)),
        ("VERSION_FINAL", "Entrega de versión final y copyright", getattr(conferencia, "limite_version_final", None)),
    ]

    futuros = []
    for codigo, etiqueta, fecha in hitos:
        if fecha and fecha >= ahora:
            futuros.append((fecha, codigo, etiqueta))

    if not futuros:
        return None

    futuros.sort(key=lambda x: x[0])
    fecha_utc, codigo, etiqueta = futuros[0]
    fecha_local = timezone.localtime(fecha_utc)
    delta = fecha_utc - ahora

    return {
        "tipo": codigo,
        "etiqueta": etiqueta,
        "fecha_limite": fecha_local.isoformat(),
        "fecha_formateada": fecha_local.strftime("%d/%m/%Y %H:%M"),
        "dias_restantes": delta.days,
        "horas_restantes": delta.seconds // 3600,
    }

class DashboardAutorView(APIView):
    """
    HU-43.1a [BE]: GET /api/dashboard/autor/
    Devuelve métricas personales del autor autenticado:
    - Totales propios por estado (estrictamente autor_responsable_id = request.user.id).
    - Conteo de avales recibidos (presentación y publicación).
    - Próxima fecha límite activa de la conferencia vigente en hora Colombia.
    """

    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = request.user
        conferencia = Conferencia.objects.vigente()

        # Aislamiento estricto: únicamente artículos del usuario autenticado
        qs = Articulo.objects.filter(autor_responsable_id=user.id)
        if conferencia is not None:
            qs = qs.filter(conferencia=conferencia)

        agregados = qs.values("estado").annotate(total=Count("id"))
        conteo_raw = {item["estado"]: item["total"] for item in agregados}

        # Garantiza que todos los estados aparezcan en la respuesta (con 0 si no hay)
        por_estado = {
            estado.value: conteo_raw.get(estado.value, 0)
            for estado in Articulo.Estado
        }
        total_articulos = sum(por_estado.values())

        avales_presentacion = (
            por_estado.get(Articulo.Estado.CON_AVAL_PRESENTACION, 0)
            + por_estado.get(Articulo.Estado.CON_AVAL_PUBLICACION, 0)
        )
        avales_publicacion = por_estado.get(Articulo.Estado.CON_AVAL_PUBLICACION, 0)

        proxima_fecha = _obtener_proxima_fecha_limite(conferencia) if conferencia else None

        return Response(
            {
                "conferencia_id": conferencia.id if conferencia else None,
                "conferencia_nombre": conferencia.nombre if conferencia else None,
                "total_articulos": total_articulos,
                "por_estado": por_estado,
                "avales": {
                    "con_aval_presentacion": avales_presentacion,
                    "con_aval_publicacion": avales_publicacion,
                },
                "proxima_fecha_limite": proxima_fecha,
                # Formato directo para react-apexcharts (distribución personal)
                "grafico_estados": {
                    "labels": [estado.label for estado in Articulo.Estado],
                    "series": [por_estado[estado.value] for estado in Articulo.Estado],
                },
            },
            status=status.HTTP_200_OK,
        )