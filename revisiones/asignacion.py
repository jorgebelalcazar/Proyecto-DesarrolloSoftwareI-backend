"""
Asignación automática de 3 jurados por artículo (HU-25).

Se ejecuta cuando cierra la postulación de la edición vigente. Para cada
artículo POSTULADO que tenga su PDF:
  1. Descarta a quien tiene conflicto de interés: el autor responsable y los
     coautores (criterio 3).
  2. Ordena a los demás miembros del Comité así:
       a) primero los especialistas en la línea temática del artículo;
       b) entre ellos, el que tenga MENOS revisiones pendientes (balanceo);
       c) si empatan, el de menor id, para que el resultado sea predecible.
  3. Toma los que falten para completar 3. Si el artículo ya tenía jurados
     (asignados a mano en la HU-26), solo completa los que faltan, sin repetir.
  4. Pasa el artículo a EN_REVISION y lo registra en el historial.

Si no alcanzan los jurados sin conflicto, el artículo NO recibe una
asignación parcial: queda POSTULADO y se reporta en "sin_asignar". Si se
completan los 3 pero no todos son especialistas, se asigna igual y se
reporta una alerta para que el Comité lo revise (HU-25.2b).

Todo ocurre en una transacción: o se guardan todas las asignaciones o
ninguna. Repetir la asignación no duplica nada: los artículos que ya están
EN_REVISION no se vuelven a tocar.
"""

from django.db import transaction
from django.db.models import Count, Exists, OuterRef, Q
from django.utils import timezone

from articulos.models import Articulo, VersionArticulo

from .excepciones import AsignacionNoDisponible
from .models import Revision
from .reglas import JURADOS_POR_ARTICULO, correos_en_conflicto, miembros_del_comite, tiene_conflicto


def validar_disponibilidad(conferencia):
    """
    Revisa que la asignación se pueda ejecutar para esta edición (400 si no).

    Solo tiene sentido entre el cierre de la postulación y el límite de
    revisión: antes todavía llegan artículos, y después ya no hay tiempo de evaluar.
    """
    if conferencia is None:
        raise AsignacionNoDisponible("No hay una edición vigente de la conferencia.")

    if conferencia.postulacion_abierta():
        cierre = timezone.localtime(conferencia.limite_postulacion)
        raise AsignacionNoDisponible(
            f"La asignación se habilita cuando cierre la postulación de "
            f"{conferencia.nombre}, el {cierre:%d/%m/%Y} a las {cierre:%H:%M}."
        )

    if timezone.now() > conferencia.limite_revision:
        raise AsignacionNoDisponible(
            f"El plazo de revisión de {conferencia.nombre} ya venció."
        )


def asignar_jurados_automaticamente(conferencia, asignado_por):
    """
    Asigna 3 jurados a cada artículo pendiente de la edición y devuelve el resumen.

    "asignado_por" es el miembro del Comité que ejecuta la asignación: queda
    en cada revisión y en el historial de cada artículo.
    """
    validar_disponibilidad(conferencia)

    with transaction.atomic():
        # Paso 1: artículos POSTULADOS con al menos un PDF, bloqueados mientras
        # dura la transacción. Si dos miembros del Comité ejecutan la
        # asignación al mismo tiempo, el segundo espera y ya no los encuentra
        # POSTULADOS. Se usa Exists y no un JOIN con DISTINCT, porque
        # PostgreSQL no permite FOR UPDATE junto con DISTINCT.
        tiene_pdf = Exists(VersionArticulo.objects.filter(articulo=OuterRef("pk")))
        pendientes = conferencia.articulos.filter(estado=Articulo.Estado.POSTULADO)
        articulos = list(
            pendientes.filter(tiene_pdf)
            .select_for_update(of=("self",))
            .select_related("autor_responsable", "linea_tematica")
            .order_by("fecha_postulacion", "id")
        )
        sin_pdf = list(pendientes.exclude(tiene_pdf).order_by("id").values("id", "titulo"))

        # Paso 2: miembros del Comité, con sus especialidades y su carga
        # actual (revisiones PENDIENTES en cualquier artículo).
        jurados = list(
            miembros_del_comite()
            .annotate(
                pendientes=Count(
                    "revisiones", filter=Q(revisiones__estado=Revision.Estado.PENDIENTE)
                )
            )
            .prefetch_related("especialidades")
        )
        especialidades = {j.id: {linea.id for linea in j.especialidades.all()} for j in jurados}
        carga = {j.id: j.pendientes for j in jurados}

        asignaciones, sin_asignar, alertas = [], [], []

        # Paso 3: asignar artículo por artículo, actualizando la carga.
        for articulo in articulos:
            ya_asignados = set(articulo.revisiones.values_list("revisor_id", flat=True))
            faltan = JURADOS_POR_ARTICULO - len(ya_asignados)
            linea = articulo.linea_tematica_id

            elegidos = []
            if faltan > 0:
                correos = correos_en_conflicto(articulo)
                candidatos = [
                    j for j in jurados
                    if j.id not in ya_asignados and not tiene_conflicto(j, articulo, correos)
                ]
                if len(candidatos) < faltan:
                    sin_asignar.append({
                        "articulo": {"id": articulo.id, "titulo": articulo.titulo},
                        "motivo": (
                            f"Solo hay {len(candidatos)} miembro(s) del Comité sin conflicto "
                            f"de interés disponibles y faltan {faltan} jurado(s)."
                        ),
                    })
                    continue

                # Especialistas primero (False < True), luego menor carga y menor id.
                candidatos.sort(key=lambda j: (linea not in especialidades[j.id], carga[j.id], j.id))
                elegidos = candidatos[:faltan]

                Revision.objects.bulk_create(
                    Revision(articulo=articulo, revisor=j, asignado_por=asignado_por)
                    for j in elegidos
                )
                for j in elegidos:
                    carga[j.id] += 1

            articulo.cambiar_estado(
                Articulo.Estado.EN_REVISION,
                asignado_por,
                f"Asignación automática de {JURADOS_POR_ARTICULO} jurados (HU-25).",
            )

            # Alerta si no todos los jurados del artículo son especialistas.
            jurados_articulo = [j for j in jurados if j.id in ya_asignados] + elegidos
            especialistas = sum(linea in especialidades[j.id] for j in jurados_articulo)
            if especialistas < JURADOS_POR_ARTICULO:
                alertas.append(
                    f"Artículo #{articulo.id} «{articulo.titulo}»: solo {especialistas} de "
                    f"{JURADOS_POR_ARTICULO} jurados son especialistas en "
                    f"{articulo.linea_tematica.nombre}."
                )

            asignaciones.append({
                "articulo": {"id": articulo.id, "titulo": articulo.titulo},
                "linea_tematica": articulo.linea_tematica.nombre,
                "jurados": [
                    {
                        "id": j.id,
                        "nombre": f"{j.nombres} {j.apellidos}".strip(),
                        "especialista": linea in especialidades[j.id],
                        "nuevo": j in elegidos,
                    }
                    for j in jurados_articulo
                ],
            })

    # Paso 4: resumen para el panel del Comité (HU-25.2a y HU-25.2b).
    return {
        "conferencia": {"id": conferencia.id, "nombre": conferencia.nombre},
        "resumen": {
            "articulos_asignados": len(asignaciones),
            "articulos_sin_asignar": len(sin_asignar),
            "articulos_sin_pdf": len(sin_pdf),
        },
        "asignaciones": asignaciones,
        "sin_asignar": sin_asignar,
        "sin_pdf": sin_pdf,
        "alertas": alertas,
        "carga_por_jurado": [
            {
                "id": j.id,
                "nombre": f"{j.nombres} {j.apellidos}".strip(),
                "revisiones_pendientes": carga[j.id],
            }
            for j in jurados
        ],
    }