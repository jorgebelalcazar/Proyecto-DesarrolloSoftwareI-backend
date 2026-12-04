"""
Reglas de negocio del aval de presentación (HU-31).
"""

from django.db import IntegrityError, transaction
from rest_framework.exceptions import PermissionDenied, ValidationError

from articulos.models import Articulo

from .models import Aval, Revision

AVALES_REQUERIDOS_PRESENTACION = 2


def registrar_aval_presentacion(articulo_id, usuario, datos):
    """
    Registra la decisión de aval de un jurado asignado y ejecuta el conteo
    atómico de mayoría (2 de 3).

    Si se alcanzan >= 2 avales ACEPTADO, cambia el estado del artículo a
    'CON AVAL PARA PRESENTACIÓN' registrando el cambio en HistorialEstado.
    """
    with transaction.atomic():
        articulo = Articulo.objects.select_for_update().get(pk=articulo_id)

        if articulo.estado == Articulo.Estado.DESHABILITADO:
            raise ValidationError(
                {"detail": "El artículo está deshabilitado y no puede recibir avales."}
            )

        es_jurado = Revision.objects.filter(
            articulo=articulo, revisor=usuario
        ).exists()
        if not es_jurado:
            raise PermissionDenied(
                "No estás asignado como jurado de este artículo."
            )

        if Aval.objects.filter(articulo=articulo, revisor=usuario).exists():
            raise ValidationError(
                {"detail": "Ya registraste tu decisión de aval para este artículo."}
            )

        try:
            aval = Aval.objects.create(
                articulo=articulo,
                revisor=usuario,
                decision=datos["decision"],
                comentarios=datos.get("comentarios", ""),
            )
        except IntegrityError:
            raise ValidationError(
                {"detail": "Ya registraste tu decisión de aval para este artículo."}
            )

        # Conteo atómico de avales a favor.
        avales_a_favor = Aval.objects.filter(
            articulo=articulo,
            decision=Aval.Decision.ACEPTADO,
        ).count()
        avales_totales = Aval.objects.filter(articulo=articulo).count()

        habilitado_presentacion = False
        if (
            avales_a_favor >= AVALES_REQUERIDOS_PRESENTACION
            and articulo.estado != Articulo.Estado.CON_AVAL_PRESENTACION
        ):
            articulo.cambiar_estado(
                Articulo.Estado.CON_AVAL_PRESENTACION,
                usuario,
                observacion=(
                    f"Artículo habilitado para presentación al alcanzar "
                    f"{avales_a_favor} avales a favor (HU-31)."
                ),
            )
            habilitado_presentacion = True
        elif articulo.estado == Articulo.Estado.CON_AVAL_PRESENTACION:
            habilitado_presentacion = True

    return {
        "id": aval.id,
        "articulo_id": articulo.id,
        "jurado_id": usuario.id,
        "decision": aval.decision,
        "comentarios": aval.comentarios,
        "fecha_aval": aval.fecha_aval,
        "conteo": {
            "avales_a_favor": avales_a_favor,
            "avales_registrados": avales_totales,
            "avales_requeridos": AVALES_REQUERIDOS_PRESENTACION,
            "habilitado_presentacion": habilitado_presentacion,
            "estado_articulo": articulo.estado,
        },
    }