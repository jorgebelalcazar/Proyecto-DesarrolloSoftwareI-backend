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

from articulos.models import Articulo, HistorialEstado
from conferencias.models import Conferencia
from core.models import LineaTematica
from revisiones.models import Revision
from revisiones.reglas import JURADOS_POR_ARTICULO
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


# Estados con aval para la agenda: los mismos que programa la HU-36.
# CON_AVAL_PUBLICACION es la fase siguiente: ya tuvo el aval para presentación.
ESTADOS_CON_AVAL_AGENDA = (
    Articulo.Estado.CON_AVAL_PRESENTACION,
    Articulo.Estado.CON_AVAL_PUBLICACION,
)


def porcentaje(parte, total):
    """Porcentaje con 2 decimales. Devuelve 0.0 si el total es 0 (sin dividir por cero)."""
    if not total:
        return 0.0
    return round(parte * 100 / total, 2)


def veredictos_de_los_jurados(articulos):
    """
    Artículos aceptados y rechazados por los jurados, según HISTORIAL_ESTADO.

    El veredicto (HU-29) deja en el historial el paso a APROBADO o a RECHAZADO,
    y el historial nunca se edita ni se borra. Por eso la tasa se calcula ahí y
    no con el estado actual: un artículo aprobado que después quedó
    NO_SELECCIONADO (HU-34) o fue deshabilitado (HU-21) sigue habiendo sido
    aceptado por los jurados (CP-39b).

    Una sola consulta. distinct=True cuenta cada artículo una vez.
    """
    return HistorialEstado.objects.filter(articulo__in=articulos).aggregate(
        aceptados=Count(
            "articulo", filter=Q(estado_nuevo=Articulo.Estado.APROBADO), distinct=True
        ),
        rechazados=Count(
            "articulo", filter=Q(estado_nuevo=Articulo.Estado.RECHAZADO), distinct=True
        ),
    )


def avance_por_articulo(articulos):
    """
    {evaluaciones completadas: artículos} de los artículos en arbitraje, en una
    sola consulta. Ejemplo con 3 jurados: {0: 1, 1: 0, 2: 1, 3: 5}.

    En arbitraje = no deshabilitado y con al menos un jurado asignado: un
    artículo POSTULADO todavía no tiene evaluaciones que avanzar.
    """
    en_arbitraje = (
        articulos.exclude(estado=Articulo.Estado.DESHABILITADO)
        .annotate(
            asignadas=Count("revisiones"),
            completadas=Count(
                "revisiones", filter=Q(revisiones__estado=Revision.Estado.COMPLETADA)
            ),
        )
        .filter(asignadas__gt=0)
    )
    conteos = {
        f"con_{cantidad}": Count("id", filter=Q(completadas=cantidad))
        for cantidad in range(JURADOS_POR_ARTICULO)
    }
    # La última barra ("3 de 3") también recoge cualquier caso con más.
    conteos[f"con_{JURADOS_POR_ARTICULO}"] = Count(
        "id", filter=Q(completadas__gte=JURADOS_POR_ARTICULO)
    )
    totales = en_arbitraje.aggregate(**conteos)
    return {cantidad: totales[f"con_{cantidad}"] for cantidad in range(JURADOS_POR_ARTICULO + 1)}


def metricas_comite(conferencia=None):
    """
    Indicadores del dashboard del Comité Científico (HU-42.1a).

    Con "conferencia", todas las cifras son de esa edición; sin ella, de todas.
    Son 5 consultas fijas, haya los artículos que haya (<= 1.5 s).

    Devuelve:
      {"kpis": {"articulos_totales", "en_revision", "aceptados", "rechazados",
                "tasa_aceptacion", "tasa_rechazo", "con_aval_agenda",
                "con_aval_publicacion", "revisiones_pendientes",
                "revisiones_completadas"},
       "articulos_por_linea": [{"id", "nombre", "total"}, ...],      (las 5)
       "articulos_por_estado": [{"estado", "etiqueta", "total"}, ...], (los 8)
       "tasas": {"aceptados", "rechazados", "evaluados",
                 "tasa_aceptacion", "tasa_rechazo"},
       "avales": {"pendientes_aval_presentacion", "solo_aval_presentacion",
                  "con_aval_publicacion", "con_aval_agenda", "no_seleccionados"},
       "avance_evaluaciones": {"asignadas", "completadas", "pendientes",
                               "porcentaje_completadas", "porcentaje_pendientes",
                               "por_articulo": [{"evaluaciones_completadas",
                                                 "etiqueta", "total"}, ...]}}
    """
    articulos = Articulo.objects.all()
    # Las revisiones de un artículo deshabilitado ya no se van a hacer.
    revisiones = Revision.objects.exclude(articulo__estado=Articulo.Estado.DESHABILITADO)
    del_filtro = None
    if conferencia is not None:
        articulos = articulos.filter(conferencia=conferencia)
        revisiones = revisiones.filter(articulo__conferencia=conferencia)
        del_filtro = Q(articulos__conferencia=conferencia)

    # Consulta 1: artículos por estado (dona).
    por_estado = dict(articulos.values_list("estado").annotate(total=Count("id")))

    # Consulta 2: artículos por línea temática (barras). Las 5 aparecen, con 0 si no tienen.
    por_linea = list(
        LineaTematica.objects.annotate(total=Count("articulos", filter=del_filtro))
        .order_by("nombre")
        .values("id", "nombre", "total")
    )

    # Consulta 3: tasas de aceptación y rechazo, desde HISTORIAL_ESTADO.
    veredictos = veredictos_de_los_jurados(articulos)
    aceptados, rechazados = veredictos["aceptados"], veredictos["rechazados"]
    evaluados = aceptados + rechazados

    # Consulta 4: revisiones pendientes y completadas.
    total_revisiones = revisiones.aggregate(
        asignadas=Count("id"),
        completadas=Count("id", filter=Q(estado=Revision.Estado.COMPLETADA)),
        pendientes=Count("id", filter=Q(estado=Revision.Estado.PENDIENTE)),
    )

    # Consulta 5: avance de las 3 evaluaciones de cada artículo.
    avance = avance_por_articulo(articulos)

    con_aval_publicacion = por_estado.get(Articulo.Estado.CON_AVAL_PUBLICACION, 0)
    con_aval_agenda = sum(por_estado.get(estado, 0) for estado in ESTADOS_CON_AVAL_AGENDA)
    tasa_aceptacion = porcentaje(aceptados, evaluados)
    tasa_rechazo = porcentaje(rechazados, evaluados)

    return {
        "kpis": {
            "articulos_totales": sum(por_estado.values()),
            "en_revision": por_estado.get(Articulo.Estado.EN_REVISION, 0),
            "aceptados": aceptados,
            "rechazados": rechazados,
            "tasa_aceptacion": tasa_aceptacion,
            "tasa_rechazo": tasa_rechazo,
            "con_aval_agenda": con_aval_agenda,
            "con_aval_publicacion": con_aval_publicacion,
            "revisiones_pendientes": total_revisiones["pendientes"],
            "revisiones_completadas": total_revisiones["completadas"],
        },
        "articulos_por_linea": por_linea,
        "articulos_por_estado": [
            {"estado": estado.value, "etiqueta": estado.label, "total": por_estado.get(estado.value, 0)}
            for estado in Articulo.Estado
        ],
        "tasas": {
            "aceptados": aceptados,
            "rechazados": rechazados,
            "evaluados": evaluados,
            "tasa_aceptacion": tasa_aceptacion,
            "tasa_rechazo": tasa_rechazo,
        },
        "avales": {
            # Aprobados por los jurados que esperan el aval para presentación (HU-31).
            "pendientes_aval_presentacion": por_estado.get(Articulo.Estado.APROBADO, 0),
            "solo_aval_presentacion": por_estado.get(Articulo.Estado.CON_AVAL_PRESENTACION, 0),
            "con_aval_publicacion": con_aval_publicacion,
            # Los que entran en la agenda (HU-36): presentación + publicación.
            "con_aval_agenda": con_aval_agenda,
            "no_seleccionados": por_estado.get(Articulo.Estado.NO_SELECCIONADO, 0),
        },
        "avance_evaluaciones": {
            "asignadas": total_revisiones["asignadas"],
            "completadas": total_revisiones["completadas"],
            "pendientes": total_revisiones["pendientes"],
            "porcentaje_completadas": porcentaje(
                total_revisiones["completadas"], total_revisiones["asignadas"]
            ),
            "porcentaje_pendientes": porcentaje(
                total_revisiones["pendientes"], total_revisiones["asignadas"]
            ),
            "por_articulo": [
                {
                    "evaluaciones_completadas": cantidad,
                    "etiqueta": f"{cantidad} de {JURADOS_POR_ARTICULO} evaluaciones",
                    "total": avance[cantidad],
                }
                for cantidad in range(JURADOS_POR_ARTICULO + 1)
            ],
        },
    }


# Plazos que dependen del Autor, en orden cronológico. limite_revision no está
# porque es el plazo de los jurados. La base de datos ya garantiza el orden
# (CHECK de la HU-13): postulación < revisión < corrección < versión final.
PLAZOS_DEL_AUTOR = (
    ("POSTULACION", "limite_postulacion", "Cierre de postulación"),
    ("CORRECCION", "limite_correccion", "Entrega de la versión corregida"),
    ("VERSION_FINAL", "limite_version_final", "Entrega de la versión final"),
)


def proxima_fecha_limite(conferencia, ahora=None):
    """
    Próximo plazo del Autor que todavía no vence, o None si ya vencieron todos.

    Como los plazos van en orden, el primero que no ha vencido es el más
    cercano. Un plazo vence después de su hora exacta (igual que la
    postulación de la HU-14). La fecha sale en hora de Colombia (-05:00) para
    que el front arme el conteo regresivo con Day.js (CP-40b).

    "ahora" solo se pasa en las pruebas, para fijar el momento.
    """
    if conferencia is None:
        return None
    ahora = ahora or timezone.now()
    for tipo, campo, etiqueta in PLAZOS_DEL_AUTOR:
        fecha = getattr(conferencia, campo)
        if fecha >= ahora:
            restante = fecha - ahora
            return {
                "tipo": tipo,
                "etiqueta": etiqueta,
                "fecha_limite": timezone.localtime(fecha).isoformat(),
                "dias_restantes": restante.days,
                "horas_restantes": restante.seconds // 3600,
                "conferencia": {"id": conferencia.id, "nombre": conferencia.nombre},
            }
    return None


def metricas_autor(usuario, conferencia=None):
    """
    Indicadores del dashboard del Autor (HU-43.1a).

    Privacidad (criterio 1): solo cuenta los artículos con
    autor_responsable = usuario. Firmar como coautor no los suma, porque los
    coautores no son cuentas del sistema (HU-15).

    Con "conferencia", los artículos y el plazo son de esa edición. Sin ella,
    los artículos son de todas las ediciones y el plazo es de la vigente.
    Son 2 consultas fijas.

    Devuelve:
      {"kpis": {"articulos_totales", "en_evaluacion", "con_aval_presentacion",
                "con_aval_publicacion"},
       "articulos_por_estado": [{"estado", "etiqueta", "total"}, ...], (los 8)
       "avales": {"esperando_aval", "con_aval_presentacion",
                  "con_aval_publicacion", "no_seleccionados"},
       "proxima_fecha_limite": null | {"tipo", "etiqueta", "fecha_limite",
                                       "dias_restantes", "horas_restantes",
                                       "conferencia": {"id", "nombre"}}}
    """
    articulos = Articulo.objects.filter(autor_responsable=usuario)
    if conferencia is not None:
        articulos = articulos.filter(conferencia=conferencia)

    # Consulta 1: los artículos del Autor por estado.
    por_estado = dict(articulos.values_list("estado").annotate(total=Count("id")))
    # Consulta 2 (solo sin filtro): la edición vigente, para el plazo.
    edicion_del_plazo = conferencia if conferencia is not None else Conferencia.objects.vigente()

    # Un CON_AVAL_PUBLICACION ya recibió antes el aval para presentación.
    con_aval_publicacion = por_estado.get(Articulo.Estado.CON_AVAL_PUBLICACION, 0)
    con_aval_presentacion = sum(por_estado.get(estado, 0) for estado in ESTADOS_CON_AVAL_AGENDA)

    return {
        "kpis": {
            "articulos_totales": sum(por_estado.values()),
            "en_evaluacion": (
                por_estado.get(Articulo.Estado.POSTULADO, 0)
                + por_estado.get(Articulo.Estado.EN_REVISION, 0)
            ),
            "con_aval_presentacion": con_aval_presentacion,
            "con_aval_publicacion": con_aval_publicacion,
        },
        "articulos_por_estado": [
            {"estado": estado.value, "etiqueta": estado.label, "total": por_estado.get(estado.value, 0)}
            for estado in Articulo.Estado
        ],
        "avales": {
            # Aprobados por los jurados que esperan el aval para presentación (HU-31).
            "esperando_aval": por_estado.get(Articulo.Estado.APROBADO, 0),
            "con_aval_presentacion": con_aval_presentacion,
            "con_aval_publicacion": con_aval_publicacion,
            "no_seleccionados": por_estado.get(Articulo.Estado.NO_SELECCIONADO, 0),
        },
        "proxima_fecha_limite": proxima_fecha_limite(edicion_del_plazo),
    }