"""
Avales de presentación y publicación (HU-31, HU-33 y HU-34).

Después del veredicto (HU-29), los MISMOS 3 jurados que evaluaron el
artículo deciden en dos fases más. Las dos siguen las mismas reglas, así que
comparten este motor y solo cambia su configuración (FASES):

  | Fase          | Estado requerido      | Revisan                  | 2 otorgados             |
  |---------------|-----------------------|--------------------------|-------------------------|
  | PRESENTACION  | APROBADO              | versión CORRECCION       | CON_AVAL_PRESENTACION   |
  | PUBLICACION   | CON_AVAL_PRESENTACION | versión FINAL + copyright| CON_AVAL_PUBLICACION    |

La versión FINAL siempre trae su copyright: la base de datos no admite una
FINAL sin él (ck_version_copyright_solo_en_final, HU-32). Por eso, si existe
la versión FINAL, existen los dos PDF que exige la HU-33 (criterio 1).

En las dos fases, 2 avales DENEGADOS pasan el artículo a NO_SELECCIONADO
(HU-34, criterio b): la mayoría ya decidió y el tercer voto no cambia nada.

Cuando un jurado registra su aval, en una sola transacción:
  1. Se bloquea la fila del artículo (select_for_update): si dos jurados
     avalan a la vez, el segundo espera y cuenta el aval del primero.
  2. Solo puede avalar uno de los 3 jurados del artículo (403).
  3. El artículo debe estar en el estado de la fase y tener el PDF que se
     revisa; el jurado no puede repetir su aval (400).
  4. Se guarda el aval y se cuentan los de la fase: con 2 otorgados o 2
     denegados, el artículo cambia de estado con su fila en el historial.
"""

from dataclasses import dataclass

from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import NotFound, PermissionDenied

from articulos.models import Articulo, VersionArticulo

from .evaluacion import MAYORIA_PARA_APROBAR
from .excepciones import AvalNoDisponible
from .models import Aval, Revision
from .reglas import JURADOS_POR_ARTICULO


@dataclass(frozen=True)
class Fase:
    """Configuración de una fase de aval."""

    nombre: str                 # para los mensajes: "presentación"
    estado_requerido: str       # estado en que el artículo recibe avales
    estado_si_otorgan: str      # estado con 2 avales otorgados
    version_requerida: str      # tipo de PDF que deben revisar los jurados
    falta_version: str          # mensaje si el autor aún no lo ha subido


FASES = {
    Aval.Tipo.PRESENTACION: Fase(
        nombre="presentación",
        estado_requerido=Articulo.Estado.APROBADO,
        estado_si_otorgan=Articulo.Estado.CON_AVAL_PRESENTACION,
        version_requerida=VersionArticulo.Tipo.CORRECCION,
        falta_version="El autor todavía no ha subido la versión corregida (HU-30).",
    ),
    Aval.Tipo.PUBLICACION: Fase(
        nombre="publicación",
        estado_requerido=Articulo.Estado.CON_AVAL_PRESENTACION,
        estado_si_otorgan=Articulo.Estado.CON_AVAL_PUBLICACION,
        version_requerida=VersionArticulo.Tipo.FINAL,
        falta_version=(
            "El autor todavía no ha subido la versión final y el formato de copyright (HU-32)."
        ),
    ),
}


def revision_del_jurado(articulo_id, usuario):
    """
    Devuelve la revisión del jurado en el artículo, o lanza el error HTTP.

      - 404 si el artículo no existe;
      - 403 si el usuario no es uno de los 3 jurados que lo evaluaron
        (HU-31 y HU-33, criterio 1): ni otro miembro del Comité ni el autor.
    """
    if not Articulo.objects.filter(pk=articulo_id).exists():
        raise NotFound("No existe un artículo con ese id.")
    revision = Revision.objects.filter(articulo_id=articulo_id, revisor=usuario).first()
    if revision is None:
        raise PermissionDenied(
            "Solo los jurados que evaluaron este artículo pueden ver o registrar su aval."
        )
    return revision


def version_para_aval(articulo, tipo):
    """
    La versión que revisan los jurados en la fase, o None si el autor no la ha subido.

    Es la MÁS RECIENTE del tipo de la fase: el autor puede reemplazarla hasta
    el primer aval (HU-30 y HU-32), así que todos los jurados avalan la misma.
    """
    return (
        articulo.versiones.filter(tipo=FASES[tipo].version_requerida).order_by("-numero").first()
    )


def aval_a_dict(aval):
    """El aval con el formato de la respuesta, o None si el jurado aún no lo registra."""
    if aval is None:
        return None
    return {
        "id": aval.id,
        "tipo": aval.tipo,
        "decision": aval.decision,
        "comentarios": aval.comentarios,
        "fecha": timezone.localtime(aval.fecha),
    }


def conteo_de_avales(articulo, tipo):
    """Cuántos avales de la fase se otorgaron y cuántos se denegaron."""
    decisiones = list(
        Aval.objects.filter(revision__articulo=articulo, tipo=tipo).values_list("decision", flat=True)
    )
    return {
        "otorgados": decisiones.count(Aval.Decision.OTORGADO),
        "denegados": decisiones.count(Aval.Decision.DENEGADO),
        "registrados": len(decisiones),
        "jurados": JURADOS_POR_ARTICULO,
        "mayoria_requerida": MAYORIA_PARA_APROBAR,
    }


def registrar_aval(articulo_id, usuario, tipo, datos):
    """
    Registra el aval de un jurado y, con mayoría, cambia el estado del artículo.

    "datos" ya pasó por RegistrarAvalSerializer:
      - "decision":    "OTORGADO" o "DENEGADO"
      - "comentarios": texto no vacío
    """
    fase = FASES[tipo]

    # Paso 1: 404 o 403 antes de bloquear nada.
    revision = revision_del_jurado(articulo_id, usuario)

    with transaction.atomic():
        # Paso 2: bloquear el artículo; el estado y el conteo son exactos.
        articulo = Articulo.objects.select_for_update().get(pk=articulo_id)

        # Paso 3: estado de la fase, PDF a revisar y aval único (400).
        if articulo.estado != fase.estado_requerido:
            raise AvalNoDisponible(
                f"El artículo está {articulo.get_estado_display().upper()}: el aval de "
                f"{fase.nombre} solo se registra cuando está "
                f"{Articulo.Estado(fase.estado_requerido).label.upper()}."
            )
        if version_para_aval(articulo, tipo) is None:
            raise AvalNoDisponible(fase.falta_version)
        if Aval.objects.filter(revision=revision, tipo=tipo).exists():
            raise AvalNoDisponible(f"Ya registró su aval de {fase.nombre} para este artículo.")

        # Paso 4: guardar el aval y contar los de la fase.
        aval = Aval.objects.create(
            revision=revision, tipo=tipo,
            decision=datos["decision"], comentarios=datos["comentarios"],
        )
        conteo = conteo_de_avales(articulo, tipo)

        # Paso 5: con mayoría, cambiar el estado una sola vez (queda en el historial).
        if conteo["otorgados"] >= MAYORIA_PARA_APROBAR:
            articulo.cambiar_estado(
                fase.estado_si_otorgan, usuario,
                observacion=(
                    f"Aval de {fase.nombre} por mayoría: {conteo['otorgados']} de "
                    f"{JURADOS_POR_ARTICULO} jurados lo otorgaron."
                ),
            )
        elif conteo["denegados"] >= MAYORIA_PARA_APROBAR:
            articulo.cambiar_estado(
                Articulo.Estado.NO_SELECCIONADO, usuario,
                observacion=(
                    f"No seleccionado: {conteo['denegados']} de {JURADOS_POR_ARTICULO} "
                    f"jurados negaron el aval de {fase.nombre} (HU-34)."
                ),
            )

    return {
        "aval": aval_a_dict(aval),
        "articulo": {
            "id": articulo.id,
            "estado": articulo.estado,
            "estado_nombre": articulo.get_estado_display(),
        },
        "conteo": conteo,
    }