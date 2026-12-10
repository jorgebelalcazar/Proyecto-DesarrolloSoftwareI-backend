"""
Cierre de artículos como NO_SELECCIONADO por plazo vencido (HU-34).

Un artículo pasa a NO_SELECCIONADO por una de dos causas (criterio 1):

  (a) Vence su plazo SIN la entrega que le tocaba:

      | Estado                | Plazo de su edición   | Entrega que lo salva     |
      |-----------------------|-----------------------|--------------------------|
      | APROBADO              | limite_correccion     | versión CORRECCION (HU-30)|
      | CON_AVAL_PRESENTACION | limite_version_final  | versión FINAL (HU-32)    |

      El instante exacto del límite todavía cuenta como dentro del plazo,
      igual que en la carga de la HU-30 y la HU-32: se cierra solo después.
      Esa causa es la que aplica este archivo.

  (b) 2 de 3 jurados niegan el aval de presentación o de publicación. Esa
      causa NO está aquí: la aplica el motor de avales (revisiones/aval.py)
      en el mismo instante en que se registra el segundo DENEGADO. Así el
      artículo nunca queda esperando un cierre que ya se decidió.

Cada cierre deja su fila en HISTORIAL_ESTADO con el motivo (criterio 2). Si
lo ejecuta el sistema solo (comando cerrar_plazos), el usuario queda vacío.

NO_SELECCIONADO es un estado final (criterio 3): ninguna operación lo acepta
(versión corregida, versión final ni avales), así que el artículo ya no
avanza a CON_AVAL_PUBLICACION, que es el estado que se programa en la agenda.

Se revisan TODAS las ediciones, no solo la vigente: un artículo de una
edición anterior que quedó pendiente también se cierra.
"""

from dataclasses import dataclass

from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from articulos.models import Articulo, VersionArticulo


@dataclass(frozen=True)
class Plazo:
    """El plazo que vigila el cierre en un estado del artículo."""

    nombre: str        # para el motivo: "corrección"
    campo_limite: str  # campo de la conferencia: "limite_correccion"
    entrega: str       # tipo de versión que cumple el plazo
    falta: str         # para el motivo: lo que el autor no entregó


PLAZOS = {
    Articulo.Estado.APROBADO: Plazo(
        nombre="corrección",
        campo_limite="limite_correccion",
        entrega=VersionArticulo.Tipo.CORRECCION,
        falta="la versión corregida",
    ),
    Articulo.Estado.CON_AVAL_PRESENTACION: Plazo(
        nombre="versión final",
        campo_limite="limite_version_final",
        entrega=VersionArticulo.Tipo.FINAL,
        falta="la versión final y el copyright",
    ),
}


def motivo_no_seleccionado(articulo, ahora):
    """
    Por qué el artículo debe pasar a NO_SELECCIONADO, o None si todavía no.

    Ejemplo: "No seleccionado: venció el plazo de corrección (15/05/2027 23:59)
    sin entregar la versión corregida (HU-34)."
    """
    plazo = PLAZOS.get(articulo.estado)
    if plazo is None:
        return None
    limite = getattr(articulo.conferencia, plazo.campo_limite)
    if ahora <= limite:
        return None
    if articulo.versiones.filter(tipo=plazo.entrega).exists():
        return None

    local = timezone.localtime(limite)
    return (
        f"No seleccionado: venció el plazo de {plazo.nombre} ({local:%d/%m/%Y %H:%M}) "
        f"sin entregar {plazo.falta} (HU-34)."
    )


def ids_candidatos(ahora):
    """
    Ids de los artículos con el plazo vencido y sin su entrega, en UNA consulta.

    Exists(...) pregunta en la misma consulta si el artículo tiene la versión
    que le tocaba: no se recorren los artículos uno por uno.
    """
    filtro = Q(pk__in=[])
    for estado, plazo in PLAZOS.items():
        tiene_entrega = Exists(
            VersionArticulo.objects.filter(articulo=OuterRef("pk"), tipo=plazo.entrega)
        )
        filtro |= Q(estado=estado, **{f"conferencia__{plazo.campo_limite}__lt": ahora}) & ~tiene_entrega
    return list(Articulo.objects.filter(filtro).order_by("id").values_list("id", flat=True))


def cerrar_plazos_vencidos(usuario=None, ahora=None):
    """
    Pasa a NO_SELECCIONADO los artículos con el plazo vencido y sin entrega.

    Cada artículo se cierra en su propia transacción, con su fila bloqueada
    (select_for_update), y la regla se revisa OTRA VEZ dentro del bloqueo:
    si el autor subió su versión justo antes, ya no se cierra. La carga de
    la HU-30 y la HU-32 bloquea la misma fila, así que nunca se cruzan.

    Se puede ejecutar las veces que sea: un artículo ya cerrado no vuelve a
    ser candidato, y no se repiten filas en el historial.

    Devuelve:
      {"candidatos": 3,
       "no_seleccionados": [{"id": 7, "titulo": "...", "estado_anterior": "APROBADO",
                             "motivo": "No seleccionado: venció el plazo de ..."}]}
    """
    ahora = ahora or timezone.now()
    candidatos = ids_candidatos(ahora)

    cerrados = []
    for articulo_id in candidatos:
        with transaction.atomic():
            articulo = (
                Articulo.objects.select_for_update(of=("self",))
                .select_related("conferencia")
                .get(pk=articulo_id)
            )
            motivo = motivo_no_seleccionado(articulo, ahora)
            if motivo is None:
                continue

            estado_anterior = articulo.estado
            articulo.cambiar_estado(Articulo.Estado.NO_SELECCIONADO, usuario, observacion=motivo)
            cerrados.append({
                "id": articulo.id,
                "titulo": articulo.titulo,
                "estado_anterior": estado_anterior,
                "motivo": motivo,
            })

    return {"candidatos": len(candidatos), "no_seleccionados": cerrados}