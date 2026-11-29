"""
Asignación de 3 jurados por artículo: automática (HU-25) y manual (HU-26).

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
from articulos.models import Articulo, HistorialEstado, VersionArticulo
from .excepciones import AsignacionNoDisponible, JuradosInvalidos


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



# ===========================================================================
# HU-26: ASIGNACIÓN MANUAL DE LOS 3 JURADOS DE UN ARTÍCULO
# ===========================================================================
# Estados en los que el Comité puede elegir o cambiar los jurados:
#   - POSTULADO:   la asignación automática no lo pudo completar (HU-25).
#   - EN_REVISION: se reemplaza a un jurado que no puede evaluar.
# Con el veredicto (APROBADO o RECHAZADO) o DESHABILITADO ya no se cambian.
ESTADOS_ASIGNABLES = (Articulo.Estado.POSTULADO, Articulo.Estado.EN_REVISION)


def nombre_de(usuario):
    """Nombre completo de un usuario para las respuestas."""
    return f"{usuario.nombres} {usuario.apellidos}".strip()


def validar_articulo_asignable(articulo):
    """
    Revisa que el Comité pueda elegir los jurados de este artículo (400 si no).

    Se aplica la misma ventana de la HU-25 (después del cierre de la
    postulación y antes del límite de revisión): mientras la postulación
    está abierta, el autor todavía puede reemplazar su PDF (HU-23).
    """
    validar_disponibilidad(articulo.conferencia)
    if articulo.estado not in ESTADOS_ASIGNABLES:
        raise AsignacionNoDisponible(
            f"El artículo está {articulo.get_estado_display().upper()} y ya no admite "
            f"cambios de jurados."
        )


def datos_asignacion_manual(articulo):
    """
    Jurados actuales y candidatos para el selector del Comité (HU-26.2a).

    Cada candidato trae sus especialidades, si es especialista en la línea
    del artículo y cuántas revisiones pendientes tiene. No aparecen quienes
    tienen conflicto de interés con el artículo.
    """
    linea = articulo.linea_tematica_id
    correos = correos_en_conflicto(articulo)
    candidatos = (
        miembros_del_comite()
        .annotate(
            pendientes=Count("revisiones", filter=Q(revisiones__estado=Revision.Estado.PENDIENTE))
        )
        .prefetch_related("especialidades")
    )

    return {
        "articulo": {
            "id": articulo.id,
            "titulo": articulo.titulo,
            "estado": articulo.estado,
            "linea_tematica": articulo.linea_tematica.nombre,
        },
        "jurados_actuales": [
            {
                "id": r.revisor_id,
                "nombre": nombre_de(r.revisor),
                "correo": r.revisor.correo,
                "estado_revision": r.estado,
            }
            for r in articulo.revisiones.select_related("revisor").order_by("id")
        ],
        "candidatos": [
            {
                "id": u.id,
                "nombre": nombre_de(u),
                "correo": u.correo,
                "especialidades": [l.nombre for l in u.especialidades.all()],
                "especialista": any(l.id == linea for l in u.especialidades.all()),
                "revisiones_pendientes": u.pendientes,
            }
            for u in candidatos
            if not tiene_conflicto(u, articulo, correos)
        ],
    }


def asignar_jurados_manualmente(articulo_id, ids_jurados, asignado_por):
    """
    Deja exactamente los 3 jurados elegidos por el Comité para el artículo (HU-26).

    Compara la terna nueva con la actual:
      - los jurados que siguen, siguen (conservan su fecha de asignación);
      - los que salen se retiran, solo si su revisión está PENDIENTE: a quien
        ya entregó su evaluación no se le puede retirar (criterio 3);
      - los que entran quedan con una revisión PENDIENTE.

    Deja constancia en el historial del artículo: si estaba POSTULADO pasa a
    EN_REVISION; si ya estaba en revisión, se registra quién sale y quién entra.

    Todo ocurre con la fila del artículo bloqueada, para que dos miembros del
    Comité no cambien la misma terna al mismo tiempo.
    """
    with transaction.atomic():
        # Paso 1: bloquear el artículo y revisar que admita cambios (400).
        articulo = (
            Articulo.objects.select_for_update(of=("self",))
            .select_related("conferencia", "autor_responsable", "linea_tematica")
            .get(pk=articulo_id)
        )
        validar_articulo_asignable(articulo)

        actuales = {r.revisor_id: r for r in articulo.revisiones.select_related("revisor")}
        nuevos = set(ids_jurados)

        # Paso 2: no se retira a quien ya entregó su evaluación (criterio 3).
        retirados_con_evaluacion = [
            r.revisor for rid, r in actuales.items() if rid not in nuevos and r.completada
        ]
        if retirados_con_evaluacion:
            correos = ", ".join(u.correo for u in retirados_con_evaluacion)
            raise JuradosInvalidos(
                f"No se puede retirar a {correos}: ya registró su evaluación del artículo."
            )

        # Paso 3: los nuevos deben ser miembros activos del Comité. Quien ya es
        # jurado del artículo se acepta aunque hoy esté desactivado, para no
        # bloquear la terna por alguien que ya entregó su evaluación.
        validos = {u.id: u for u in miembros_del_comite().filter(id__in=nuevos)}
        validos.update({rid: r.revisor for rid, r in actuales.items() if rid in nuevos})
        invalidos = sorted(nuevos - validos.keys())
        if invalidos:
            raise JuradosInvalidos(
                f"Los usuarios {invalidos} no existen, están desactivados o no son "
                f"miembros del Comité Científico."
            )

        # Paso 4: ningún jurado puede firmar el artículo (conflicto de interés).
        correos = correos_en_conflicto(articulo)
        en_conflicto = [u for u in validos.values() if tiene_conflicto(u, articulo, correos)]
        if en_conflicto:
            raise JuradosInvalidos(
                f"Conflicto de interés: {', '.join(u.correo for u in en_conflicto)} "
                f"es autor o coautor de este artículo."
            )

        # Paso 5: aplicar solo la diferencia entre la terna actual y la nueva.
        salen = [actuales[rid].revisor for rid in actuales if rid not in nuevos]
        entran = [validos[rid] for rid in ids_jurados if rid not in actuales]
        Revision.objects.filter(
            articulo=articulo, revisor__in=salen, estado=Revision.Estado.PENDIENTE
        ).delete()
        Revision.objects.bulk_create(
            Revision(articulo=articulo, revisor=u, asignado_por=asignado_por) for u in entran
        )

        # Paso 6: constancia en el historial del artículo.
        if articulo.estado == Articulo.Estado.POSTULADO:
            articulo.cambiar_estado(
                Articulo.Estado.EN_REVISION, asignado_por,
                f"Asignación manual de {JURADOS_POR_ARTICULO} jurados (HU-26).",
            )
        elif salen or entran:
            HistorialEstado.objects.create(
                articulo=articulo,
                usuario=asignado_por,
                estado_anterior=articulo.estado,
                estado_nuevo=articulo.estado,
                observacion=(
                    "Reasignación de jurados (HU-26). "
                    f"Salen: {', '.join(u.correo for u in salen)}. "
                    f"Entran: {', '.join(u.correo for u in entran)}."
                ),
            )

    return {
        "articulo": {"id": articulo.id, "titulo": articulo.titulo, "estado": articulo.estado},
        "jurados": [
            {"id": validos[rid].id, "nombre": nombre_de(validos[rid]), "correo": validos[rid].correo}
            for rid in ids_jurados
        ],
        "entran": [{"id": u.id, "nombre": nombre_de(u)} for u in entran],
        "salen": [{"id": u.id, "nombre": nombre_de(u)} for u in salen],
    }