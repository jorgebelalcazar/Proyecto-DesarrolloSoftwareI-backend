"""
Cálculo de los indicadores de los dashboards (HU-41 a HU-43).

Cada rol tiene su función, y todas siguen las mismas reglas:
  - Las cuentas las hace PostgreSQL (Count, annotate), no Python: así el
    número de consultas es fijo, haya 10 o 10 000 registros (<= 1.5 s).
  - Las categorías sin datos también aparecen, con total 0, para que las
    gráficas de ApexCharts siempre muestren todas las barras y porciones.
  - Las fechas se agrupan en la hora de Colombia (TIME_ZONE en settings.py).

Este archivo no tiene modelos propios: lee los de usuarios, conferencias y
artículos.
"""

from datetime import date, datetime

from django.db.models import Count, Q
from django.db.models.functions import TruncMonth
from django.utils import timezone

from articulos.models import Articulo
from conferencias.models import Conferencia
from usuarios.models import Rol, Usuario

# Meses de la gráfica de actividad, contando el mes actual.
MESES_ACTIVIDAD = 6


def meses_recientes(cantidad=MESES_ACTIVIDAD):
    """
    Primer día de los últimos "cantidad" meses, del más antiguo al actual.

    Ejemplo, en diciembre de 2026: [2026-07-01, ..., 2026-12-01].
    """
    hoy = timezone.localdate()
    meses = []
    anio, mes = hoy.year, hoy.month
    for _ in range(cantidad):
        meses.append(date(anio, mes, 1))
        anio, mes = (anio, mes - 1) if mes > 1 else (anio - 1, 12)
    return list(reversed(meses))


def conteo_por_mes(queryset, campo_fecha, desde):
    """
    {date(primer día del mes): total} de los registros desde "desde", en una
    sola consulta. TruncMonth agrupa en la hora de Colombia.
    """
    inicio = timezone.make_aware(datetime.combine(desde, datetime.min.time()))
    filas = (
        queryset.filter(**{f"{campo_fecha}__gte": inicio})
        .annotate(mes=TruncMonth(campo_fecha))
        .values("mes")
        .annotate(total=Count("id"))
    )
    return {timezone.localtime(fila["mes"]).date(): fila["total"] for fila in filas}


def metricas_admin(conferencia=None):
    """
    Indicadores del dashboard del Administrador (HU-41.1a).

    Los usuarios son de toda la plataforma (no pertenecen a una edición). Los
    artículos son de la edición indicada o, si no se indica, de todas.

    Devuelve:
      {"kpis": {"usuarios_totales", "usuarios_activos", "usuarios_inactivos",
                "conferencias", "articulos"},
       "usuarios_por_rol": [{"rol", "etiqueta", "total", "activos"}, ...],
       "articulos_por_estado": [{"estado", "etiqueta", "total"}, ...],
       "actividad_mensual": [{"mes": "2026-12", "usuarios_registrados",
                              "articulos_postulados"}, ...]}
    """
    # Consulta 1: total, activos e inactivos de una sola vez.
    usuarios = Usuario.objects.aggregate(
        totales=Count("id"),
        activos=Count("id", filter=Q(activo=True)),
    )

    # Consulta 2: usuarios por rol. Un usuario con dos roles cuenta en ambos.
    por_rol = {
        fila["nombre"]: fila
        for fila in Rol.objects.annotate(
            total=Count("usuarios", distinct=True),
            activos=Count("usuarios", filter=Q(usuarios__activo=True), distinct=True),
        ).values("nombre", "total", "activos")
    }

    # Consulta 3: artículos por estado (de la edición, si se indicó).
    articulos = Articulo.objects.all()
    if conferencia is not None:
        articulos = articulos.filter(conferencia=conferencia)
    por_estado = dict(articulos.values_list("estado").annotate(total=Count("id")))

    # Consultas 4 y 5: actividad de los últimos meses.
    meses = meses_recientes()
    registrados = conteo_por_mes(Usuario.objects.all(), "fecha_registro", meses[0])
    postulados = conteo_por_mes(articulos, "fecha_postulacion", meses[0])

    return {
        "kpis": {
            "usuarios_totales": usuarios["totales"],
            "usuarios_activos": usuarios["activos"],
            "usuarios_inactivos": usuarios["totales"] - usuarios["activos"],
            # Consulta 6.
            "conferencias": Conferencia.objects.count(),
            "articulos": sum(por_estado.values()),
        },
        "usuarios_por_rol": [
            {
                "rol": rol.value,
                "etiqueta": rol.label,
                "total": por_rol.get(rol.value, {}).get("total", 0),
                "activos": por_rol.get(rol.value, {}).get("activos", 0),
            }
            for rol in Rol.Nombre
        ],
        "articulos_por_estado": [
            {"estado": estado.value, "etiqueta": estado.label, "total": por_estado.get(estado.value, 0)}
            for estado in Articulo.Estado
        ],
        "actividad_mensual": [
            {
                "mes": mes.strftime("%Y-%m"),
                "usuarios_registrados": registrados.get(mes, 0),
                "articulos_postulados": postulados.get(mes, 0),
            }
            for mes in meses
        ],
    }