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
from core.models import LineaTematica
from revisiones.models import Revision
from revisiones.reglas import JURADOS_POR_ARTICULO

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


ESTADOS_ACEPTADOS = (
    Articulo.Estado.APROBADO,
    Articulo.Estado.CON_AVAL_PRESENTACION,
    Articulo.Estado.CON_AVAL_PUBLICACION,
)


def porcentaje(parte, total):
    """Porcentaje redondeado a 2 decimales; devuelve 0.0 si el total es 0."""
    if not total:
        return 0.0
    return round((parte * 100) / total, 2)


def metricas_comite(conferencia=None):
    """
    Indicadores del dashboard del Comité Científico (HU-42.1a).

    Con "conferencia", todas las métricas corresponden solo a esa edición;
    sin ella, a toda la plataforma. Mantiene un número fijo de consultas
    (7 consultas en PostgreSQL con 3 jurados, independiente del volumen).

    Devuelve:
      {"kpis": {"articulos_totales", "en_revision", "aceptados", "rechazados",
                "tasa_aceptacion", "tasa_rechazo", "con_aval_agenda",
                "con_aval_publicacion", "revisiones_pendientes",
                "revisiones_completadas"},
       "articulos_por_linea": [{"id", "nombre", "total"}, ...],
       "articulos_por_estado": [{"estado", "etiqueta", "total"}, ...],
       "tasas": {"aceptados", "rechazados", "no_seleccionados", "evaluados",
                 "tasa_aceptacion", "tasa_rechazo"},
       "avales": {"pendientes_aval_presentacion", "solo_aval_presentacion",
                  "con_aval_publicacion", "con_aval_agenda",
                  "no_seleccionados"},
       "avance_evaluaciones": {"asignadas", "completadas", "pendientes",
                               "porcentaje_completadas",
                               "porcentaje_pendientes",
                               "por_articulo": [{"evaluaciones_completadas",
                                                 "etiqueta", "total"}, ...]}}
    """
    articulos = Articulo.objects.all()
    revisiones = Revision.objects.exclude(articulo__estado=Articulo.Estado.DESHABILITADO)
    filtro_linea = None
    if conferencia is not None:
        articulos = articulos.filter(conferencia=conferencia)
        revisiones = revisiones.filter(articulo__conferencia=conferencia)
        filtro_linea = Q(articulos__conferencia=conferencia)

    por_estado = dict(articulos.values_list("estado").annotate(total=Count("id")))

    por_linea = list(
        LineaTematica.objects.annotate(
            total=Count("articulos", filter=filtro_linea)
        )
        .order_by("nombre")
        .values("id", "nombre", "total")
    )

    totales_rev = revisiones.aggregate(
        asignadas=Count("id"),
        completadas=Count("id", filter=Q(estado=Revision.Estado.COMPLETADA)),
        pendientes=Count("id", filter=Q(estado=Revision.Estado.PENDIENTE)),
    )

    articulos_con_rev = articulos.exclude(estado=Articulo.Estado.DESHABILITADO).annotate(
        rev_completadas=Count(
            "revisiones",
            filter=Q(revisiones__estado=Revision.Estado.COMPLETADA),
        )
    )
    avance_articulos = {}
    for cantidad in range(JURADOS_POR_ARTICULO):
        avance_articulos[cantidad] = articulos_con_rev.filter(
            rev_completadas=cantidad
        ).count()
    avance_articulos[JURADOS_POR_ARTICULO] = articulos_con_rev.filter(
        rev_completadas__gte=JURADOS_POR_ARTICULO
    ).count()

    aceptados = sum(por_estado.get(estado.value, 0) for estado in ESTADOS_ACEPTADOS)
    rechazados = por_estado.get(Articulo.Estado.RECHAZADO.value, 0)
    no_seleccionados = por_estado.get(Articulo.Estado.NO_SELECCIONADO.value, 0)
    pendientes_aval_presentacion = por_estado.get(Articulo.Estado.APROBADO.value, 0)
    solo_aval_presentacion = por_estado.get(Articulo.Estado.CON_AVAL_PRESENTACION.value, 0)
    con_aval_publicacion = por_estado.get(Articulo.Estado.CON_AVAL_PUBLICACION.value, 0)
    con_aval_agenda = solo_aval_presentacion + con_aval_publicacion

    evaluados = aceptados + rechazados
    tasa_aceptacion = porcentaje(aceptados, evaluados)
    tasa_rechazo = porcentaje(rechazados, evaluados)

    asignadas = totales_rev["asignadas"]
    completadas = totales_rev["completadas"]
    pendientes = totales_rev["pendientes"]

    return {
        "kpis": {
            "articulos_totales": sum(por_estado.values()),
            "en_revision": por_estado.get(Articulo.Estado.EN_REVISION.value, 0),
            "aceptados": aceptados,
            "rechazados": rechazados,
            "tasa_aceptacion": tasa_aceptacion,
            "tasa_rechazo": tasa_rechazo,
            "con_aval_agenda": con_aval_agenda,
            "con_aval_publicacion": con_aval_publicacion,
            "revisiones_pendientes": pendientes,
            "revisiones_completadas": completadas,
        },
        "articulos_por_linea": por_linea,
        "articulos_por_estado": [
            {
                "estado": estado.value,
                "etiqueta": estado.label,
                "total": por_estado.get(estado.value, 0),
            }
            for estado in Articulo.Estado
        ],
        "tasas": {
            "aceptados": aceptados,
            "rechazados": rechazados,
            "no_seleccionados": no_seleccionados,
            "evaluados": evaluados,
            "tasa_aceptacion": tasa_aceptacion,
            "tasa_rechazo": tasa_rechazo,
        },
        "avales": {
            "pendientes_aval_presentacion": pendientes_aval_presentacion,
            "solo_aval_presentacion": solo_aval_presentacion,
            "con_aval_publicacion": con_aval_publicacion,
            "con_aval_agenda": con_aval_agenda,
            "no_seleccionados": no_seleccionados,
        },
        "avance_evaluaciones": {
            "asignadas": asignadas,
            "completadas": completadas,
            "pendientes": pendientes,
            "porcentaje_completadas": porcentaje(completadas, asignadas),
            "porcentaje_pendientes": porcentaje(pendientes, asignadas),
            "por_articulo": [
                {
                    "evaluaciones_completadas": cantidad,
                    "etiqueta": f"{cantidad} de {JURADOS_POR_ARTICULO} evaluaciones",
                    "total": avance_articulos[cantidad],
                }
                for cantidad in range(JURADOS_POR_ARTICULO + 1)
            ],
        },
    }